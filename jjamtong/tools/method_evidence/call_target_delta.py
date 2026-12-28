"""Compare scoped JVM static call candidates in memory."""

from collections import Counter, defaultdict
import re
from unicodedata import category

from .evidence import HEX64, IDENTIFIER, build_identity, digest, method_key, validate_index

__all__ = ["compare_call_targets", "compare_call_targets_from_indexes"]

_STATIC_KINDS = ("declared-call", "declared-constructor-call", "possible-call")
_WALA_EXPLICIT_ROOT = "entrypoint-reachable-call-edges-only"
_WALA_SYNTHETIC_ROOTS = "all-included-concrete-methods-as-synthetic-roots"
_WALA_ENTRYPOINT_POLICIES = {
    "published-Maven-Central-binaries": _WALA_EXPLICIT_ROOT,
    "boot-nested-libraries-from-exact-artifact": _WALA_SYNTHETIC_ROOTS,
}
_COPIED_TOOL_TEXT_FIELDS = ("version", "algorithm", "reflectionPolicy")
_WALA_JAVA_SETTINGS = {"javaVersion": "JAVA_VERSION_UNKNOWN", "javaVendor": "JAVA_VENDOR_UNKNOWN"}
_WALA_COMPARISON_SETTINGS = ("dependencyMode", "reachability", "applicationOnly", "kind",
                             *_WALA_JAVA_SETTINGS, "maximumBytecodeRelease")
# Runtime.Version permits a release number, a pre-release identifier, and
# optional build information. Compare the full reported value.
_JAVA_VERSION = re.compile(
    r"(?P<release>[1-9][0-9]*(?:(?:\.0)*\.[1-9][0-9]*)*)"
    r"(?:-[a-zA-Z0-9]+(?:-[-a-zA-Z0-9.]+)?"
    r"|(?:-[a-zA-Z0-9]+)?\+(?P<build>0|[1-9][0-9]*)(?:-[-a-zA-Z0-9.]+)?"
    r"|\+-[-a-zA-Z0-9.]+)?"
)
_JAVA_VERSION_MAX_COMPONENT = str(2**31 - 1)
_WALA_JAVA_ADAPTER_VERSION = "0.2.4"
# Main.analyze/parse and JavaParserAnalysis.run publish these combinations of
# allowed JDK features, bytecode release cap and parser language level.
_WALA_JAVA_MODES = {
    _WALA_EXPLICIT_ROOT: (("17", "21"), 17, "JAVA_17"),
    _WALA_SYNTHETIC_ROOTS: (("21",), 21, "JAVA_21"),
}
# Fixed by WalaAnalysis.run and JavaParserAnalysis.run in adapter 0.2.4.
# Missing graph markers limit coverage without changing the adapter's rules.
_WALA_GRAPH_IDENTITY = {"version": "1.9.0", "algorithm": "CHA"}
_WALA_GRAPH_SETTINGS = dict(_WALA_GRAPH_IDENTITY, kind="static-possible-call", applicationOnly=True,
                            reflectionPolicy="not-inferred")
_JAVAPARSER_SETTINGS = {"version": "3.28.2", "kind": "declaration-resolution"}
_JAVAPARSER_STATIC_FIELDS = ("kind", "languageLevel")
_JAVAPARSER_OPTIONAL_COPIED_FIELDS = ("algorithm", "reflectionPolicy", "entrypoints")
_WALA_OPTIONAL_STATIC_FIELDS = {"languageLevel": str}
_JAVAPARSER_OPTIONAL_STATIC_FIELDS = {"reachability": str, "applicationOnly": bool}
_STATIC_ONLY_TOOL_FIELDS = ("kind", "reachability", "applicationOnly", "languageLevel")
_METHODS_SCHEMA = "jjamtong.methods.v1"
_BOOT_DEPENDENCY_LIMIT = 256
_PACKAGE_SCOPE_FIELDS = ("includePackage", "excludedPackages")
_PACKAGE_NAME_LIMIT = 256
_PACKAGE_RULE_LIMIT = 256
_PACKAGE_START_CATEGORIES = frozenset(("Lu", "Ll", "Lt", "Lm", "Lo", "Nl", "Sc", "Pc"))
_PACKAGE_PART_CATEGORIES = _PACKAGE_START_CATEGORIES | {"Mn", "Mc", "Nd"}
# JVMS 4.2 and 4.3 define unqualified names and the descriptor grammar.
_UNQUALIFIED_EXCLUSIONS = r".;/\["
_CLASS_COMPONENT = rf"[^{_UNQUALIFIED_EXCLUSIONS}]+"
_BINARY_CLASS_NAME = re.compile(rf"{_CLASS_COMPONENT}(?:\.{_CLASS_COMPONENT})*")
_METHOD_NAME = re.compile(rf"<init>|<clinit>|[^{_UNQUALIFIED_EXCLUSIONS}<>]+")
_FIELD_TYPE = rf"\[{{0,255}}(?:[BCDFIJSZ]|L{_CLASS_COMPONENT}(?:/{_CLASS_COMPONENT})*;)"
_DESCRIPTOR = re.compile(rf"\((?P<parameters>(?:{_FIELD_TYPE})*)\)(?P<result>V|{_FIELD_TYPE})")
_PARAMETER_TYPE = re.compile(_FIELD_TYPE)


def _text(value):
    return (isinstance(value, str) and bool(value) and value == value.strip()
            and not any(char in value for char in "\0\r\n"))


def _valid_descriptor(name, descriptor):
    if name == "<clinit>":
        return descriptor == "()V"
    match = _DESCRIPTOR.fullmatch(descriptor)
    if match is None:
        return False
    constructor = name == "<init>"
    if constructor and match["result"] != "V":
        return False
    # Constructors use one slot for the receiver. Arrays and references take one slot.
    slots = int(constructor) + sum(
        2 if parameter[0] in ("J", "D") else 1
        for parameter in _PARAMETER_TYPE.finditer(match["parameters"])
    )
    return slots <= 255


def _method(record, field):
    if not isinstance(record, dict):
        raise ValueError(f"Invalid {field} method identity")
    try:
        key = method_key(record)
    except KeyError:
        raise ValueError(f"Missing field in {field} method identity") from None
    module, owner, name, descriptor = key
    if (not _text(module) or not _text(owner) or not _BINARY_CLASS_NAME.fullmatch(owner)
            or not isinstance(name, str) or not _METHOD_NAME.fullmatch(name)
            or not isinstance(descriptor, str) or not _valid_descriptor(name, descriptor)):
        raise ValueError(f"Invalid {field} method identity or JVM descriptor")
    return key


def _scope(snapshot, side, allow_unknown_config):
    if not isinstance(snapshot, dict) or "buildIdentity" not in snapshot:
        raise ValueError(f"Unsupported {side} static candidate snapshot")
    identity = snapshot["buildIdentity"]
    if not isinstance(identity, dict):
        raise ValueError(f"Invalid {side} build identity")
    try:
        build = build_identity(identity)
    except ValueError as error:
        raise ValueError(f"Invalid {side} build identity: {error}") from None
    if not all(map(_text, build.values())):
        raise ValueError(f"Invalid {side} build identity")
    caller = _method(snapshot.get("caller"), f"{side} caller")
    if caller[0] != build["module"]:
        raise ValueError(f"{side} caller module does not match build module")
    analyzer, config = snapshot.get("analyzer"), snapshot.get("configSha256")
    valid_config = isinstance(config, str) and HEX64.fullmatch(config)
    if not _text(analyzer) or not (valid_config or (allow_unknown_config and config is None)):
        raise ValueError(f"Invalid {side} analyzer or configSha256")
    return build, caller, analyzer, config


def _targets(snapshot, side, caller):
    coverage, calls = snapshot.get("coverage"), snapshot.get("calls")
    if coverage == "missing" and "calls" in snapshot and calls is None:
        return coverage, None
    if coverage not in ("complete", "partial", "unknown") or not isinstance(calls, list):
        raise ValueError(f"Invalid {side} coverage or calls list")
    targets = set()
    for index, call in enumerate(calls):
        field = f"{side} calls[{index}]"
        if not isinstance(call, dict) or call.get("kind") not in _STATIC_KINDS:
            raise ValueError(f"Unsupported {field} static call record")
        if _method(call.get("caller"), f"{field} caller") != caller:
            raise ValueError(f"{field} caller does not match selected caller")
        target = _method(call.get("target"), f"{field} target")
        if target[0] != caller[0]:
            raise ValueError(f"Unsupported {field} target module")
        kind = call["kind"]
        name = target[2]
        if ((kind == "declared-constructor-call" and name != "<init>")
                or (kind == "declared-call" and name in ("<init>", "<clinit>"))):
            raise ValueError(f"Invalid {field} target for {kind}")
        targets.add(target[1:])
    return coverage, targets


def compare_call_targets(before, after):
    """Return the target sets present in two supplied static candidate lists.

    Each input is a dict with ``buildIdentity`` (repository, revision, build,
    module and artifactSha256), ``caller`` (module, class, name and descriptor),
    ``analyzer`` (name), ``configSha256`` (lowercase SHA-256 of the analysis
    configuration, including analyzer and schema versions), ``coverage`` and
    ``calls``. Repository, module, exact caller, analyzer and config must agree.
    Build and revision may differ. Callers must supply authorized, prefiltered
    candidates and establish the provenance and coverage of each input upstream.
    This function checks the supplied fields and performs no I/O.

    ``calls`` is a list of static records with a ``kind`` of ``declared-call``,
    ``declared-constructor-call`` or ``possible-call``. ``declared-call`` targets
    an ordinary method and ``declared-constructor-call`` targets ``<init>``.
    ``possible-call`` accepts any valid method identity, including initializers.
    Each record carries the selected ``caller`` and a ``target`` with the same
    four method identity fields. Use a JVM binary name with nonempty,
    dot-delimited components for each ``class``. A component
    excludes ``.``, ``;``, ``/`` and ``[``. Single-component names and ``$`` in
    nested class names are valid. The full name excludes surrounding whitespace,
    NUL, CR and LF. Cross-module targets are unsupported. JVM descriptors
    encode the parameter and return types.
    Constructors must return void and use one of the 255 parameter slots for the
    receiver. Class initializers use ``<clinit>()V``. For other methods the slot
    check uses explicit parameters because records lack access flags. Location
    and other extra metadata are ignored.

    Every result includes ``beforeBuild``, ``afterBuild``, each side's ``coverage``,
    and the shared ``caller`` (the four identity fields), ``analyzer`` and
    ``configSha256``. Artifact digests are returned as lowercase hexadecimal
    strings. With ``complete``, ``partial`` or ``unknown`` coverage the input
    must supply a list, which may be empty. ``common``, ``beforeOnly`` and
    ``afterOnly`` are lists of unique (class, name, descriptor) tuples in lexical
    order. If both lists are complete the status is ``COMPLETE``, otherwise it
    is ``PARTIAL``.
    Use ``missing`` with ``calls=None`` for an unavailable list. That yields
    ``UNRESOLVED`` with all three sets set to ``None``. Presence and absence in
    supplied lists describe static candidates only. They cannot establish
    execution or deletion of a call. Invalid or incompatible inputs raise
    ``ValueError``.

    Example using synthetic build data::

        from jjamtong.tools.method_evidence.call_target_delta import compare_call_targets

        caller = {"module": "catalog", "class": "demo.Reader",
                  "name": "load", "descriptor": "()V"}
        target = dict(caller, name="lookup", descriptor="(I)V")
        build = dict(repository="demo/catalog", module="catalog", revision="a",
                     build="a", artifactSha256="a" * 64)
        before = dict(buildIdentity=build, caller=caller, analyzer="source",
                      configSha256="c" * 64, coverage="complete",
                      calls=[dict(kind="declared-call", caller=caller, target=target)])
        after = dict(before, buildIdentity=dict(build, revision="b", build="b",
                                                artifactSha256="b" * 64), calls=[])
        compare_call_targets(before, after)["beforeOnly"]
        # [('demo.Reader', 'lookup', '(I)V')]
    """
    return _compare_call_targets(before, after, allow_unknown_config=False)


def _compare_call_targets(before, after, *, allow_unknown_config):
    before_build, caller, analyzer, config = _scope(before, "before", allow_unknown_config)
    after_build, after_caller, after_analyzer, after_config = _scope(after, "after", allow_unknown_config)
    for field, left, right in (
        ("repository", before_build["repository"], after_build["repository"]),
        ("module", before_build["module"], after_build["module"]),
        ("caller", caller, after_caller),
        ("analyzer", analyzer, after_analyzer),
        ("configSha256", config, after_config),
    ):
        if left != right:
            raise ValueError(f"Incompatible comparison scope: {field}")

    before_coverage, left = _targets(before, "before", caller)
    after_coverage, right = _targets(after, "after", caller)
    module, owner, name, descriptor = caller
    result = {
        "basis": "static-candidates",
        "beforeBuild": before_build,
        "afterBuild": after_build,
        "caller": {"module": module, "class": owner, "name": name, "descriptor": descriptor},
        "analyzer": analyzer,
        "configSha256": config,
        "coverage": {"before": before_coverage, "after": after_coverage},
    }
    if left is None or right is None:
        return dict(result, status="UNRESOLVED", common=None, beforeOnly=None, afterOnly=None)

    status = "COMPLETE" if before_coverage == after_coverage == "complete" else "PARTIAL"
    return dict(result, status=status, common=sorted(left & right),
                beforeOnly=sorted(left - right), afterOnly=sorted(right - left))


def _approved_index(index, ref, side):
    if not isinstance(ref, dict):
        raise ValueError(f"Expected approved {side} index reference")
    run, sha = ref.get("analysisRunId"), ref.get("indexSha256")
    if (not isinstance(run, str) or not IDENTIFIER.fullmatch(run)
            or not isinstance(sha, str) or not HEX64.fullmatch(sha)):
        raise ValueError(f"Invalid approved {side} index reference")
    if not isinstance(index, dict) or index.get("schema") != "jjamtong.method-index.v1":
        raise ValueError(f"Unsupported {side} method index schema")
    try:
        validate_index(index)
    except (AttributeError, KeyError, TypeError, ValueError) as error:
        raise ValueError(f"Invalid {side} method index") from error
    if index.get("analysisRunId") != run or index["indexSha256"] != sha:
        raise ValueError(f"{side} method index does not match approved reference")
    config = index["config"]
    if not isinstance(config, dict) or (config.get("tools") is not None and not isinstance(config["tools"], dict)):
        raise ValueError(f"Invalid {side} analysis configuration")
    schema = config.get("schema")
    if schema is not None and schema != _METHODS_SCHEMA and not (
        isinstance(schema, str) and schema.casefold() == "unknown"
    ):
        raise ValueError(f"Unsupported {side} analysis schema")
    return {"analysisRunId": run, "indexSha256": sha}


def _static_tool(index, name):
    tools = index.get("staticEvidence")
    tool = tools.get(name) if isinstance(tools, dict) else None
    return tool if isinstance(tool, dict) else {}


def _tool_config(index, name, label):
    config = (index["config"].get("tools") or {}).get(name)
    if config is not None and not isinstance(config, dict):
        raise ValueError(f"Invalid {label} configuration")
    return config or {}


def _endpoint(record):
    try:
        return _method(record, "indexed endpoint")
    except ValueError:
        return None


def _entrypoint_facts(entrypoints, module, *, allow_empty):
    if not isinstance(entrypoints, list):
        return set(), False
    roots = {key for key in map(_endpoint, entrypoints) if key is not None and key[0] == module}
    return roots, (allow_empty or bool(roots)) and len(roots) == len(entrypoints)


def _conflicting_members(left, left_bounded, right, right_bounded):
    return (left_bounded and not right <= left) or (right_bounded and not left <= right)


def _copied_entrypoints(config, tool, module, label, *, allow_empty=False):
    configured, config_complete = _entrypoint_facts(config.get("entrypoints"), module, allow_empty=allow_empty)
    reported, graph_complete = _entrypoint_facts(tool.get("entrypoints"), module, allow_empty=allow_empty)
    if _conflicting_members(configured, config_complete, reported, graph_complete):
        raise ValueError(f"Invalid {label} configuration: conflicting entrypoints")
    # One complete list bounds the possible roots. Corroboration requires both copies.
    return configured | reported, config_complete or graph_complete, config_complete and graph_complete


def _package_name(value):
    # Scope rules are dotted Java identifiers, without ignorable characters.
    # JVM binary class names have a different grammar.
    return isinstance(value, str) and 0 < len(value) <= _PACKAGE_NAME_LIMIT and all(
        part and category(part[0]) in _PACKAGE_START_CATEGORIES
        and all(category(char) in _PACKAGE_PART_CATEGORIES for char in part[1:])
        for part in value.split(".")
    )


def _unknown_setting(value):
    return isinstance(value, str) and value.casefold() == "unknown"


def _known_text_setting(value):
    if isinstance(value, str) and _text(value) and not _unknown_setting(value):
        return value
    return None


def _copied_tool_settings(config, tool, label):
    settings, verified = {}, set()
    # create_index copies these fields for each tool, including optional fields.
    for field in _COPIED_TOOL_TEXT_FIELDS:
        configured = _known_text_setting(config.get(field))
        reported = _known_text_setting(tool.get(field))
        if configured is not None and reported is not None:
            if configured != reported:
                raise ValueError(f"Invalid {label} configuration: conflicting {field}")
            verified.add(field)
        settings[field] = configured or reported
    return settings, verified


def _parser_configuration(index, module, side):
    label = f"{side} JavaParser"
    config = _tool_config(index, "javaparser", label)
    parser = _static_tool(index, "javaparser")
    settings, verified = _copied_tool_settings(config, parser, label)
    roots, complete, verified_roots = _copied_entrypoints(config, parser, module, label, allow_empty=True)
    settings["entrypoints"] = roots if any(isinstance(copy.get("entrypoints"), list) for copy in (config, parser)) else None
    if verified_roots:
        verified.add("entrypoints")
    # create_index writes a null for each omitted setting. Only that null and
    # an absent or null static copy can verify an omitted optional setting.
    required = {"version"} | {field for field in _JAVAPARSER_OPTIONAL_COPIED_FIELDS
                              if field not in config or config[field] is not None or parser.get(field) is not None}
    # create_index retains these fields in staticEvidence only.
    reported = {field: _known_text_setting(parser.get(field)) for field in _JAVAPARSER_STATIC_FIELDS}
    missing = {field for field, value in reported.items() if value is None}
    return dict(settings, **reported), (required - verified) | missing, complete


def _java_runtime_settings(provenance):
    version = provenance.get("javaVersion")
    match = _JAVA_VERSION.fullmatch(version) if isinstance(version, str) else None
    if match is not None:
        release = match["release"].split(".")
        components = (*release, match["build"] or "0")
        # The grammar disallows padding. Compare by length first to avoid
        # converting arbitrarily large reported numbers.
        limit = (len(_JAVA_VERSION_MAX_COMPONENT), _JAVA_VERSION_MAX_COMPONENT)
        if any((len(component), component) > limit for component in components):
            match = None
    vendor = _known_text_setting(provenance.get("javaVendor"))
    if vendor is not None and (not vendor.isprintable()
                               or vendor.casefold() in ("n/a", "none", "null", "unspecified", "unavailable")):
        vendor = None
    return {
        "javaVersion": version if match is not None else None,
        "javaVendor": vendor,
    }


def _boot_dependencies(evidence):
    # Preserve exact ZIP entry identities separately from the 0.2.4 layout.
    if not isinstance(evidence, list):
        return {}, {}, False
    prefix, entries, direct_entries = "BOOT-INF/lib/", defaultdict(set), {}
    for item in evidence:
        if not isinstance(item, dict):
            continue
        entry, sha = item.get("entry"), item.get("sha256")
        if not isinstance(entry, str) or not entry.startswith(prefix):
            continue
        relative = entry[len(prefix):]
        if (not relative.endswith(".jar") or any(char in relative for char in "\\\0")
                or any(part in ("", ".", "..") for part in relative.split("/"))
                or not isinstance(sha, str) or not HEX64.fullmatch(sha)):
            continue
        entries[entry].add(sha)
        if "/" not in relative:
            direct_entries[entry] = entries[entry]
    complete = 1 <= len(direct_entries) == len(evidence) <= _BOOT_DEPENDENCY_LIMIT
    return entries, direct_entries, complete


def _versioned_wala_constraints(policy):
    # These implications describe the 0.2.4 adapter. The comparison can also
    # use them to test whether an unversioned peer could share that adapter.
    for field, interpreted in (("dependencyMode", "dependencyPolicy"), ("reachability", "reachabilityPolicy")):
        if policy[field] is not None and policy[interpreted] is None:
            yield field, set()
    release = policy["reportedBytecodeRelease"]
    if release is not None:
        yield "maximumBytecodeRelease", {mode for mode, (_, cap, _) in _WALA_JAVA_MODES.items() if release == cap}
    version = policy["javaVersion"]
    if version is not None:
        feature = re.split(r"[.+-]", version, maxsplit=1)[0]
        yield "javaVersion", {mode for mode, (features, _, _) in _WALA_JAVA_MODES.items() if feature in features}
    language = policy["parserSettings"]["languageLevel"]
    if language is not None:
        yield "languageLevel", {mode for mode, (_, _, level) in _WALA_JAVA_MODES.items() if language == level}
    class_sha = policy["classInputSha256"]
    if class_sha is not None:
        yield "classInputSha256", {_WALA_EXPLICIT_ROOT if class_sha == policy["artifactSha256"] else _WALA_SYNTHETIC_ROOTS}
    if policy["dependencies"]:
        yield "dependencyArtifacts", {_WALA_SYNTHETIC_ROOTS}
    # Usable identities are sufficient to disprove the configured-main shape.
    # Duplicates or unidentified roots still prevent proving list completeness.
    roots = policy["entrypoints"]
    if roots and (len(roots) != 1 or policy["mainRoot"] is None):
        yield "entrypoints", {_WALA_SYNTHETIC_ROOTS}


def _roots_within_scope(policy, include, excluded):
    return all(_includes_class(root[1], include, excluded) for root in policy["entrypoints"])


def _wala_possible_modes(policy):
    constraints = []
    if policy["dependencyPolicy"] is not None:
        constraints.append(({policy["dependencyPolicy"]}, "Invalid WALA dependencyMode"))
    if policy["reachabilityPolicy"] is not None:
        constraints.append(({policy["reachabilityPolicy"]}, "Invalid WALA reachability for reported dependencyMode"))

    if policy["adapterVersion"] == _WALA_JAVA_ADAPTER_VERSION:
        for field, allowed in _versioned_wala_constraints(policy):
            if field in ("javaVersion", "maximumBytecodeRelease"):
                error = f"Unsupported WALA {field} for reported analysis mode and adapterVersion"
            elif field == "entrypoints":
                error = "Invalid WALA entrypoints for configured-main analysis mode"
            else:
                error = f"Inconsistent WALA {field} for reported analysis mode"
            constraints.append((allowed, error))
        if not _roots_within_scope(policy, policy["includePackage"], policy["excludedPackages"]):
            constraints.append(({_WALA_EXPLICIT_ROOT}, "Invalid WALA entrypoints outside the synthetic root scope"))

    possible = set(_WALA_ENTRYPOINT_POLICIES.values())
    for allowed, error in constraints:
        possible.intersection_update(allowed)
        if not possible:
            raise ValueError(error)
    return possible


def _wala_policy(index, tool, module, side) -> dict:
    config = index["config"]
    scope = config.get("scope")
    scope = scope if isinstance(scope, dict) else {}
    include, excluded = (scope.get(field) for field in _PACKAGE_SCOPE_FIELDS)
    label = f"{side} WALA"
    wala_config = _tool_config(index, "wala", label)
    settings, verified_settings = _copied_tool_settings(wala_config, tool, label)
    parser_settings, parser_unverified, parser_roots_complete = _parser_configuration(index, module, side)
    provenance = index.get("provenance")
    provenance = provenance if isinstance(provenance, dict) else {}
    adapter = _known_text_setting(config.get("adapter"))
    reported_adapter = _known_text_setting(provenance.get("adapterVersion"))
    if adapter is not None and reported_adapter is not None and adapter != reported_adapter:
        raise ValueError("Adapter version differs between index configuration and provenance")
    adapter_verified = adapter is not None and adapter == reported_adapter
    adapter_version = adapter or reported_adapter
    dependency_mode = _known_text_setting(provenance.get("dependencyMode"))
    dependency_policy = (_WALA_ENTRYPOINT_POLICIES.get(dependency_mode)
                         if dependency_mode is not None else None)
    reachability = _known_text_setting(tool.get("reachability"))
    reachability_policy = reachability if reachability in _WALA_ENTRYPOINT_POLICIES.values() else None
    application_only = tool.get("applicationOnly")
    reported_release = provenance.get("maximumBytecodeRelease")
    if type(reported_release) is not int:
        reported_release = None
    bytecode_release = reported_release if reported_release is not None and reported_release > 0 else None
    # Either copy can supply roots for conflict detection. Completeness needs
    # both copies and a valid list, regardless of how many roots are usable.
    roots, entrypoints_bounded, entrypoints_complete = _copied_entrypoints(wala_config, tool, module, label)
    mains = {root for root in roots if root[2:] == ("main", "([Ljava/lang/String;)V")}
    main_root = next(iter(mains)) if len(mains) == 1 else None
    inputs = index.get("input")
    inputs = inputs if isinstance(inputs, dict) else {}
    artifact_sha = index["buildIdentity"]["artifactSha256"].lower()
    original_sha, class_sha = inputs.get("artifactSha256"), inputs.get("classInputSha256")
    # create_index verifies the original against the build identity for every adapter.
    if isinstance(original_sha, str) and HEX64.fullmatch(original_sha) and original_sha != artifact_sha:
        raise ValueError("Inconsistent WALA artifactSha256 for reported original")
    if not isinstance(class_sha, str) or not HEX64.fullmatch(class_sha):
        class_sha = None
    dependency_entries, dependencies, dependencies_complete = _boot_dependencies(inputs.get("dependencyArtifacts"))
    exclusions = (tuple(filter(_package_name, excluded))
                  if isinstance(excluded, list) and len(excluded) <= _PACKAGE_RULE_LIMIT else ())
    return dict(settings, **_java_runtime_settings(provenance), adapterVersion=adapter_version,
                  adapterVerified=adapter_verified, verifiedSettings=verified_settings,
                  schemaKnown=config.get("schema") == _METHODS_SCHEMA,
                  kind=_known_text_setting(tool.get("kind")),
                  parserSettings=parser_settings, parserUnverified=parser_unverified, parserRootsComplete=parser_roots_complete,
                  reportedBytecodeRelease=reported_release,
                  artifactSha256=artifact_sha, classInputSha256=class_sha, dependencies=dependencies,
                  dependencyEntries=dependency_entries,
                  dependenciesComplete=dependencies_complete, dependencyArtifactsReported="dependencyArtifacts" in inputs,
                  dependencyMode=dependency_mode, dependencyPolicy=dependency_policy,
                  reachability=reachability, reachabilityPolicy=reachability_policy,
                  applicationOnly=application_only if type(application_only) is bool else None,
                  maximumBytecodeRelease=bytecode_release, mainRoot=main_root, entrypoints=roots,
                  entrypointsBounded=entrypoints_bounded, entrypointsComplete=entrypoints_complete,
                  includePackage=include if _package_name(include) else None, excludedPackages=frozenset(exclusions),
                  exclusionsComplete=isinstance(excluded, list) and len(exclusions) == len(excluded))


def _check_boot_artifact_facts(policies, versioned):
    # Outside the known Boot contract, reachability describes root selection.
    # Each index needs its own direct loading report to identify the hashed bytes.
    loading_policies = [policy for policy in policies
                        if versioned or policy["dependencyPolicy"] == _WALA_SYNTHETIC_ROOTS]
    entry_facts = [policy["dependencyEntries"] if policy["dependencyPolicy"] == _WALA_SYNTHETIC_ROOTS
                   else policy["dependencies"] for policy in loading_policies]
    for policy, entries in zip(loading_policies, entry_facts):
        if any(len(shas) > 1 for shas in entries.values()):
            raise ValueError("Inconsistent WALA dependencyArtifacts digests for one archive entry")
        if versioned and len(policy["dependencies"]) > _BOOT_DEPENDENCY_LIMIT:
            raise ValueError(f"Unsupported WALA dependencyArtifacts: more than {_BOOT_DEPENDENCY_LIMIT} entries")

    if len(loading_policies) != len(policies):
        return
    before, after = policies
    if before["artifactSha256"] != after["artifactSha256"]:
        # A normalized classes JAR has no nested archives. It cannot also be
        # the original Boot JAR in a pair using the same analysis mode.
        if versioned and any(policy["classInputSha256"] == peer["artifactSha256"]
                             for policy, peer in (policies, policies[::-1])):
            raise ValueError("Inconsistent WALA classInputSha256: normalized input equals peer original")
        return

    left, right = entry_facts
    if any(left[entry] != right[entry] for entry in left.keys() & right.keys()):
        raise ValueError("Inconsistent WALA dependencyArtifacts for the same original artifact")
    if not versioned:
        return
    # Apply the producer's layout only to inventory limits and completeness.
    left, right = before["dependencies"], after["dependencies"]
    if (_conflicting_members(left.keys(), before["dependenciesComplete"], right.keys(), after["dependenciesComplete"])
            or len(left.keys() | right.keys()) > _BOOT_DEPENDENCY_LIMIT):
        raise ValueError("Inconsistent WALA dependencyArtifacts for the same original artifact")
    # The producer publishes the archive traversal order used to load libraries.
    # A partial list establishes entry facts, but does not establish that order.
    if all(policy["dependenciesComplete"] for policy in policies) and tuple(left) != tuple(right):
        raise ValueError("Inconsistent WALA dependencyArtifacts loading order for the same original artifact")


def _boot_class_input_mismatch(policies):
    before, after = policies
    left, right = before["classInputSha256"], after["classInputSha256"]
    if before["artifactSha256"] != after["artifactSha256"] or left is None or right is None or left == right:
        return False
    # AnalysisInput writes sorted class entries with a fixed timestamp.
    # BootInputOracle checks repeated extraction under the same runtime;
    # the JAR writer belongs to the JDK, so bind this rule to its reported identity.
    same_runtime = all(before[field] is not None and before[field] == after[field] for field in _WALA_JAVA_SETTINGS)
    if same_runtime and all(policy["adapterVerified"] and policy["adapterVersion"] == _WALA_JAVA_ADAPTER_VERSION
                            and policy["dependencyPolicy"] == _WALA_SYNTHETIC_ROOTS for policy in policies):
        raise ValueError("Inconsistent WALA classInputSha256 for the same original Boot artifact")
    return True


def _check_unpublished_tool_fields(settings, fields, label, *, placement=False):
    for field in fields:
        value = settings.get(field)
        if value is not None and not _unknown_setting(value):
            suffix = " placement" if placement else ""
            raise ValueError(f"Incompatible comparison scope: configSha256 (unsupported {label} {field}{suffix})")


def _check_tool_settings(index, policy, versioned):
    for name, label, reported, fixed, optional_static, unpublished_copies in (
        ("wala", "WALA", policy, _WALA_GRAPH_SETTINGS, _WALA_OPTIONAL_STATIC_FIELDS, ()),
        ("javaparser", "JavaParser", policy["parserSettings"], _JAVAPARSER_SETTINGS,
         _JAVAPARSER_OPTIONAL_STATIC_FIELDS, _JAVAPARSER_OPTIONAL_COPIED_FIELDS),
    ):
        config = _tool_config(index, name, label)
        graph = _static_tool(index, name)
        # create_index takes the same configuration fields from every adapter.
        _check_unpublished_tool_fields(config, _STATIC_ONLY_TOOL_FIELDS, label, placement=True)
        if versioned:
            for field, expected in fixed.items():
                if reported[field] is not None and reported[field] != expected:
                    raise ValueError(f"Incompatible comparison scope: configSha256 (unsupported {label} {field})")
            _check_unpublished_tool_fields(graph, optional_static, label, placement=True)
            for copy in (config, graph):
                _check_unpublished_tool_fields(copy, unpublished_copies, label)

        # Other producers can report these static fields. An explicit marker
        # or malformed value still leaves the affected tool unverified.
        unverified = set()
        for field, expected_type in optional_static.items():
            raw = graph.get(field)
            if expected_type is str:
                value = _known_text_setting(raw)
            else:
                value = raw if isinstance(raw, expected_type) else None
            reported[field] = value
            if raw is not None and value is None:
                unverified.add(field)
        if name == "wala":
            policy["walaUnverified"] = unverified
        else:
            policy["parserUnverified"].update(unverified)


def _common_wala_modes(policies, local_modes, versioned, package_scope):
    shared_modes = set.intersection(*local_modes)
    if not shared_modes:
        raise ValueError("Incompatible comparison scope: WALA analysis mode")
    if versioned:
        for policy in policies:
            # The other index can establish producer constraints without
            # verifying this index's version or filling in its omissions.
            if policy["adapterVersion"] is None:
                for field, allowed in _versioned_wala_constraints(policy):
                    shared_modes &= allowed
                    if not shared_modes:
                        raise ValueError(f"Incompatible comparison scope: WALA {field}")
            if _WALA_SYNTHETIC_ROOTS in shared_modes and not _roots_within_scope(policy, *package_scope):
                shared_modes.discard(_WALA_SYNTHETIC_ROOTS)
                if not shared_modes:
                    raise ValueError("Incompatible comparison scope: WALA entrypoints outside the synthetic root scope")
    return shared_modes


def _entrypoint_records(roots):
    return [dict(zip(("module", "class", "name", "descriptor"), root)) for root in sorted(roots)]


def _comparison_config_sha(before, after, before_policy, after_policy, package_scope):
    policies = (before_policy, after_policy)
    left_adapter, right_adapter = (policy["adapterVersion"] for policy in policies)
    if left_adapter is not None and right_adapter is not None and left_adapter != right_adapter:
        raise ValueError("Incompatible comparison scope: configSha256 (adapter version)")
    versioned = (left_adapter or right_adapter) == _WALA_JAVA_ADAPTER_VERSION
    unverified_adapter = not all(policy["adapterVerified"] for policy in policies)
    for index, policy in zip((before, after), policies):
        _check_tool_settings(index, policy, versioned)
    local_modes = tuple(map(_wala_possible_modes, policies))
    missing_policy = any(policy["dependencyPolicy"] is None or policy["reachabilityPolicy"] is None
                         for policy in policies)
    for field in _WALA_COMPARISON_SETTINGS:
        left, right = (policy[field] for policy in policies)
        if left is None or right is None:
            missing_policy = True
        elif left != right:
            raise ValueError(f"Incompatible comparison scope: WALA {field}")

    if _conflicting_members(before_policy["excludedPackages"], before_policy["exclusionsComplete"],
                            after_policy["excludedPackages"], after_policy["exclusionsComplete"]):
        raise ValueError("Incompatible comparison scope: configSha256 (excludedPackages)")
    missing_scope = set()
    left_include, right_include = (policy["includePackage"] for policy in policies)
    if left_include is not None and right_include is not None and left_include != right_include:
        raise ValueError("Incompatible comparison scope: configSha256 (includePackage)")
    if left_include is None or right_include is None:
        missing_scope.add("includePackage")
    if not all(policy["exclusionsComplete"] for policy in policies):
        missing_scope.add("excludedPackages")
    missing_wala = set()
    for field in _COPIED_TOOL_TEXT_FIELDS:
        left, right = (policy[field] for policy in policies)
        if left is not None and right is not None and left != right:
            raise ValueError(f"Incompatible comparison scope: configSha256 (WALA {field})")
        if not all(field in policy["verifiedSettings"] for policy in policies):
            missing_wala.add(field)
    shared_modes = _common_wala_modes(policies, local_modes, versioned, package_scope)
    boot_mode = shared_modes == {_WALA_SYNTHETIC_ROOTS}
    if boot_mode:
        _check_boot_artifact_facts(policies, versioned)
    class_input_mismatch = boot_mode and _boot_class_input_mismatch(policies)
    for policy, modes in zip(policies, local_modes):
        policy["classInputMismatch"] = class_input_mismatch
        # A peer can constrain root selection under 0.2.4. Other producers
        # need their own mode report to establish how their roots were selected.
        entrypoint_modes = shared_modes if versioned else modes
        policy["entrypointPolicy"] = next(iter(entrypoint_modes)) if len(entrypoint_modes) == 1 else None
        recorded_by_versioned_producer = (policy["adapterVersion"] == _WALA_JAVA_ADAPTER_VERSION
                                          and policy["dependencyArtifactsReported"])
        policy["dependencyArtifactsIncomplete"] = (versioned and not policy["dependenciesComplete"]
                                                   and (boot_mode or recorded_by_versioned_producer))

    left_parser, right_parser = (policy["parserSettings"] for policy in policies)
    for label, fields, (left_settings, right_settings), unverified in (
        ("WALA", _WALA_OPTIONAL_STATIC_FIELDS, policies, "walaUnverified"),
        ("JavaParser", left_parser, (left_parser, right_parser), "parserUnverified"),
    ):
        for field in fields:
            left, right = left_settings[field], right_settings[field]
            if left is not None and right is not None:
                if field == "entrypoints":
                    conflict = _conflicting_members(left, before_policy["parserRootsComplete"],
                                                    right, after_policy["parserRootsComplete"])
                else:
                    conflict = left != right
                if conflict:
                    raise ValueError(f"Incompatible comparison scope: configSha256 ({label} {field})")
            for value, peer, policy in ((left, right, before_policy), (right, left, after_policy)):
                if value is None and peer is not None:
                    policy[unverified].add(field)
    missing_wala.update(before_policy["walaUnverified"] | after_policy["walaUnverified"])
    missing_parser = before_policy["parserUnverified"] | after_policy["parserUnverified"]
    explicit_entrypoints = None
    if all(policy["entrypointPolicy"] == _WALA_EXPLICIT_ROOT for policy in policies):
        left, right = (policy["entrypoints"] for policy in policies)
        left_bounded, right_bounded = (policy["entrypointsBounded"] for policy in policies)
        if (_conflicting_members(left, left_bounded, right, right_bounded)
                or (versioned and len(left | right) > 1)):
            raise ValueError("Incompatible comparison scope: configSha256 (WALA entrypoints)")
        if all(policy["entrypointsComplete"] for policy in policies):
            explicit_entrypoints = _entrypoint_records(left)
        else:
            missing_wala.add("entrypoints")
    elif not boot_mode:
        missing_wala.add("entrypoints")
    # Generated roots describe one build. Explicit roots identify the configuration.
    omit_wala = missing_wala | {"entrypoints"}
    missing_schema = not all(policy["schemaKnown"] for policy in policies)
    digests = []
    for index, policy in zip((before, after), policies):
        config = dict(index["config"])
        if unverified_adapter:
            config.pop("adapter", None)
        if missing_schema:
            config.pop("schema", None)
        tools, scope = config.get("tools") or {}, config.get("scope")
        scope = scope if isinstance(scope, dict) else {}
        scope = {field: value for field, value in scope.items() if field not in missing_scope}
        wala = {field: value for field, value in (tools.get("wala") or {}).items()
                if field not in omit_wala and field not in _STATIC_ONLY_TOOL_FIELDS}
        if explicit_entrypoints is not None:
            wala["entrypoints"] = explicit_entrypoints
        parser = {field: value for field, value in (tools.get("javaparser") or {}).items()
                  if field not in _STATIC_ONLY_TOOL_FIELDS}
        for field, value in policy["parserSettings"].items():
            if field in _STATIC_ONLY_TOOL_FIELDS:
                continue
            if field in missing_parser:
                parser.pop(field, None)
            elif field == "entrypoints" and value is not None:
                parser[field] = _entrypoint_records(value)
            else:
                parser[field] = value
        digests.append(digest(dict(config, scope=scope, tools=dict(tools, wala=wala, javaparser=parser))))
    if digests[0] != digests[1]:
        raise ValueError("Incompatible comparison scope: configSha256")
    if (missing_policy or missing_scope or missing_wala or unverified_adapter or missing_parser or missing_schema
            or class_input_mismatch):
        return None
    # Bind the settings stored outside config by create_index as well.
    return digest({"indexConfigSha256": digests[0],
                   "javaparser": {field: left_parser[field]
                                  for field in (*_JAVAPARSER_STATIC_FIELDS, *_JAVAPARSER_OPTIONAL_STATIC_FIELDS)
                                  if left_parser[field] is not None},
                   **{field: before_policy[field] for field in (*_WALA_COMPARISON_SETTINGS, *_WALA_OPTIONAL_STATIC_FIELDS)
                      if before_policy[field] is not None}})


def _unique_declaration(key, declarations, inventory):
    matches = declarations.get(key, ())
    return matches[0] if inventory[key] == len(matches) == 1 else None


def _wala_declarations(methods, inventory):
    combined = Counter(map(_endpoint, inventory))
    by_key = defaultdict(list)
    for declaration in methods:
        by_key[_endpoint(declaration)].append(declaration)
    return by_key, combined


def _wala_declaration_kind(method):
    abstract, native, has_body = method.get("abstract"), method.get("native"), method.get("hasBody")
    if (not all(type(flag) is bool for flag in (abstract, native, has_body))
            or (abstract and native) or has_body != (not (abstract or native))):
        return None
    if abstract:
        return "abstract"
    if native:
        return "native"
    return "concrete"


def _has_calling_declaration(key, declarations, inventory):
    method = _unique_declaration(key, declarations, inventory)
    return (method is not None and method.get("reachable") is True
            and _wala_declaration_kind(method) == "concrete")


def _wala_entrypoints_known(policy, declarations, inventory, *, require_unique_roots=True):
    roots, entrypoint_policy = policy["entrypoints"], policy["entrypointPolicy"]
    if not policy["entrypointsComplete"]:
        return False
    if entrypoint_policy == _WALA_EXPLICIT_ROOT:
        include, excluded = policy["includePackage"], policy["excludedPackages"]
        if include is None or not policy["exclusionsComplete"]:
            return True
        # Explicit roots outside the filter can seed the graph without appearing in its inventory.
        return all(not _includes_class(root[1], include, excluded)
                   or _has_calling_declaration(root, declarations, inventory) for root in roots)
    if entrypoint_policy != _WALA_SYNTHETIC_ROOTS:
        return policy["mainRoot"] is not None and len(roots) == 1
    # The analyzer generates a root for every included non-abstract,
    # non-native declaration. The caller has already validated the inventory keys.
    expected = set()
    for key, methods in declarations.items():
        for method in methods:
            kind = _wala_declaration_kind(method)
            if kind is None:
                return False
            if kind == "concrete":
                # Generated roots are a set of signatures. A path consumer
                # may check uniqueness separately at each individual hop.
                if not inventory[key] or method.get("reachable") is not True:
                    return False
                if require_unique_roots and (len(methods) != 1 or inventory[key] != 1):
                    return False
                expected.add(key)
    return roots == expected


def _package_exclusion(owner, include, excluded):
    # A reported filter still rules out endpoints when the other filter is unknown.
    prefix = owner
    while excluded and prefix:
        if prefix in excluded:
            return "excluded-package"
        prefix = prefix.rpartition(".")[0]
    if include is not None and owner != include and not owner.startswith(include + "."):
        return "outside-include-package"
    return None


def _includes_class(owner, include, excluded):
    return _package_exclusion(owner, include, excluded) is None


def _wala_call_owner_known(key, module, scope, declarations, inventory):
    return (key is not None and key[0] == module and _includes_class(key[1], *scope)
            and _has_calling_declaration(key, declarations, inventory))


def _wala_target_issue(record, target, module, scope, declarations, inventory):
    if record.get("kind") != "possible-call":
        return "CALL_KIND_UNSUPPORTED"
    if target is None:
        return "TARGET_IDENTITY_UNKNOWN"
    if target[0] != module:
        return "TARGET_MODULE_UNSUPPORTED"
    if not _includes_class(target[1], *scope):
        return "TARGET_OUTSIDE_PACKAGE_SCOPE"
    return _wala_destination_issue(target, declarations, inventory)


def _wala_destination_issue(target, declarations, inventory):
    destinations = declarations.get(target, ())
    if not inventory[target] or not destinations:
        return "TARGET_NOT_INDEXED"
    if inventory[target] != 1 or len(destinations) != 1:
        return "TARGET_AMBIGUOUS"
    declaration = destinations[0]
    kind = _wala_declaration_kind(declaration)
    if kind is None:
        return "TARGET_DECLARATION_UNVERIFIED"
    if kind == "abstract":
        return "TARGET_ABSTRACT"
    if declaration.get("reachable") is not True:
        return "TARGET_REACHABILITY_UNVERIFIED"
    return None


def _declaration_diagnostic_known(owner, field, reason, declarations, inventory, include, excluded):
    exclusion = _package_exclusion(owner[1], include, excluded)
    if field == "excluded":
        return (exclusion is not None and reason == exclusion
                and not declarations.get(owner) and not inventory[owner])
    method = _unique_declaration(owner, declarations, inventory)
    if exclusion is not None or method is None:
        return False
    kind = _wala_declaration_kind(method)
    # Older WALA indexes also report abstract declarations as bodyless.
    return ((reason == "no-body-declaration" and kind == "abstract")
            or (reason == "native-body-unavailable" and kind == "native"))


def _wala_candidates(index, tool, caller, policy, package_scope):
    unknown = {reason for field, reason in _WALA_JAVA_SETTINGS.items() if policy[field] is None}
    if not policy["schemaKnown"]:
        unknown.add("ANALYSIS_SCHEMA_UNKNOWN")
    if policy["parserUnverified"] - {"languageLevel"}:
        unknown.add("JAVAPARSER_CONFIGURATION_UNKNOWN")
    if "languageLevel" in policy["parserUnverified"]:
        unknown.add("JAVAPARSER_LANGUAGE_LEVEL_UNKNOWN")
    if policy["maximumBytecodeRelease"] is None:
        unknown.add("WALA_MAXIMUM_BYTECODE_RELEASE_UNKNOWN")
    if policy["dependencyPolicy"] is None:
        unknown.add("WALA_DEPENDENCY_MODE_UNKNOWN")
    if policy["dependencyArtifactsIncomplete"]:
        unknown.add("WALA_DEPENDENCY_ARTIFACTS_UNKNOWN")
    if policy["classInputMismatch"]:
        unknown.add("WALA_CLASS_INPUT_DIGEST_MISMATCH")
    if not policy["adapterVerified"]:
        unknown.add("ADAPTER_VERSION_UNKNOWN")
    include, excluded = policy["includePackage"], policy["excludedPackages"]
    if include is None or not policy["exclusionsComplete"]:
        unknown.add("WALA_PACKAGE_SCOPE_UNKNOWN")
    missing, gaps = set(), set()
    if not tool:
        return "missing", None, sorted(unknown | {"WALA_NOT_COLLECTED"})
    declarations, inventory, records = tool.get("methods"), index["methods"], tool.get("calls")
    verified_settings = policy["verifiedSettings"]
    graph_settings_known = _WALA_GRAPH_IDENTITY.keys() <= verified_settings
    if (policy["reachabilityPolicy"] is None or policy["applicationOnly"] is not True or not graph_settings_known
            or policy["kind"] is None or policy["walaUnverified"]):
        unknown.add("WALA_SCOPE_UNKNOWN")
    if policy["reflectionPolicy"] != "not-inferred" or "reflectionPolicy" not in verified_settings:
        unknown.add("WALA_REFLECTION_POLICY_UNKNOWN")
    if (policy["adapterVerified"] and graph_settings_known
            and policy["adapterVersion"] != _WALA_JAVA_ADAPTER_VERSION):
        unknown.add("WALA_DIAGNOSTIC_SCOPE_UNKNOWN")
    entrypoints_known = policy["entrypointsComplete"] and (
        policy["entrypointPolicy"] is not None
        or (policy["mainRoot"] is not None and len(policy["entrypoints"]) == 1))

    combined, by_key = Counter(), defaultdict(list)

    def call_owner_known(key):
        return _wala_call_owner_known(key, caller[0], package_scope, by_key, combined)

    if isinstance(declarations, list) and isinstance(inventory, list):
        by_key, combined = _wala_declarations(declarations, inventory)
        selected = by_key.get(caller, ())
        if combined[caller] > 1 or len(selected) > 1:
            missing.add("CALLER_AMBIGUOUS")
        elif None in combined or None in by_key:
            missing.add("INVENTORY_UNKNOWN")
        elif combined[caller] != 1 or not selected:
            missing.add("CALLER_NOT_INDEXED")
        elif not _has_calling_declaration(caller, by_key, combined):
            unknown.add("CALLER_COVERAGE_UNKNOWN")

        if any(not _includes_class(key[1], *package_scope) for key in by_key if key is not None):
            unknown.add("WALA_PACKAGE_SCOPE_UNKNOWN")
        if None not in by_key:
            entrypoints_known = _wala_entrypoints_known(policy, by_key, combined)
    else:
        missing.add("INVENTORY_NOT_COLLECTED")

    for field, reason in (("unresolved", "UNRESOLVED_CALLS"), ("excluded", "EXCLUDED_CALLS")):
        items = tool.get(field)
        if not isinstance(items, list):
            unknown.add("DIAGNOSTICS_NOT_COLLECTED")
            continue
        for item in items:
            owner = None
            if isinstance(item, dict) and ("caller" in item) != ("method" in item):
                owner = _endpoint(item.get("caller", item.get("method")))
            if owner is None or owner[0] != caller[0]:
                gaps.add("DIAGNOSTIC_OWNER_UNKNOWN")
                continue
            if "caller" in item:
                owner_known = call_owner_known(owner)
            else:
                owner_known = _declaration_diagnostic_known(owner, field, item.get("reason"),
                                                            by_key, combined, include, excluded)
            if not owner_known:
                gaps.add("DIAGNOSTIC_OWNER_UNKNOWN")
            if owner == caller:
                gaps.add(reason)

    if not entrypoints_known:
        unknown.add("WALA_ENTRYPOINTS_UNKNOWN")
    if not isinstance(records, list):
        missing.add("CALLS_NOT_COLLECTED")
    elif not records:
        # WALA refuses to publish a globally empty call list.
        missing.add("WALA_CALLS_EMPTY")
    if missing:
        return "missing", None, sorted(unknown | gaps | missing)

    calls = []
    verified_edge = False
    for record in records:
        owner = _endpoint(record.get("caller")) if isinstance(record, dict) else None
        if not call_owner_known(owner):
            gaps.add("CALL_OWNER_UNKNOWN")
            continue
        target = _endpoint(record.get("target"))
        reason = _wala_target_issue(record, target, caller[0], package_scope, by_key, combined)
        if reason is None:
            verified_edge = True
            if owner == caller:
                calls.append(record)
        elif owner == caller:
            gaps.add(reason)

    # A nonempty list can still lack any usable edge from the reported graph.
    if not verified_edge:
        return "missing", None, sorted(unknown | gaps | {"WALA_CALLS_UNVERIFIED"})

    # An application-only CHA site can return an application target after
    # dropping library targets. v1 reports no dispatch or coverage evidence
    # for those omissions when a site has surviving targets.
    if calls:
        unknown.add("WALA_MIXED_TARGET_COVERAGE_UNKNOWN")
    coverage = "partial" if gaps else "unknown" if unknown else "complete"
    return coverage, calls, sorted(gaps | unknown)


def compare_call_targets_from_indexes(before, after, caller, *, before_ref, after_ref):
    """Compare one exact JVM caller's WALA candidates in two method-index v1 results.

    Supply the unchanged in-memory results of ``create_index`` and separately
    authorized references for each side. The caller selects the source and checks
    read authority first. Each reference supplies ``analysisRunId`` and the pinned
    ``indexSha256`` from that trusted selection. The function validates each index
    and checks both fields against its reference. It performs no I/O or analysis.
    Invalid or mismatched references, indexes and comparison scopes raise ValueError.
    The outer index and inner analysis each have a v1 schema. An explicitly
    unsupported analysis schema raises ValueError. An unreported analysis schema
    yields ``ANALYSIS_SCHEMA_UNKNOWN`` and leaves ``configSha256`` unset.

    The repository and module must agree. Conflicting reported analysis settings,
    including the dependency loading mode and exact Java runtime version and
    vendor in provenance, raise ValueError. A missing or unrecognized runtime
    value yields ``JAVA_VERSION_UNKNOWN`` or ``JAVA_VENDOR_UNKNOWN`` on that side.
    The runtime fields identify the reported release and vendor. v1 provides
    no JDK image digest. Each index constrains which analysis modes are possible.
    A valid reported original artifact digest must agree with the build identity
    across all adapter versions.
    With a recorded Java adapter version of ``0.2.4``, plain JAR analysis uses
    a configured main, JDK 17 or 21, a bytecode cap of 17 and parser level
    ``JAVA_17``. Boot JAR analysis uses generated roots, JDK 21, cap 21 and
    parser level ``JAVA_21``. A validated class-input digest equal to the
    original identifies plain mode. A different digest or an unambiguous
    nested dependency identifies Boot mode. These packaging implications are
    scoped to ``0.2.4``. For that contract, each index in a common Boot
    comparison needs its own nonempty, complete nested dependency list.
    An absent, empty or incomplete list yields ``WALA_DEPENDENCY_ARTIFACTS_UNKNOWN``
    on that side, including when its adapter version is unreported.
    Identical records count once as packaging evidence and do not establish
    completeness. When both sides explicitly report direct Boot loading, an
    exact library path in the same original archive must have the same digest,
    even in partial lists or below a subdirectory of ``BOOT-INF/lib``. For a
    side whose ``0.2.4`` Boot loading is inferred, only direct children of
    ``BOOT-INF/lib`` carry that identity. A missing loading mode stays
    unverified even when reachability is reported.
    Under ``0.2.4`` complete lists contain direct library entries only, more
    than 256 distinct direct entries raise ValueError, and complete lists for
    the same original must agree in membership and loading order.
    The ``0.2.4`` Boot producer writes a sorted, fixed-timestamp class JAR.
    Two valid class-input digests for the same original must agree when both
    indexes verify that adapter, explicitly report Boot loading and report
    the same known Java version and vendor. A mismatch under those conditions
    raises ValueError. For otherwise compatible indexes that share a Boot mode,
    a mismatch with unverified normalization conditions yields
    ``WALA_CLASS_INPUT_DIGEST_MISMATCH`` on both sides and leaves ``configSha256``
    unset. Available lists yield ``PARTIAL`` with usable candidates. An absent
    or invalid digest supplies no mismatch evidence.
    Both indexes must permit a common mode. When either index identifies the
    versioned adapter, its runtime, bytecode and packaging constraints apply
    to the reported facts on both sides. An omitted version stays unverified.
    Missing required settings or an unreported adapter version limit coverage and leave
    ``configSha256`` unset. For ``0.2.4``, concrete unsupported dependency modes,
    reachability policies, tool settings and parser language levels raise
    ValueError. Under this contract JavaParser omits algorithm, reflection
    policy and entrypoints. It also omits reachability and application-only
    scope, and WALA omits language level. Any non-null value other than an
    explicit ``unknown`` marker in one of those unsupported settings raises
    ValueError, including malformed values.
    Across adapter versions, the index records null in configuration when the
    tool omits a copied setting. For optional JavaParser settings, that null
    with an absent or null static copy verifies omission. A missing
    configuration key, an explicit ``unknown`` marker or a malformed value
    in an otherwise supported setting leaves the affected index unverified.
    For other adapters, reported WALA language level and JavaParser reachability
    and application-only scope must agree when both sides provide a concrete
    value. The shared digest includes those values. If only one side provides
    a value, the other side's setting is unverified and the digest is unset.
    An explicit unknown marker or malformed value also limits coverage.
    Reported JavaParser language levels are compared directly for every adapter
    version. A missing level yields ``JAVAPARSER_LANGUAGE_LEVEL_UNKNOWN``.
    Concrete dependency mode and reachability identifiers must agree for other
    versions as well.
    The adapter version is recorded in configuration and provenance.
    Either copy of the adapter version can constrain the possible modes.
    Both copies must agree to verify the version for coverage and the digest.
    Conflicting known versions raise ValueError. The pinned configuration and
    the static evidence likewise carry copies of the tools' version, algorithm,
    reflection policy and entrypoints when reported. The index stores tool kind,
    reachability, application-only scope and language level in static evidence
    across adapter versions. A concrete value for any of those fields in the
    copied configuration raises ValueError. A surviving value or root
    identity can establish a contradiction while the uncorroborated copy still
    limits coverage. Incomplete JavaParser settings yield
    ``JAVAPARSER_CONFIGURATION_UNKNOWN``. The supported dependency modes are
    ``published-Maven-Central-binaries`` (explicit roots) and
    ``boot-nested-libraries-from-exact-artifact`` (generated roots). Either
    dependency mode or reachability can report the entrypoint policy. Without
    the ``0.2.4`` contract, each index must report the explicit policy before
    the lists are compared as settings. A list's shape alone leaves an
    unreported policy unverified. Under ``0.2.4``, the shared mode can also
    establish the applicable root rules. When the explicit policy applies
    on both sides, complete lists must agree by JVM identity. A complete
    copy also bounds the identities known from a partial peer list.
    Java adapter ``0.2.4`` uses WALA ``1.9.0`` with algorithm ``CHA``,
    application-only static candidates and reflection policy ``not-inferred``.
    It uses JavaParser ``3.28.2`` with kind ``declaration-resolution``. The
    adapter's root rules apply when WALA tool markers are missing. Under this
    adapter, known identities constrain the mode even with a partial list.
    Corroborated complete explicit root lists bind their identities in the
    comparison digest. Generated roots describe the build
    and must satisfy the known package filters from both sides under ``0.2.4``.
    The shared digest also binds the runtime, bytecode release cap, dependency
    mode, reachability, WALA kind and application-only scope, and JavaParser
    kind and language level recorded outside the original configuration. A missing or invalid cap yields
    ``WALA_MAXIMUM_BYTECODE_RELEASE_UNKNOWN`` and leaves the shared digest empty.
    ``indexConfigSha256`` reports the original configuration digest for each side.
    Both references retain the original index digests.
    Callers and targets use the full module, class, name and descriptor.
    The result from ``compare_call_targets`` includes each build and adds
    ``beforeRef``, ``afterRef`` and per-side ``coverageReasons``. A caller missing
    from either inventory, duplicate caller or unavailable list yields
    ``UNRESOLVED``. WALA requires at least one valid edge in the whole analysis.
    Both endpoints of each usable edge must match unique reachable declarations
    within the known package filters from both indexes. A partial exclusion list
    still filters endpoints by its valid rules. Each of those rules must be
    present in a peer's complete list, which can be empty. Missing filters
    still limit coverage on the side that omitted them. Declarations must have consistent
    boolean body, abstract and native flags. Its caller must have a concrete
    body. A reachable native target can still be a candidate. An abstract target
    contradicts the graph contract and yields ``TARGET_ABSTRACT``.
    A reachable caller can still contribute zero candidates. Available diagnostic
    reasons survive an unavailable call list. A valid list with
    unresolved or excluded calls, uncertain endpoints or incomplete coverage
    evidence yields ``PARTIAL``. For a caller with surviving targets, v1 cannot
    tell whether the application-only graph filtered additional library targets
    at those sites. The result keeps the evidenced targets and reports
    ``WALA_MIXED_TARGET_COVERAGE_UNKNOWN``. Completeness for an empty candidate list
    requires a reachable caller with a body, reported package filters, the
    ``not-inferred`` reflection policy and both diagnostic lists from a producer
    with a verified diagnostic contract (Java adapter ``0.2.4`` with WALA
    ``1.9.0`` and algorithm ``CHA``). Other reported combinations retain
    evidenced candidates and report ``WALA_DIAGNOSTIC_SCOPE_UNKNOWN``.
    For verified ``0.2.4`` graph coverage the root evidence must identify one
    configured ``void main(String[])`` entrypoint or the full synthetic root
    inventory. Roots within the reported scope must match unique reachable declarations with a concrete body and
    non-abstract, non-native flags. The generated inventory also verifies the
    declaration flags of methods that are absent from its roots. A call-site
    diagnostic with an unverified owner limits coverage even when it names a
    different overload. A diagnostic for a verified different caller leaves the
    selected caller's coverage unchanged.
    A bodyless declaration diagnostic must match a unique declaration with the
    corresponding native or abstract flags. A declaration exclusion must agree
    with the package filter and name a method absent from the inventories.
    Candidate sets describe membership independently of call-site location. In a
    partial comparison, one-sided membership may reflect a gap on the other
    side. Candidate membership alone cannot establish deletion or execution.
    JAR reanalysis and file-based commands are outside this API.

    Given ``old_index`` and ``new_index`` from ``create_index``, and references
    returned by the caller's authorization and selection logic::

        caller = {"module": "catalog", "class": "demo.Reader",
                  "name": "load", "descriptor": "()V"}
        result = compare_call_targets_from_indexes(
            old_index, new_index, caller, before_ref=approved_old, after_ref=approved_new)
        common_candidates = result["common"]
    """
    before_ref = _approved_index(before, before_ref, "before")
    after_ref = _approved_index(after, after_ref, "after")
    key = _method(caller, "selected caller")
    before_wala, after_wala = _static_tool(before, "wala"), _static_tool(after, "wala")
    before_policy = _wala_policy(before, before_wala, key[0], "before")
    after_policy = _wala_policy(after, after_wala, key[0], "after")
    # Known rules constrain both graphs. Scope coverage still uses each index's own evidence.
    package_scope = (before_policy["includePackage"] or after_policy["includePackage"],
                     before_policy["excludedPackages"] | after_policy["excludedPackages"])
    config_sha = _comparison_config_sha(before, after, before_policy, after_policy, package_scope)

    snapshots, reasons = [], {}
    for side, index, tool, policy in (("before", before, before_wala, before_policy),
                                      ("after", after, after_wala, after_policy)):
        coverage, calls, reasons[side] = _wala_candidates(index, tool, key, policy, package_scope)
        snapshots.append({"buildIdentity": index["buildIdentity"], "caller": caller, "analyzer": "wala",
                          "configSha256": config_sha, "coverage": coverage, "calls": calls})
    return dict(_compare_call_targets(*snapshots, allow_unknown_config=True), beforeRef=before_ref, afterRef=after_ref,
                indexConfigSha256={"before": before["configSha256"], "after": after["configSha256"]},
                coverageReasons=reasons)
