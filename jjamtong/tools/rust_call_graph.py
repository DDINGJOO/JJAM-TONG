"""Query bounded static call candidates from one approved rustc LLVM IR file."""
from __future__ import annotations

import argparse
from collections import deque
from dataclasses import dataclass, field
import hashlib
import json
import os
from pathlib import Path
import re
import stat


SCHEMA = "jjamtong.rust-call-graph.v1"
PRODUCER = "rustc version 1.85.1 (4eb161250 2025-03-15)"
MAX_IR_BYTES = 16 * 1024 * 1024

# The pinned LLVM printer uses one line for a definition header and for the
# callee and arguments of a call, including when invoke's destinations wrap.
QUOTED = r'"(?:[^"\\]|\\[0-9A-Fa-f]{2})*"'
NAME = rf'(?:[-a-zA-Z$._0-9]+|{QUOTED})'
HEADER = re.compile(rf'^(define|declare) (?:{QUOTED}|[^"@])*@({NAME})\(')
CALL = re.compile(
    rf'^ +(?:%{NAME} = )?(?:(?:tail|musttail|notail) )?(?:call|invoke|callbr) (.+)'
)
OPERAND_TOKEN = re.compile(rf'[@%]{NAME}|{QUOTED}|[()\[\]{{}}<>]')
SAFE_SYMBOL = re.compile(r'[-a-zA-Z$._0-9]{1,512}\Z')
IDENTIFIER = re.compile(r'[A-Za-z_][A-Za-z_0-9]{0,127}\Z')
MODULE = re.compile(r"^; ModuleID = '([A-Za-z_0-9]+)\.([0-9a-f]{1,16})-cgu\.0'$", re.M)
METADATA = re.compile(r'^!(\d+) = (?:distinct )?(.+)$')
BASE62 = "0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ"


class QueryFailure(ValueError):
    def __init__(self, status: str, reason: str, matches: list[dict] | None = None):
        super().__init__(reason)
        self.status = status
        self.matches = matches


@dataclass
class Function:
    symbol: str
    debug: str | None
    exported: bool
    calls: list[tuple[str | None, str | None]] = field(default_factory=list)
    name: str | None = None
    ownership: str = "UNKNOWN"

    def public(self) -> dict:
        row = {"id": hashlib.sha256(self.symbol.encode()).hexdigest()}
        if SAFE_SYMBOL.fullmatch(self.symbol):
            row["symbol"] = self.symbol
        if self.name is not None:
            row["name"] = self.name
        return row


def callee(text: str) -> tuple[str | None, str | None]:
    # Skip balanced return types and explicit prototypes, e.g. i32 (ptr, ...).
    # The actual operand immediately precedes the opening argument parenthesis.
    # Never look inside arguments for a target or resolve through a global alias.
    depth = 0
    previous = None
    for match in OPERAND_TOKEN.finditer(text):
        token = match[0]
        if depth == 0 and token == "(":
            if previous is not None and previous.end() == match.start():
                operand = previous[0]
                if operand.startswith("@"):
                    return operand[1:], None
                if operand.startswith("%"):
                    return None, "INDIRECT_CALL"
                return None, "COMPLEX_CALLEE"
        if token in ("(", "[", "{", "<"):
            depth += 1
        elif token in (")", "]", "}", ">"):
            depth -= 1
        previous = match
    return None, "COMPLEX_CALLEE"


def v0_root(symbol: str) -> tuple[str, int] | None:
    # The first path in these v0 forms leads to the defining crate. In
    # particular, a generic's trailing instantiating crate is not its owner.
    # Stop on path kinds we cannot classify, including backreferences and Y.
    if not symbol.startswith("_R"):
        return None
    offset = 2
    while offset < len(symbol):
        tag = symbol[offset]
        offset += 1
        if tag == "I":
            continue
        if tag == "N" and offset < len(symbol) and symbol[offset].isascii() and symbol[offset].isalpha():
            offset += 1
            continue
        if tag in ("M", "X") and offset < len(symbol):
            if symbol[offset] == "s":
                end = symbol.find("_", offset + 1)
                if end < 0:
                    return None
                offset = end + 1
            continue
        if tag == "C":
            break
        return None
    else:
        return None
    root = re.match(r'(?:s([0-9a-zA-Z]*)_)?([0-9]{1,3})_?', symbol[offset:])
    if root is None or len(root[1] or "") > 11:
        return None
    crate = symbol[offset + root.end():offset + root.end() + int(root[2])]
    if not IDENTIFIER.fullmatch(crate) or len(crate) != int(root[2]):
        return None
    disambiguator = 0
    if root[1] is not None:
        for char in root[1]:
            disambiguator = disambiguator * len(BASE62) + BASE62.index(char)
        disambiguator += 2 if root[1] else 1
    return crate, disambiguator


def identify(function: Function, metadata: dict[str, str], crate: tuple[str, int], cu: str) -> None:
    value = metadata.get(function.debug or "", "")
    subprogram = re.match(
        rf'!DISubprogram\(name: ({QUOTED}), (?:linkageName: ({QUOTED}), )?scope: !(\d+),', value
    )
    if subprogram is None or not re.search(rf', unit: !{cu}(?:,|\))', value):
        return
    linkage = function.symbol if function.symbol.startswith('"') else f'"{function.symbol}"'
    if subprogram[2] is not None and subprogram[2] != linkage:
        return
    names = [subprogram[1][1:-1]]
    scope = subprogram[3]
    for _ in range(64):
        namespace = re.fullmatch(
            rf'!DINamespace\(name: ({QUOTED}), scope: (null|!\d+)\)', metadata.get(scope, "")
        )
        if namespace is None:
            return
        names.append(namespace[1][1:-1])
        if namespace[2] == "null":
            break
        scope = namespace[2][1:]
    else:
        return

    if names[-1] != crate[0]:
        function.ownership = "OUTSIDE"
        return
    if function.symbol.startswith("_R"):
        root = v0_root(function.symbol)
        if root is None:
            return
        if root != crate:
            function.ownership = "OUTSIDE"
            return
    elif (function.symbol.startswith("_ZN") or not function.exported
          or "DISPFlagLocalToUnit" in value):
        return
    # A dependency instantiated here can have the same namespace and a
    # custom export identical to a local v0 symbol. Even the symbol and
    # crate tag together do not prove ownership for generic instances.
    params = re.search(r', templateParams: !(\d+)', value)
    if not params or metadata.get(params[1]) != "!{}" or not IDENTIFIER.fullmatch(names[0]):
        return
    function.ownership = "LOCAL"
    if all(IDENTIFIER.fullmatch(name) for name in names):
        function.name = "::".join(reversed(names))


def parse_ir(ir: str) -> tuple[dict, dict[str, Function], set[str]]:
    module = MODULE.search(ir)
    ident = re.search(r'^!llvm\.ident = !\{!(\d+)\}$', ir, re.M)
    cu = re.search(r'^!llvm\.dbg\.cu = !\{!(\d+)\}$', ir, re.M)
    target = re.search(r'^target triple = "([A-Za-z0-9_.-]{1,128})"$', ir, re.M)
    if module is None or ident is None or cu is None or target is None:
        raise QueryFailure("UNSUPPORTED", "LLVM_IR_FORMAT")

    functions: dict[str, Function] = {}
    declarations: set[str] = set()
    metadata: dict[str, str] = {}
    current = None
    for line in ir.splitlines():
        if line.startswith(("define ", "declare ")):
            header = HEADER.match(line)
            if header is None or current is not None:
                raise QueryFailure("UNSUPPORTED", "LLVM_IR_FORMAT")
            kind, symbol = header.groups()
            if symbol in functions or symbol in declarations:
                raise QueryFailure("UNSUPPORTED", "DUPLICATE_SYMBOL")
            if kind == "declare":
                declarations.add(symbol)
                continue
            if not line.endswith(" {"):
                raise QueryFailure("UNSUPPORTED", "LLVM_IR_FORMAT")
            debug = re.search(r' !dbg !(\d+)\b', line[header.end():])
            exported = not re.match(
                r"define (?:internal|private|linkonce(?:_odr)?|weak(?:_odr)?|available_externally) ", line
            )
            current = Function(symbol, debug[1] if debug else None, exported)
            functions[symbol] = current
        elif line == "}":
            if current is None:
                raise QueryFailure("UNSUPPORTED", "LLVM_IR_FORMAT")
            current = None
        elif current is not None:
            instruction = CALL.match(line)
            if instruction:
                current.calls.append(callee(instruction[1]))
        elif line.startswith("module asm "):
            raise QueryFailure("UNSUPPORTED", "MODULE_ASSEMBLY")
        elif line.startswith("!"):
            node = METADATA.match(line)
            if node:
                metadata[node[1]] = node[2]
    if current is not None:
        raise QueryFailure("UNSUPPORTED", "LLVM_IR_FORMAT")
    if metadata.get(ident[1]) != f'!{{!"{PRODUCER}"}}':
        raise QueryFailure("UNSUPPORTED", "RUSTC_VERSION")
    unit = metadata.get(cu[1], "")
    if (
        not unit.startswith("!DICompileUnit(language: DW_LANG_Rust,")
        or f'producer: "clang LLVM ({PRODUCER})", isOptimized: false,' not in unit
    ):
        raise QueryFailure("UNSUPPORTED", "RUST_DEBUG_UNIT")
    crate = (module[1], int(module[2], 16))
    for function in functions.values():
        identify(function, metadata, crate, cu[1])
    return {"crate": crate[0], "target": target[1], "compiler": PRODUCER}, functions, declarations


def select_entry(args: argparse.Namespace, functions: dict[str, Function]) -> Function:
    if args.entry_symbol is not None:
        entry = functions.get(args.entry_symbol)
        if entry is None:
            raise QueryFailure("UNKNOWN", "ENTRY_NOT_FOUND")
        if entry.ownership != "LOCAL":
            raise QueryFailure("UNSUPPORTED", "ENTRY_OWNERSHIP")
        return entry
    matches = [
        function
        for function in functions.values()
        if function.name is not None
        and args.entry_name in (function.name, function.name.rsplit("::", 1)[-1])
    ]
    if len(matches) > 1:
        raise QueryFailure("AMBIGUOUS", "ENTRY_NAME", [function.public() for function in matches[:20]])
    if not matches:
        raise QueryFailure("UNKNOWN", "ENTRY_NOT_FOUND")
    return matches[0]


def walk(args: argparse.Namespace, entry: Function, functions: dict[str, Function], declarations: set[str]) -> dict:
    nodes = {entry.symbol: dict(entry.public(), depth=0)}
    pending = deque([entry.symbol])
    candidates, unresolved, limits = [], [], set()
    while pending:
        caller = pending.popleft()
        node = nodes[caller]
        for site, (target, reason) in enumerate(functions[caller].calls, 1):
            if target is not None and target in declarations and target.startswith("llvm."):
                continue
            if node["depth"] == args.max_depth:
                limits.add("MAX_DEPTH")
                break
            if len(candidates) + len(unresolved) >= args.max_calls:
                limits.add("MAX_CALLS")
                pending.clear()
                break
            row = {"caller": node["id"], "site": site}
            definition = functions.get(target)
            if definition and definition.ownership == "LOCAL":
                if target not in nodes:
                    if len(nodes) >= args.max_nodes:
                        limits.add("MAX_NODES")
                        continue
                    nodes[target] = dict(definition.public(), depth=node["depth"] + 1)
                    pending.append(target)
                candidates.append(dict(row, callee=nodes[target]["id"]))
                continue
            if definition:
                reason = "OUTSIDE_CRATE" if definition.ownership == "OUTSIDE" else "UNKNOWN_OWNERSHIP"
            elif target in declarations:
                reason = "DECLARATION_ONLY"
            unresolved.append(dict(row, reason=reason or "NO_DEFINITION"))
    return {
        "status": "PARTIAL" if unresolved or limits else "FOUND",
        "entry": nodes[entry.symbol]["id"],
        "nodes": list(nodes.values()),
        "directCandidates": candidates,
        "unresolvedCalls": unresolved,
        "limitsReached": sorted(limits),
    }


def query(args: argparse.Namespace, report: dict) -> None:
    fd = os.open(args.ir, os.O_RDONLY | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise QueryFailure("UNSUPPORTED", "INPUT_NOT_REGULAR")
        data = stream.read(MAX_IR_BYTES + 1)
    if len(data) > MAX_IR_BYTES:
        raise QueryFailure("UNSUPPORTED", "INPUT_TOO_LARGE")
    actual = hashlib.sha256(data).hexdigest()
    if actual != args.sha256:
        raise QueryFailure("MISMATCH", "IR_SHA256")
    compiler, functions, declarations = parse_ir(data.decode("utf-8"))
    report.update(
        provenance=dict(
            compiler, irSha256=actual, build=args.build, revision=args.revision,
            buildRevisionBinding="CALLER_DECLARED",
        ),
        scope=dict(maxDepth=args.max_depth, maxNodes=args.max_nodes, maxCalls=args.max_calls),
    )
    report.update(walk(args, select_entry(args, functions), functions, declarations))


def checked(pattern: str):
    def validate(value: str) -> str:
        if not re.fullmatch(pattern, value):
            raise argparse.ArgumentTypeError("invalid argument format")
        return value
    return validate


def bounded(low: int, high: int):
    def validate(value: str) -> int:
        try:
            number = int(value)
        except ValueError:
            raise argparse.ArgumentTypeError("expected an integer") from None
        if not low <= number <= high:
            raise argparse.ArgumentTypeError(f"expected {low} to {high}")
        return number
    return validate


class Parser(argparse.ArgumentParser):
    def error(self, _message: str) -> None:
        # argparse diagnostics may quote raw paths or function selectors.
        raise QueryFailure("INVALID", "CLI_ARGUMENTS")


def main(argv: list[str] | None = None) -> int:
    parser = Parser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--ir", required=True, type=Path)
    parser.add_argument("--sha256", required=True, type=checked(r"[0-9a-f]{64}"), help="approved LLVM IR SHA-256")
    parser.add_argument("--build", required=True, type=checked(r"[a-zA-Z0-9][-a-zA-Z0-9_.]{0,127}"))
    parser.add_argument("--revision", required=True, type=checked(r"[0-9a-f]{40}(?:[0-9a-f]{24})?"))
    entry = parser.add_mutually_exclusive_group(required=True)
    entry.add_argument("--entry-symbol", help="exact LLVM definition operand without @")
    entry.add_argument("--entry-name", help="exact qualified or unqualified Rust debug name")
    parser.add_argument("--max-depth", type=bounded(0, 32), default=4)
    parser.add_argument("--max-nodes", type=bounded(1, 2048), default=128)
    parser.add_argument("--max-calls", type=bounded(1, 8192), default=512)
    report = {"schema": SCHEMA, "observation": "NOT_COLLECTED"}
    try:
        query(parser.parse_args(argv), report)
    except QueryFailure as exc:
        report.update(status=exc.status, reason=str(exc))
        if exc.matches is not None:
            report["matches"] = exc.matches
    except OSError:
        report.update(status="UNKNOWN", reason="INPUT_UNAVAILABLE")
    except UnicodeError:
        report.update(status="UNSUPPORTED", reason="INPUT_ENCODING")
    print(json.dumps(report, indent=2, ensure_ascii=False))
    return 0 if report["status"] in ("FOUND", "PARTIAL") else 2


if __name__ == "__main__":
    raise SystemExit(main())
