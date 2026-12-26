"""Run the actual #208 exporter offline on isolated, synthetic Gradle projects."""

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory

from jjamtong.tools.build_inventory.evaluated_catalog_review import APPROVAL_SCHEMA


REPO = Path(__file__).resolve().parents[2]
EXPORTER = REPO / "jjamtong/tools/build_inventory/export_gradle_source_evidence.init.gradle"
REVISION = "2" * 40  # A declared fixture revision, shared across the relocated evaluations.
GRADLE_VERSION = "8.7"
NESTED_BUILD_ROOT = "tooling/analytics"


def _write(root, relative, text):
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _root_project(root):
    _write(root, "settings.gradle", "rootProject.name = 'ledger-fixture'\n")
    _write(root, "build.gradle", "plugins { id 'java' }\n")
    _write(root, "src/main/java/Report.java", "class Report {}\n")


def _relocated_project(root):
    _write(root, "settings.gradle", """rootProject.name = 'shipping-fixture'
include 'shipping-query'
project(':shipping-query').projectDir = file('components/warehouse')
project(':shipping-query').buildFileName = 'rules.gradle'
""")
    _write(root, "components/warehouse/rules.gradle", """plugins { id 'java' }
def variant = providers.gradleProperty('reviewVariant').get()
sourceSets.create('reports') {
    java.setSrcDirs([rootProject.file(variant == 'release'
        ? 'components/warehouse/input/release' : 'components/warehouse-other/input/local')])
}
""")
    for path in ("components/warehouse/input/release", "components/warehouse-other/input/local"):
        _write(root, f"{path}/Report.java", "class Report {}\n")


def _prepare_case(command, env, work, project, output, case, *, variant, spec, approval):
    spec_path = work / f"{case}-spec.json"
    spec_path.write_text(json.dumps(spec), encoding="utf-8")
    export = output / f"{case}.json"
    subprocess.run([
        *command, "--no-configuration-cache", "--max-workers=1", "--init-script", str(EXPORTER),
        "-PjjamtongEvidenceSpec=" + str(spec_path), "-PjjamtongEvidenceOutput=" + str(export),
        "-PreviewVariant=" + variant, ":jjamtongExportSourceEvidence",
    ], cwd=project, env=env, check=True, timeout=90)
    declaration = dict(approval, exportSha256=sha256(export.read_bytes()).hexdigest())
    _write(output, f"{case}-approval.json", json.dumps(declaration) + "\n")
    return declaration


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--gradle", type=Path, required=True, help="installed Gradle 8.7 executable")
    parser.add_argument("--java-home", type=Path, required=True, help="installed JDK 21 home")
    parser.add_argument("--output", type=Path, required=True, help="new directory for exports and approvals")
    args = parser.parse_args(argv)
    gradle, java_home, output = (path.resolve() for path in (args.gradle, args.java_home, args.output))
    if not re.search(r'^JAVA_VERSION="21(?:[.+-]|")', (java_home / "release").read_text(encoding="utf-8"), re.M):
        parser.error("JDK 21 is required for this QA preparation")
    env = {**os.environ, "JAVA_HOME": str(java_home)}
    with TemporaryDirectory(prefix="gradle-catalog-qa-") as tmp:
        work = Path(tmp).resolve()
        command = [str(gradle), "--offline", "--no-daemon", "--gradle-user-home", str(work / "gradle-home")]
        version = subprocess.run([*command, "--version"], cwd=work, env=env, check=True,
                                 capture_output=True, text=True, timeout=30).stdout
        if f"Gradle {GRADLE_VERSION}" not in version.splitlines():
            parser.error("Gradle 8.7 is required for this QA preparation")
        if not re.search(r"^JVM:\s+21(?:[.+-]|\s|$)", version, re.M):
            parser.error("Gradle must run on JDK 21 for this QA preparation")
        output.mkdir()
        _root_project(work / "root")
        _relocated_project(work / "relocated")
        _write(work / "nested", "settings.gradle", "rootProject.name = 'outer-fixture'\n")
        _relocated_project(work / "nested" / NESTED_BUILD_ROOT)
        layouts = (
            ("root", ".", ("root",), "ledger", "ledger-core", ":", ".", "main"),
            ("relocated", ".", ("relocated", "outside"), "shipping", "shipment",
             ":shipping-query", "components/warehouse", "reports"),
            ("nested", NESTED_BUILD_ROOT, ("nested",), "shipping", "shipment",
             ":shipping-query", "components/warehouse", "reports"),
        )
        for project, build_root, cases, service, module, project_path, scope, source_set in layouts:
            repository = f"https://example.invalid/gradle-catalog-qa/{service}"
            spec = {
                "repository": repository, "revision": REVISION, "build": f"{service}-qa",
                "wrapperVersion": GRADLE_VERSION,
                "modules": [{"id": module, "projectPath": project_path, "sourceSets": [source_set]}],
            }
            approval = {
                "schema": APPROVAL_SCHEMA, "tenantId": "tenant-gradle-qa", "serviceId": f"svc-{service}",
                "repositoryRef": f"repo-{service}", "repository": repository, "revision": REVISION,
                "moduleId": module, "gradleBuildRoot": build_root,
                "allowedPath": scope if build_root == "." else f"{build_root}/{scope}",
            }
            for case in cases:
                declaration = _prepare_case(command, env, work, work / project / build_root, output, case,
                                            variant="local" if case == "outside" else "release",
                                            spec=spec, approval=approval)
                if case == "nested":
                    outside = dict(declaration, allowedPath=scope)
                    _write(output, "nested-outside-approval.json", json.dumps(outside) + "\n")


if __name__ == "__main__":
    main()
