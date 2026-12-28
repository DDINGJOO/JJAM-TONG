"""Display real CLI responses from disposable synthetic applications only."""
import json
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from tests.test_path_call_sites_java import OfflineJava, dependencies, java_home, publish


def main():
    home, runtime = java_home(), dependencies()
    if home is None or runtime is None:
        raise SystemExit("JDK 21 and the pinned analyzer dependencies are required")
    jars, versions = runtime
    with TemporaryDirectory() as directory:
        root = Path(directory)
        java = OfflineJava(home, root, jars)
        for layout, source, package, split in (("root", ".", "lab.billing", False),
                                                ("nested", "modules/warehouse/src", "app.inventory", True)):
            published = publish(java, root / layout, source, package, split, versions)
            for case, tool in (("integer", "javaparser"), ("dispatch", "wala")):
                print(layout, case, flush=True)
                subprocess.run([sys.executable, "-B", "-m", "jjamtong.tools.analysis_reuse", "call-sites",
                                "--analysis", published.path, "--approval", json.dumps(published.allowed),
                                "--report", published.reports[case], "--analyzer", tool,
                                "--path-index", "0", "--edge-index", "1" if case == "integer" else "0"], check=True, timeout=10)


if __name__ == "__main__":
    main()
