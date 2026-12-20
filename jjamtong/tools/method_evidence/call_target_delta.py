"""Compare scoped JVM static call candidates in memory."""

import re

from .evidence import HEX64, build_identity, method_key

__all__ = ["compare_call_targets"]

_STATIC_KINDS = ("declared-call", "declared-constructor-call", "possible-call")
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


def _scope(snapshot, side):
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
    if not _text(analyzer) or not isinstance(config, str) or not HEX64.fullmatch(config):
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
    before_build, caller, analyzer, config = _scope(before, "before")
    after_build, after_caller, after_analyzer, after_config = _scope(after, "after")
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
