import argparse
import json
from pathlib import Path
import sys


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["call-sites"]:
        from .call_sites import main as call_sites_main

        return call_sites_main(argv[1:])

    if argv[:1] == ["call-paths"]:
        from .call_paths import main as call_paths_main

        return call_paths_main(argv[1:])

    from .reuse import AnalysisRequest, execute

    parser = argparse.ArgumentParser(description="Reuse exact complete local Java analyses", allow_abbrev=False,
                                     epilog="For read-only static evidence use python3 -B -m "
                                            "jjamtong.tools.analysis_reuse call-paths --help.")
    for name in ("tenant", "cache", "source-root", "artifact", "metadata", "module", "java-home", "output"):
        parser.add_argument("--" + name, required=True)
    parser.add_argument("--include-package", default="fixture.board")
    parser.add_argument("--entrypoint", default="fixture.board.Main")
    parser.add_argument("--artifact-format", choices=("plain", "spring-boot"), default="plain")
    parser.add_argument("--entrypoint-policy", choices=("main", "all-included-methods"), default="main")
    parser.add_argument("--exclude-package", action="append", dest="exclude_packages")
    args = parser.parse_args(argv)
    request = AnalysisRequest(args.tenant, Path(args.source_root), Path(args.artifact), Path(args.metadata), args.module,
                              Path(args.java_home), args.include_package, args.entrypoint, args.artifact_format,
                              args.entrypoint_policy, tuple(args.exclude_packages or ("fixture.board.excluded",)))
    print(json.dumps(execute(request, Path(args.cache), Path(args.output)), sort_keys=True))


if __name__ == "__main__":
    sys.exit(main())
