from __future__ import annotations
from copy import deepcopy
import hashlib, tempfile, unittest
from pathlib import Path
from jjamtong.tools.build_inventory.evaluated_gradle import to_build_manifest
from jjamtong.tools.build_inventory.inventory import capture

def sha(value): return hashlib.sha256(value).hexdigest()
class EvaluatedGradleContractTests(unittest.TestCase):
 def model(self, directory="apps/api", status="evaluated", *, identifier="api", project_path=":services:api", build_file_name="service.gradle.kts"):
  prefix = directory + "/" if directory else ""
  item=lambda path,value:{"state":"present","files":[{"path":path,"sha256":sha(value)}]}; empty={"state":"unavailable","files":[]}
  return {"schema":"jjamtong.gradle-evaluated-model.v1","repository":"example/repo","revision":"r1","build":"ci-1","recordedAt":"2026-11-18T01:02:03.000000Z","producer":{"name":"owner-ci","version":"1"},"gradleVersion":"8.10","wrapperVersion":"8.10","moduleCoverage":"complete","modules":[{"id":identifier,"projectPath":project_path,"projectDir":directory,"buildFileName":build_file_name,"status":status,"sourceSets":[{"name":"main","sources":item(prefix+"src/Main.java",b"class Main {}\n")},{"name":"test","sources":item(prefix+"test/Test.java",b"class Test {}\n")}],"generatedSources":empty,"artifacts":item(prefix+"build/"+identifier+".jar",b"jar"),"classpath":empty,"conditions":empty,"dependencies":{"state":"present","modules":[]}}]}
 def test_preserves_changed_project_dir_build_file_source_sets_and_versions(self):
  converted=to_build_manifest(self.model("nested/custom-api")); module=converted["manifest"]["modules"][0]
  self.assertEqual("nested/custom-api/service.gradle.kts",module["descriptor"]); self.assertEqual(2,len(module["inputs"]["sources"]["files"])); self.assertEqual(":services:api",converted["provenance"]["modules"][0]["projectPath"])
 def test_partial_never_falls_back_and_complete_rejects_unresolved(self):
  document=self.model(status="partial"); document["moduleCoverage"]="partial"; document["modules"][0]["sourceSets"][1]["sources"]={"state":"unavailable","files":[]}
  self.assertEqual("unavailable",to_build_manifest(document)["manifest"]["modules"][0]["inputs"]["sources"]["state"])
  with self.assertRaisesRegex(ValueError,"complete"): to_build_manifest(self.model(status="unresolved"))
 def test_existing_verifier_rechecks_exported_files(self):
  converted=to_build_manifest(self.model())
  with tempfile.TemporaryDirectory() as temp:
   root=Path(temp).resolve()
   for path,value in [("apps/api/src/Main.java",b"class Main {}\n"),("apps/api/test/Test.java",b"class Test {}\n"),("apps/api/build/api.jar",b"jar")]:
    target=root/path; target.parent.mkdir(parents=True,exist_ok=True); target.write_bytes(value)
   capture(converted["manifest"],root,"tenant-a"); (root/"apps/api/build/api.jar").write_bytes(b"changed")
   with self.assertRaises(ValueError): capture(converted["manifest"],root,"tenant-a")
 def test_root_nested_and_relocated_projects_preserve_descriptors_and_verify_files(self):
  document=self.model("", identifier="root", project_path=":", build_file_name="build.gradle")
  document["modules"] += self.model("modules/nested", identifier="nested", project_path=":nested", build_file_name="module.gradle.kts")["modules"]
  document["modules"] += self.model("relocated/elsewhere", identifier="moved", project_path=":unrelated:name", build_file_name="custom.gradle")["modules"]
  converted=to_build_manifest(document)
  self.assertEqual(["build.gradle", "modules/nested/module.gradle.kts", "relocated/elsewhere/custom.gradle"], [item["descriptor"] for item in converted["manifest"]["modules"]])
  with tempfile.TemporaryDirectory() as temp:
   root=Path(temp).resolve()
   for module in converted["manifest"]["modules"]:
    for group in (module["artifacts"], module["inputs"]["sources"]):
     for item in group["files"]:
      target=root/item["path"]; target.parent.mkdir(parents=True,exist_ok=True)
      target.write_bytes(b"jar" if "/build/" in item["path"] or item["path"].startswith("build/") else (b"class Main {}\n" if item["path"].endswith("Main.java") else b"class Test {}\n"))
   capture(converted["manifest"],root,"tenant-a")
  kotlin=to_build_manifest(self.model("", project_path=":", build_file_name="build.gradle.kts"))
  self.assertEqual("build.gradle.kts",kotlin["manifest"]["modules"][0]["descriptor"])
 def test_root_identity_project_path_and_duplicate_project_path_are_checked(self):
  root=self.model("", project_path=":")
  self.assertEqual(":",to_build_manifest(root)["provenance"]["modules"][0]["projectPath"])
  moved_root=self.model("build-root/relocated", identifier="host", project_path=":", build_file_name="host.gradle.kts")
  self.assertEqual("build-root/relocated/host.gradle.kts",to_build_manifest(moved_root)["manifest"]["modules"][0]["descriptor"])
  duplicate=self.model(); duplicate["modules"] += self.model("elsewhere", identifier="api-copy", project_path=":services:api")["modules"]
  with self.assertRaisesRegex(ValueError,"project path"): to_build_manifest(duplicate)
  distinct=self.model(); distinct["modules"] += self.model("elsewhere", identifier="api-copy", project_path=":different:layout")["modules"]
  self.assertEqual(2,len(to_build_manifest(distinct)["manifest"]["modules"]))
 def test_malformed_file_and_dependency_states_raise_value_error(self):
  missing_state=self.model(); del missing_state["modules"][0]["sourceSets"][0]["sources"]["state"]
  with self.assertRaises(ValueError): to_build_manifest(missing_state)
  unavailable_dependencies=self.model(); unavailable_dependencies["modules"][0]["dependencies"]={"state":"unavailable","modules":["api"]}
  with self.assertRaisesRegex(ValueError,"unavailable dependencies"): to_build_manifest(unavailable_dependencies)
  traversal=self.model(); traversal["modules"][0]["sourceSets"][0]["sources"]["files"][0]["path"]="../outside.java"
  with self.assertRaisesRegex(ValueError,"unsafe path"): to_build_manifest(traversal)
 def test_partial_source_claims_remain_in_provenance_without_complete_inputs(self):
  document=self.model(status="partial"); document["moduleCoverage"]="partial"
  document["modules"][0]["sourceSets"][1]["sources"]={"state":"unavailable","files":[]}
  converted=to_build_manifest(document)
  self.assertEqual({"state":"unavailable","files":[]},converted["manifest"]["modules"][0]["inputs"]["sources"])
  self.assertEqual(document["modules"][0]["sourceSets"],converted["provenance"]["modules"][0]["sourceSets"])
 def test_malformed_enum_fields_raise_value_error(self):
  for location in ("moduleCoverage", "moduleStatus", "dependencyState"):
   for value in ([], {}, None, True, 7):
    with self.subTest(location=location, value=value):
     document=self.model()
     if location=="moduleCoverage": document["moduleCoverage"]=value
     elif location=="moduleStatus": document["modules"][0]["status"]=value
     else: document["modules"][0]["dependencies"]["state"]=value
     with self.assertRaises(ValueError): to_build_manifest(document)
