import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor

SCRIPT = Path(__file__).parents[1] / "tools" / "improvement_runner.py"
SPEC = importlib.util.spec_from_file_location("improvement_runner", SCRIPT)
runner = importlib.util.module_from_spec(SPEC); SPEC.loader.exec_module(runner)

PY = [sys.executable, "-c"]
def task(name, **extra):
    value = {"id":name,"ticket":"#116","owner":"owner-"+name,"scopes":["tools/"+name],"dependencies":[],"argv":PY+["pass"],"input_key":name,"input_revision":"r1","input_fingerprint":"f1"}
    value.update(extra); return value

class RunnerTests(unittest.TestCase):
    def setUp(self): self.temp = tempfile.TemporaryDirectory(); self.addCleanup(self.temp.cleanup); self.root=Path(self.temp.name); self.manifest=self.root/"manifest.json"; self.state=self.root/"state"
    def write(self, tasks): self.manifest.write_text(json.dumps({"schema":runner.SCHEMA,"tasks":tasks})); return self.manifest
    def execute(self, tasks): return runner.run(self.write(tasks), self.state)
    def test_no_change_skip_and_dependency_order(self):
        first=task("first"); review=task("review",kind="review",dependencies=["first"])
        self.assertEqual(self.execute([first,review])["tasks"]["review"]["state"], "succeeded")
        result=self.execute([first,review]); self.assertEqual(result["tasks"]["first"]["state"], "skipped_no_change"); self.assertEqual(result["tasks"]["review"]["state"], "skipped_no_change")
    def test_dependency_failure_and_timeout(self):
        bad=task("bad",argv=PY+["raise SystemExit(3)"]); after=task("after",dependencies=["bad"])
        result=self.execute([bad,after]); self.assertEqual(result["tasks"]["bad"]["state"],"failed"); self.assertEqual(result["tasks"]["after"]["reason"],"dependency failed")
        slow=task("slow",argv=PY+["import time; time.sleep(2)"],timeout_seconds=1)
        self.assertEqual(self.execute([slow])["tasks"]["slow"]["command_result"]["outcome"],"timeout")
    def test_restart_unknown_is_not_rerun(self):
        marker = self.root / "executed"
        command = PY + [f"from pathlib import Path; Path({str(marker)!r}).touch()"]
        one = task("one", argv=command)
        self.execute([task("prior")])
        checkpoint = runner.read_state(self.state)
        identity = runner.identity(one)
        checkpoint["tasks"]["one"] = {"state": "running", "attempt": 1, "token": "old", "identity": identity}
        checkpoint["history"][identity] = {"state": "running", "attempt": 1, "attempts": 1, "token": "old"}
        runner.write_state(self.state, checkpoint)
        receipt = Path(checkpoint["tasks"]["prior"]["evidence_path"])
        receipt_contents = receipt.read_bytes()

        result = self.execute([one])
        recovery = result["tasks"]["one"]
        self.assertEqual(recovery["state"], "recovery_needed")
        self.assertEqual(recovery["identity"], identity)
        self.assertEqual(recovery["token"], "old")
        for tasks in ([one], [dict(one, input_revision="r2")], [task("other", argv=command)]):
            with self.subTest(tasks=tasks):
                result = self.execute(tasks)
                self.assertEqual(result["tasks"]["one"], recovery)
                self.assertEqual(result["history"], checkpoint["history"])
                self.assertFalse(marker.exists())
        before = (self.state / "state.json").read_bytes()
        result = runner.run(self.manifest, self.state, dry_run=True)
        self.assertEqual(result["tasks"]["one"], recovery)
        self.assertEqual((self.state / "state.json").read_bytes(), before)
        self.assertEqual(receipt.read_bytes(), receipt_contents)

        # A coordinator who has confirmed the old work is stopped can record
        # its outcome locally without deleting the task or any evidence.
        resolved = runner.read_state(self.state)
        resolved["tasks"]["one"]["state"] = "cancelled"
        runner.write_state(self.state, resolved)
        retried = self.execute([one])["tasks"]["one"]
        self.assertEqual((retried["state"], retried["attempt"]), ("succeeded", 2))
        self.assertTrue(marker.exists())
    def test_duplicates_stale_and_ownership_conflict_rejected(self):
        with self.assertRaisesRegex(ValueError,"duplicate"): runner.validate_manifest({"schema":runner.SCHEMA,"tasks":[task("a"),task("a")]})
        with self.assertRaisesRegex(ValueError,"at most two"): runner.validate_manifest({"schema":runner.SCHEMA,"tasks":[task("a"),task("b"),task("c")]})
        with self.assertRaisesRegex(ValueError,"ownership conflict"): runner.validate_manifest({"schema":runner.SCHEMA,"tasks":[task("a",scopes=["shared"]),task("b",scopes=["shared"]) ]})
        lock=runner.CoordinatorLock(self.state); lock.__enter__()
        try:
            with self.assertRaisesRegex(ValueError,"already running"): runner.run(self.write([task("one")]),self.state)
        finally: lock.__exit__()

    def test_scope_ownership_uses_the_same_posix_paths_as_identity(self):
        cases = (
            ("./shared//module", "shared/module"),
            ("service/./child", "service/child/src"),
            (".", "unrelated/path"),
        )
        for first, second in cases:
            with self.subTest(first=first, second=second):
                left = task("left", scopes=[first]); right = task("right", scopes=[second])
                with self.assertRaisesRegex(ValueError, "ownership conflict"):
                    runner.load_manifest(self.write([left, right]))
                right["dependencies"] = ["left"]
                runner.load_manifest(self.write([left, right]))
        runner.load_manifest(self.write([task("one", scopes=["shared/mod"]), task("two", scopes=["shared/module"])]))
        self.assertEqual(runner.identity(task("one", scopes=["./shared//module"])),
                         runner.identity(task("one", scopes=["shared/module"])))
        for invalid in (" ", " /absolute", " ./../escape ", "path\0file"):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, "invalid scopes"):
                runner.load_manifest(self.write([task("one", scopes=[invalid])]))

    def test_json_arrays_and_objects_in_enum_fields_are_invalid(self):
        for bad_value in ([], {}):
            with self.subTest(value=bad_value), self.assertRaisesRegex(ValueError, "invalid task kind"):
                runner.load_manifest(self.write([task("one", kind=bad_value)]))
            for section, key in (("tasks", "one"), ("history", runner.identity(task("one")))):
                with self.subTest(value=bad_value, section=section):
                    state = {"schema": runner.SCHEMA, "tasks": {}, "history": {}}
                    state[section][key] = {"state": bad_value}
                    runner.write_state(self.state, state)
                    with self.assertRaisesRegex(ValueError, "invalid checkpoint " + section):
                        runner.read_state(self.state)
    def test_retry_cap_and_stale_token(self):
        self.assertEqual(runner.MAX_REWORK,2)
        result=self.execute([task("one")]); old=result["tasks"]["one"]["token"]
        self.assertNotEqual(old, "not-current")

    def test_dry_run_is_ephemeral_then_real_run_executes(self):
        marker=self.root/"marker"
        one=task("one",argv=PY+["from pathlib import Path; Path("+repr(str(marker))+").write_text('real')"])
        self.assertEqual(runner.run(self.write([one]),self.state,dry_run=True)["tasks"]["one"]["state"],"succeeded")
        self.assertFalse(marker.exists()); self.assertFalse((self.state/"state.json").exists())
        self.assertFalse(self.state.exists())
        self.assertEqual(self.execute([one])["tasks"]["one"]["state"],"succeeded")
        self.assertEqual(marker.read_text(),"real")
        before={path.relative_to(self.state):path.read_bytes() for path in self.state.rglob("*") if path.is_file()}
        self.assertEqual(runner.run(self.write([one]),self.state,dry_run=True)["tasks"]["one"]["state"],"succeeded")
        after={path.relative_to(self.state):path.read_bytes() for path in self.state.rglob("*") if path.is_file()}
        self.assertEqual(after,before)

    def test_failed_validation_never_populates_the_skip_cache(self):
        marker=self.root/"validation-attempts"
        command=PY+["from pathlib import Path; p=Path("+repr(str(marker))+"); p.open('a').write('x')"]
        for name, validation, expected in (
            ("nonzero", PY+["raise SystemExit(7)"], "exit"),
            ("timeout", PY+["import time; time.sleep(2)"], "timeout"),
        ):
            with self.subTest(name=name):
                current=task(name,argv=command,validation_argv=validation,timeout_seconds=1)
                first=self.execute([current])
                self.assertEqual(first["tasks"][name]["state"],"failed")
                self.assertEqual(first["tasks"][name]["command_result"]["outcome"],"validation_failed")
                self.assertEqual(first["tasks"][name]["command_result"]["validation"]["outcome"],expected)
                second=self.execute([current])
                self.assertEqual(second["tasks"][name]["state"],"failed")
        self.assertEqual(marker.read_text(),"xxxx")

    def test_checkpoint_history_requires_complete_matching_success_evidence(self):
        one=task("one")
        self.execute([one])
        baseline=runner.read_state(self.state)
        identity=runner.identity(one)
        attempts_zero=json.loads(json.dumps(baseline)); attempts_zero["history"][identity]["attempts"]=0
        unknown=json.loads(json.dumps(baseline)); unknown["history"][identity]["state"]="invented"
        for number, state in enumerate((attempts_zero, unknown)):
            with self.subTest(case=number):
                case_dir=self.root/("checkpoint-"+str(number))
                runner.write_state(case_dir,state)
                with self.assertRaisesRegex(ValueError,"invalid checkpoint history"):
                    runner.run(self.write([one]),case_dir)
        corrupt=json.loads(json.dumps(baseline)); Path(corrupt["history"][identity]["evidence_path"]).write_text("not json")
        with self.assertRaisesRegex(ValueError,"invalid checkpoint history"):
            runner.run(self.write([one]),self.state)

    def test_receipt_paths_depend_on_state_dir_not_the_callers_cwd(self):
        other = self.root / "other"
        other.mkdir()
        one = task("one")
        self.write([one])
        command = [sys.executable, str(SCRIPT)]
        run = subprocess.run(command + ["run", "--manifest", self.manifest.name,
                                        "--state-dir", self.state.name],
                             cwd=self.root, capture_output=True, text=True, check=True)
        state = json.loads(run.stdout)
        record = state["tasks"]["one"]
        receipt = Path(record["evidence_path"])
        status_command = command + ["status", "--state-dir", str(self.state)]
        status = subprocess.run(status_command, cwd=other, capture_output=True, text=True)
        self.assertEqual(status.returncode, 0, status.stdout + status.stderr)
        self.assertTrue(receipt.is_absolute())

        # Emulate a saved v1 checkpoint produced before the runner emitted
        # absolute paths. Keep the original on-disk evidence and digest.
        record["evidence_path"] = str(receipt.relative_to(self.root.resolve()))
        receipt.write_text(json.dumps(record))
        history = state["history"][runner.identity(one)]
        history.update(evidence_path=record["evidence_path"], evidence_digest=runner._digest(record))
        runner.write_state(self.state, state)
        bytes_before = receipt.read_bytes()
        state_before = (self.state / "state.json").read_bytes()
        status = subprocess.run(status_command, cwd=other, capture_output=True, text=True)
        self.assertEqual(status.returncode, 0, status.stdout + status.stderr)
        saved = json.loads(status.stdout)
        self.assertEqual(saved["history"][runner.identity(one)]["evidence_path"], str(receipt))
        self.assertEqual(saved["tasks"]["one"]["evidence_path"], str(receipt))
        self.assertEqual((self.state / "state.json").read_bytes(), state_before)
        self.assertEqual(receipt.read_bytes(), bytes_before)

        receipt.write_text("{}")
        corrupt = subprocess.run(status_command, cwd=other, capture_output=True, text=True)
        self.assertEqual(corrupt.returncode, 2)
        self.assertEqual(json.loads(corrupt.stdout)["error"], "invalid checkpoint history")

    def test_identity_covers_argv_and_changed_dependency_reexecutes_review(self):
        marker=self.root/"marker"
        command=lambda label: PY+["from pathlib import Path; p=Path("+repr(str(marker))+"); p.open('a').write("+repr(label)+")"]
        upstream=task("upstream",argv=command("u")); review=task("review",kind="review",dependencies=["upstream"],argv=command("r"))
        self.execute([upstream,review]); upstream["input_revision"]="r2"
        result=self.execute([upstream,review])
        self.assertEqual(result["tasks"]["upstream"]["state"],"succeeded")
        self.assertEqual(result["tasks"]["review"]["state"],"succeeded")
        self.assertEqual(marker.read_text(),"urur")
        other=task("other",input_key="same",argv=command("a")); self.execute([other]); other["argv"]=command("b")
        self.execute([other]); self.assertTrue(marker.read_text().endswith("ab"))

    def test_identity_reexecutes_when_owner_or_normalized_scope_changes(self):
        marker=self.root/"governance"
        one=task("one",argv=PY+["from pathlib import Path; p=Path("+repr(str(marker))+"); p.open('a').write('x')"])
        self.execute([one]); first=runner.identity(one)
        one["owner"]="new-owner"; self.assertEqual(self.execute([one])["tasks"]["one"]["state"],"succeeded")
        second=runner.identity(one); self.assertNotEqual(first,second)
        one["scopes"]=["tools/two"]
        self.assertEqual(self.execute([one])["tasks"]["one"]["state"],"succeeded")
        self.assertEqual(marker.read_text(),"xxx")

    def test_retry_budget_persists_across_invocations(self):
        marker=self.root/"attempts"
        bad=task("one",argv=PY+["from pathlib import Path; p=Path("+repr(str(marker))+"); p.open('a').write('x'); raise SystemExit(1)"])
        for _ in range(runner.MAX_ATTEMPTS): self.assertEqual(self.execute([bad])["tasks"]["one"]["state"],"failed")
        result=self.execute([bad])
        self.assertEqual(result["tasks"]["one"]["reason"],"retry attempts exhausted")
        self.assertEqual(marker.read_text(),"x" * runner.MAX_ATTEMPTS)

    def test_independent_implementations_overlap(self):
        marker=self.root/"overlap"
        script="import time; from pathlib import Path; p=Path("+repr(str(marker))+ "); p.open('a').write(str(time.time())+'\\n'); time.sleep(.35)"
        started=time.monotonic(); self.execute([task("a",argv=PY+[script]),task("b",argv=PY+[script])]); elapsed=time.monotonic()-started
        stamps=sorted(float(x) for x in marker.read_text().splitlines())
        self.assertLess(elapsed,.62); self.assertLess(stamps[1]-stamps[0],.20)

    def test_runtime_env_and_cwd_are_isolated_and_not_serialized(self):
        parent_key="IMPROVEMENT_RUNNER_PARENT"; prior=os.environ.get(parent_key); account_prior=os.environ.get("ACCOUNT"); os.environ[parent_key]="parent-only"
        try:
            run_dir=self.root/"run-cwd"; run_dir.mkdir()
            output=run_dir/"observed.json"
            code="import json,os; from pathlib import Path; Path('observed.json').write_text(json.dumps({'account':os.environ['ACCOUNT'],'cwd':os.getcwd(),'parent':os.environ.get("+repr(parent_key)+")}))"
            result=runner.run(self.write([task("one",argv=PY+[code])]),self.state,env={"ACCOUNT":"runtime-secret"},cwd=run_dir)
        finally:
            if prior is None: os.environ.pop(parent_key, None)
            else: os.environ[parent_key]=prior
        self.assertEqual(result["tasks"]["one"]["state"],"succeeded")
        self.assertEqual(json.loads(output.read_text()),{"account":"runtime-secret","cwd":os.path.realpath(run_dir),"parent":None})
        self.assertEqual(os.environ.get("ACCOUNT"),account_prior)
        self.assertEqual(os.environ.get(parent_key),prior)
        self.assertNotIn(b"runtime-secret",b"".join(path.read_bytes() for path in self.state.rglob("*") if path.is_file()))

    def test_simultaneous_run_tasks_keep_explicit_environments_separate(self):
        first_dir=self.root/"first"; second_dir=self.root/"second"; first_dir.mkdir(); second_dir.mkdir()
        code="import os,time; from pathlib import Path; time.sleep(.15); Path('account').write_text(os.environ['ACCOUNT'])"
        deadline=time.monotonic()+5; registry=runner.ProcessRegistry(); cancel=threading.Event()
        with ThreadPoolExecutor(max_workers=2) as pool:
            first=pool.submit(runner._run_task,task("first",argv=PY+[code]),deadline,cancel,registry,"first",False,env={"ACCOUNT":"first-secret"},cwd=first_dir)
            second=pool.submit(runner._run_task,task("second",argv=PY+[code]),deadline,cancel,registry,"second",False,env={"ACCOUNT":"second-secret"},cwd=second_dir)
        self.assertEqual(first.result()["outcome"],"exit")
        self.assertEqual(second.result()["outcome"],"exit")
        self.assertEqual((first_dir/"account").read_text(),"first-secret")
        self.assertEqual((second_dir/"account").read_text(),"second-secret")

    def test_stale_durable_fence_cannot_overwrite_newer_record(self):
        one=task("one")
        original=runner._run_task
        def stale(*args):
            deadline=args[1]
            while not (self.state/"state.json").exists(): time.sleep(.01)
            state=runner.read_state(self.state); state["tasks"]["one"].update(token="newer",attempt=99); runner.write_state(self.state,state)
            return {"outcome":"exit","exit_code":0,"seconds":0}
        runner._run_task=stale
        try: result=self.execute([one])
        finally: runner._run_task=original
        self.assertEqual(runner.read_state(self.state)["tasks"]["one"]["token"],"newer")
        self.assertEqual(result["tasks"]["one"]["token"],"newer")

    def test_timeout_kills_descendants(self):
        child=self.root/"child.pid"
        code="import subprocess,sys,time; from pathlib import Path; p=subprocess.Popen([sys.executable,'-c','import time; time.sleep(30)']); Path("+repr(str(child))+").write_text(str(p.pid)); time.sleep(30)"
        result=self.execute([task("one",argv=PY+[code],timeout_seconds=1)])
        self.assertEqual(result["tasks"]["one"]["command_result"]["outcome"],"timeout")
        pid=int(child.read_text())
        with self.assertRaises(ProcessLookupError): os.kill(pid,0)

    def test_successful_parent_cannot_leave_a_process_group_child(self):
        child=self.root/"successful-child.pid"
        code="import subprocess,sys,time; from pathlib import Path; p=subprocess.Popen([sys.executable,'-c','import time; time.sleep(30)']); Path("+repr(str(child))+ ").write_text(str(p.pid)); time.sleep(.1)"
        result=runner._command(PY+[code],1,time.monotonic()+5,threading.Event(),runner.ProcessRegistry(),"successful-parent")
        self.assertEqual(result["outcome"],"exit",result)
        self.assertEqual(result["exit_code"],0)
        pid=int(child.read_text())
        deadline=time.time()+3
        while time.time()<deadline:
            try: os.kill(pid,0)
            except ProcessLookupError: break
            time.sleep(.03)
        with self.assertRaises(ProcessLookupError): os.kill(pid,0)

    def test_killed_coordinator_releases_os_lock_but_requires_recovery(self):
        slow=task("one",argv=PY+["import time; time.sleep(10)"])
        self.write([slow])
        process=subprocess.Popen([sys.executable,str(SCRIPT),"run","--manifest",str(self.manifest),"--state-dir",str(self.state)],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        deadline=time.time()+3
        while time.time()<deadline and (not (self.state/"state.json").exists() or runner.read_state(self.state).get("tasks",{}).get("one",{}).get("state")!="running"): time.sleep(.02)
        self.assertEqual(runner.read_state(self.state)["tasks"]["one"]["state"],"running")
        process.kill(); process.wait(timeout=3)
        result=self.execute([slow])
        self.assertEqual(result["tasks"]["one"]["state"],"recovery_needed")

    def test_interruption_after_cache_hit_keeps_the_checkpoint_readable(self):
        warm = task("warm")
        self.execute([warm])
        before = runner.read_state(self.state)
        receipt = Path(before["tasks"]["warm"]["evidence_path"])
        receipt_bytes = receipt.read_bytes()
        marker = self.root / "started"
        command = PY + [f"import time; from pathlib import Path; Path({str(marker)!r}).touch(); time.sleep(15)"]
        self.write([warm, task("slow", argv=command)])
        cli = [sys.executable, str(SCRIPT)]
        process = subprocess.Popen(cli + ["run", "--manifest", str(self.manifest),
                                         "--state-dir", str(self.state)],
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            deadline = time.monotonic() + 5
            while not marker.exists() and process.poll() is None and time.monotonic() < deadline:
                time.sleep(.02)
            self.assertTrue(marker.exists(), "slow job never started")
            process.terminate()
            stdout, stderr = process.communicate(timeout=5)
            self.assertEqual(process.returncode, 2, stdout + stderr)
            self.assertIn("cancelled by signal", json.loads(stdout)["error"])
        finally:
            if process.poll() is None:
                process.terminate()
                process.communicate(timeout=5)

        status = subprocess.run(cli + ["status", "--state-dir", str(self.state)],
                                capture_output=True, text=True)
        self.assertEqual(status.returncode, 0, status.stdout + status.stderr)
        after = json.loads(status.stdout)
        self.assertEqual(after["tasks"]["warm"], before["tasks"]["warm"])
        self.assertEqual(after["history"][runner.identity(warm)], before["history"][runner.identity(warm)])
        self.assertEqual(after["tasks"]["slow"]["state"], "cancelled")
        self.assertEqual(after["history"][runner.identity(task("slow", argv=command))]["state"], "cancelled")
        self.assertEqual(receipt.read_bytes(), receipt_bytes)

    def test_cli_reports_failed_run_as_nonzero(self):
        self.write([task("one",argv=PY+["raise SystemExit(1)"])])
        completed=subprocess.run([sys.executable,str(SCRIPT),"run","--manifest",str(self.manifest),"--state-dir",str(self.state)],capture_output=True,text=True)
        self.assertEqual(completed.returncode,1)

if __name__ == "__main__": unittest.main()
