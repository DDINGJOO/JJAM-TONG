"""Closed-world Java inputs and source-derived call-pair oracles.

This module deliberately does not compile sources or inspect analyzer output.  Its
oracle is fixed from the generated source before a call-graph probe is run.
"""

from pathlib import Path


_SCHEMA = "jjamtong.callgraph-oracle.v1"
_PROJECTION = "application-method-pairs-excluding-initializers"


def write_fixture(directory: Path, variant: str) -> dict:
    """Create one fresh synthetic Java source tree and its independent oracle."""
    root = Path(directory)
    if variant not in ("flat", "split"):
        raise ValueError("variant must be flat or split")
    if root.exists():
        raise ValueError("directory must be a fresh root")

    source_root = root / "sources"
    if variant == "flat":
        _write_flat(source_root)
        entrypoint = "synthetic.flat.Fixture"
        module = "flat-nested-single-source"
    else:
        _write_split(source_root)
        entrypoint = "synthetic.split.app.Main"
        module = "split-top-level-subpackages"

    return {
        "source_root": str(source_root.absolute()),
        "include_package": "synthetic.%s" % variant,
        "entrypoint": entrypoint,
        "module": module,
        "oracle": _oracle(variant),
    }


def _write_source(source_root, relative_name, contents):
    destination = source_root / relative_name
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(contents, encoding="utf-8")


def _write_flat(source_root):
    _write_source(
        source_root,
        "synthetic/flat/Fixture.java",
        """package synthetic.flat;

public final class Fixture {
    public static void main(String[] args) {
        Scenario.run(args.length > 0);
    }

    static final class Scenario {
        static int run(boolean flag) {
            Holder left = new Holder(new AddPort());
            Holder right = new Holder(new MultiplyPort());
            return assignedFields() + choose(flag, leftPath(left), rightPath(right));
        }

        static int assignedFields() {
            AssignedHolder left = new AssignedHolder();
            left.port = new AddPort();
            AssignedHolder right = new AssignedHolder();
            right.port = new MultiplyPort();
            return assignedLeftPath(left) + assignedRightPath(right);
        }

        static int leftPath(Holder holder) {
            return holder.port.apply(3);
        }

        static int rightPath(Holder holder) {
            return holder.port.apply(4);
        }

        static int assignedLeftPath(AssignedHolder holder) {
            return holder.port.apply(5);
        }

        static int assignedRightPath(AssignedHolder holder) {
            return holder.port.apply(6);
        }

        static int choose(boolean useSingleArgument, int left, int right) {
            if (useSingleArgument) {
                return privateDirect(left);
            }
            return privateDirect(left, right);
        }

        private static int privateDirect(int value) {
            return value + 1;
        }

        private static int privateDirect(int left, int right) {
            return left + right;
        }
    }

    interface Port {
        int apply(int value);
    }

    static final class Holder {
        final Port port;

        Holder(Port port) {
            this.port = port;
        }
    }

    static final class AssignedHolder {
        Port port;
    }

    static final class AddPort implements Port {
        public int apply(int value) {
            return value + 10;
        }
    }

    static final class MultiplyPort implements Port {
        public int apply(int value) {
            return value * 2;
        }
    }

    static final class GhostPort implements Port {
        public int apply(int value) {
            return value - 10;
        }
    }

    static final class DeadCode {
        static int unreachableHelper(Port port) {
            return port.apply(7);
        }
    }
}
""",
    )


def _write_split(source_root):
    _write_source(
        source_root,
        "synthetic/split/app/Main.java",
        """package synthetic.split.app;

public final class Main {
    public static void main(String[] args) {
        Scenario.run(args.length > 0);
    }
}
""",
    )
    _write_source(
        source_root,
        "synthetic/split/app/Scenario.java",
        """package synthetic.split.app;

import synthetic.split.model.Holder;
import synthetic.split.model.AssignedHolder;
import synthetic.split.ports.AddPort;
import synthetic.split.ports.MultiplyPort;

public final class Scenario {
    private Scenario() { }

    public static int run(boolean flag) {
        Holder left = new Holder(new AddPort());
        Holder right = new Holder(new MultiplyPort());
        return assignedFields() + choose(flag, leftPath(left), rightPath(right));
    }

    public static int assignedFields() {
        AssignedHolder left = new AssignedHolder();
        left.port = new AddPort();
        AssignedHolder right = new AssignedHolder();
        right.port = new MultiplyPort();
        return assignedLeftPath(left) + assignedRightPath(right);
    }

    public static int leftPath(Holder holder) {
        return holder.port.apply(3);
    }

    public static int rightPath(Holder holder) {
        return holder.port.apply(4);
    }

    public static int assignedLeftPath(AssignedHolder holder) {
        return holder.port.apply(5);
    }

    public static int assignedRightPath(AssignedHolder holder) {
        return holder.port.apply(6);
    }

    public static int choose(boolean useSingleArgument, int left, int right) {
        if (useSingleArgument) {
            return privateDirect(left);
        }
        return privateDirect(left, right);
    }

    private static int privateDirect(int value) {
        return value + 1;
    }

    private static int privateDirect(int left, int right) {
        return left + right;
    }
}
""",
    )
    _write_source(
        source_root,
        "synthetic/split/model/Holder.java",
        """package synthetic.split.model;

import synthetic.split.ports.Port;

public final class Holder {
    public final Port port;

    public Holder(Port port) {
        this.port = port;
    }
}
""",
    )
    _write_source(
        source_root,
        "synthetic/split/model/AssignedHolder.java",
        """package synthetic.split.model;

import synthetic.split.ports.Port;

public final class AssignedHolder {
    public Port port;
}
""",
    )
    _write_source(
        source_root,
        "synthetic/split/ports/Port.java",
        """package synthetic.split.ports;

public interface Port {
    int apply(int value);
}
""",
    )
    for name, expression in (("AddPort", "value + 10"), ("MultiplyPort", "value * 2"), ("GhostPort", "value - 10")):
        _write_source(
            source_root,
            "synthetic/split/ports/%s.java" % name,
            """package synthetic.split.ports;

public final class %s implements Port {
    public int apply(int value) {
        return %s;
    }
}
""" % (name, expression),
        )
    _write_source(
        source_root,
        "synthetic/split/dead/DeadCode.java",
        """package synthetic.split.dead;

import synthetic.split.ports.Port;

public final class DeadCode {
    private DeadCode() { }

    public static int unreachableHelper(Port port) {
        return port.apply(7);
    }
}
""",
    )


def _method(class_name, name, descriptor):
    return {"class": class_name, "name": name, "descriptor": descriptor}


def _pair(caller, target):
    return {"caller": caller, "target": target}


def _oracle(variant):
    if variant == "flat":
        names = {
            "main": "synthetic.flat.Fixture",
            "scenario": "synthetic.flat.Fixture$Scenario",
            "holder": "synthetic.flat.Fixture$Holder",
            "port": "synthetic.flat.Fixture$Port",
            "assigned_holder": "synthetic.flat.Fixture$AssignedHolder",
            "add": "synthetic.flat.Fixture$AddPort",
            "multiply": "synthetic.flat.Fixture$MultiplyPort",
            "ghost": "synthetic.flat.Fixture$GhostPort",
            "dead": "synthetic.flat.Fixture$DeadCode",
        }
    else:
        names = {
            "main": "synthetic.split.app.Main",
            "scenario": "synthetic.split.app.Scenario",
            "holder": "synthetic.split.model.Holder",
            "port": "synthetic.split.ports.Port",
            "assigned_holder": "synthetic.split.model.AssignedHolder",
            "add": "synthetic.split.ports.AddPort",
            "multiply": "synthetic.split.ports.MultiplyPort",
            "ghost": "synthetic.split.ports.GhostPort",
            "dead": "synthetic.split.dead.DeadCode",
        }

    main = _method(names["main"], "main", "([Ljava/lang/String;)V")
    run = _method(names["scenario"], "run", "(Z)I")
    left_path = _method(names["scenario"], "leftPath", "(L%s;)I" % names["holder"].replace(".", "/"))
    right_path = _method(names["scenario"], "rightPath", "(L%s;)I" % names["holder"].replace(".", "/"))
    assigned_fields = _method(names["scenario"], "assignedFields", "()I")
    assigned_left_path = _method(names["scenario"], "assignedLeftPath", "(L%s;)I" % names["assigned_holder"].replace(".", "/"))
    assigned_right_path = _method(names["scenario"], "assignedRightPath", "(L%s;)I" % names["assigned_holder"].replace(".", "/"))
    choose = _method(names["scenario"], "choose", "(ZII)I")
    direct_one = _method(names["scenario"], "privateDirect", "(I)I")
    direct_two = _method(names["scenario"], "privateDirect", "(II)I")
    add_apply = _method(names["add"], "apply", "(I)I")
    multiply_apply = _method(names["multiply"], "apply", "(I)I")
    ghost_apply = _method(names["ghost"], "apply", "(I)I")
    dead_helper = _method(names["dead"], "unreachableHelper", "(L%s;)I" % names["port"].replace(".", "/"))

    required = [
        _pair(main, run),
        _pair(run, left_path),
        _pair(run, right_path),
        _pair(run, assigned_fields),
        _pair(run, choose),
        _pair(left_path, add_apply),
        _pair(right_path, multiply_apply),
        _pair(assigned_fields, assigned_left_path),
        _pair(assigned_fields, assigned_right_path),
        _pair(assigned_left_path, add_apply),
        _pair(assigned_right_path, multiply_apply),
        _pair(choose, direct_one),
        _pair(choose, direct_two),
    ]
    forbidden = [
        _pair(left_path, multiply_apply),
        _pair(right_path, add_apply),
        _pair(left_path, ghost_apply),
        _pair(right_path, ghost_apply),
        _pair(assigned_left_path, multiply_apply),
        _pair(assigned_right_path, add_apply),
        _pair(assigned_left_path, ghost_apply),
        _pair(assigned_right_path, ghost_apply),
        _pair(choose, ghost_apply),
    ]
    scored_callers = [main, run, left_path, right_path, assigned_fields, assigned_left_path, assigned_right_path, choose]
    return {
        "schema": _SCHEMA,
        "projection": _PROJECTION,
        "scoredCallers": scored_callers,
        "requiredPairs": required,
        "forbiddenPairs": forbidden,
        "explanations": [
            "Only AddPort enters the left Holder field and only MultiplyPort enters the right Holder field through constructor parameters.",
            "assignedFields writes AddPort directly to its left AssignedHolder allocation and MultiplyPort directly to its right allocation.",
            "GhostPort has no allocation site, so it cannot be a runtime target of a scored caller.",
            "choose has no Port receiver or GhostPort allocation.",
            "main derives run's flag from args.length > 0, so both choose branches are feasible across normal non-null Java main argument arrays.",
        ],
        "deadCodeInventory": {
            "unreachableMethods": [dead_helper],
            "expectedReachability": "unreachable from the configured main entrypoint",
            "explanation": "The inventory is intentionally outside scoredCallers and requiredPairs.",
        },
        "sourceAssumptions": [
            "The configured main entrypoint is the only root in this closed synthetic world.",
            "No reflection, native methods, framework callbacks, or external application classes participate.",
            "Interface declarations describe a type contract; they are not runtime implementation edges.",
            "Constructors and class initializers are excluded from this projection.",
            "The configured main entrypoint may receive any normal non-null String[]; args.length > 0 makes both choose branches feasible.",
        ],
        "scenarios": [
            {"name": "private-overload-direct-call", "explanation": "choose directly reaches each private overload on distinct feasible branches."},
            {"name": "field-carried-dispatch", "explanation": "Two Holder allocations preserve distinct Port values for leftPath and rightPath."},
            {"name": "direct-field-allocation-sensitive-dispatch", "explanation": "assignedFields writes distinct Port implementations directly into two AssignedHolder allocations before their distinct read paths."},
            {"name": "never-allocated-implementation", "explanation": "GhostPort cannot be a target of scored callers because it has no allocation site."},
            {"name": "unreachable-declaration", "explanation": "DeadCode.unreachableHelper is declared but excluded from the reachable scored projection."},
        ],
    }
