"""Replay #332 from a read-only checkout with Python's standard test runner.

Producer only: JJAMTONG_FIRST_STORE_JAVA=1 python3 -B -m unittest tests.test_first_static_store -v
Set JDK21_HOME and JJAMTONG_ANALYZER_DEPENDENCIES to approved local inputs.
Full replay: JJAMTONG_FIRST_STORE_PG=1 python3 -B -m unittest tests.test_first_static_store.FirstStaticStoreTest -v
Set JJAMTONG_FIRST_STORE_WHEELS to approved Psycopg 3.2.12 wheels for this Python
and JJAMTONG_FIRST_STORE_ADMIN_DSN to the fresh jt_first_store database on a
private PostgreSQL 17.11 Unix socket. The test creates the synthetic roles and
runs the documented install and grant commands, then logs the first real CLI
graph. See jjamtong/platform/evidence/README.md for the cluster setup commands.
"""
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
PRODUCT = "jjamtong.platform.evidence"
SCHEMA = "jjamtong_evidence_v1"
BOOTSTRAP = "jt332_initializer"
PUBLISHER = "jt332_publisher"
READER = "jt332_reader"
RELAY_READER = "jt332_relay_reader"
MISSING = {"status": "UNRESOLVED", "reasons": ["HISTORY_NOT_COLLECTED"], "methods": [], "calls": []}


def run(command, *, cwd=ROOT, env=None, input=None, timeout=25):
    return subprocess.run([str(arg) for arg in command], cwd=cwd, env=env, input=input,
                          capture_output=True, text=True, timeout=timeout)


def prepare_indexes(case, root):
    output = root / "experiments" / "first_static_store"
    result = run([sys.executable, "-B", "-m", "experiments.first_static_store.prepare_indexes",
                  "--output", output], timeout=240)
    case.assertEqual(result.returncode, 0, result.stdout + result.stderr)
    return output / "indexes"


def copy_product(destination):
    modules = {
        "platform/evidence": ("__init__.py", "__main__.py", "contracts.py", "diagnostics.py", "postgres.py",
                              "schema.sql", "tenant_reader.py", "validation.py", "requirements.txt"),
        "tools/method_evidence": ("__init__.py", "evidence.py"),
    }
    for module, files in modules.items():
        relative = Path("jjamtong") / module
        (destination / relative).mkdir(parents=True)
        for name in files:
            shutil.copyfile(ROOT / relative / name, destination / relative / name)


class ProducerTest(unittest.TestCase):
    @unittest.skipUnless(os.environ.get("JJAMTONG_FIRST_STORE_JAVA") == "1", "Offline JVM replay is opt-in")
    def test_two_layouts_produce_store_compatible_byte_verified_indexes(self):
        from jjamtong.platform.evidence.contracts import prepare

        with tempfile.TemporaryDirectory() as path:
            indexes = prepare_indexes(self, Path(path))
            before, after, relay = [json.loads((indexes / f"{run_id}.json").read_bytes())
                                    for run_id in ("counter-before", "counter-after", "private-relay-run")]
            self.assertEqual(before["buildIdentity"]["build"], after["buildIdentity"]["build"])
            self.assertNotEqual(before["buildIdentity"]["artifactSha256"], after["buildIdentity"]["artifactSha256"])
            self.assertNotEqual(before["indexSha256"], after["indexSha256"])
            for index in (before, after, relay):
                projections = prepare(index)
                self.assertTrue(projections["javaparser"]["edges"])
                self.assertTrue(projections["wala"]["edges"])
            self.assertGreater(prepare(relay)["javaparser"]["coverage"]["danglingCalls"], 0)
            calls = before["staticEvidence"]["javaparser"]["calls"]
            direct = {call["target"]["name"] for call in calls if call["caller"]["name"] == "count"}
            self.assertEqual(direct, {"check", "settle"})
            self.assertIn(("check", "settle"), {(call["caller"]["name"], call["target"]["name"]) for call in calls})

            original = indexes.parent / "counter-before"
            other = indexes.parent / "counter-after"
            for run_id, sources, artifact, error in (
                ("crossed-artifact", original, other, "Artifact bytes mismatch"),
                ("crossed-sources", other, original, "Analysis source bytes mismatch"),
            ):
                with self.subTest(input=run_id):
                    rejected = run([sys.executable, "-B", "-m", "jjamtong.tools.method_evidence", "index",
                                    "--analysis", original / "analysis.json", "--manifest", original / "manifest.json",
                                    "--sources", sources / "src/main/java", "--artifact", artifact / "app.jar",
                                    "--store", indexes, "--run-id", run_id])
                    self.assertNotEqual(rejected.returncode, 0)
                    self.assertIn(error, rejected.stderr)
                    self.assertFalse((indexes / f"{run_id}.json").exists())

    def test_graph_help_from_module(self):
        with tempfile.TemporaryDirectory() as path:
            copy_product(Path(path))
            result = run([sys.executable, "-B", "-m", PRODUCT, "graph", "--help"], cwd=path, env={})
        self.assertEqual(result.returncode, 0, result.stderr)
        for option in ("--build-identity", "--run-id", "--index-sha256"):
            self.assertIn(option, result.stdout)

    def test_init_without_dsn_reports_missing_configuration(self):
        result = run([sys.executable, "-B", "-m", PRODUCT, "init"], env={})
        self.assertEqual((result.returncode, result.stdout), (2, ""))
        self.assertIn("JJAMTONG_EVIDENCE_DSN is required", result.stderr)
        self.assertNotIn("Traceback", result.stderr)


# This control connection is opened by the isolated venv interpreter. All statements
# below come from this test and operate only in the freshly initialized replay DB.
_DB = r"""
import json, os, sys
from pathlib import Path
import psycopg
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from jjamtong.platform.evidence.tenant_reader import provision_reader, revoke_reader

settings = conninfo_to_dict(os.environ['JJAMTONG_FIRST_STORE_ADMIN_DSN'])
host = Path(settings.get('host', ''))
port = settings.get('port', '5432')
if (set(settings) - {'host', 'port', 'user', 'dbname'} or settings.get('dbname') != 'jt_first_store'
        or not settings.get('user') or not host.is_absolute() or not port.isdecimal()
        or not (host / ('.s.PGSQL.' + port)).is_socket() or host.stat().st_mode & 0o077):
    sys.exit('Expected an explicit admin DSN for jt_first_store on a private Unix socket')
try:
    cmd, *args = json.load(sys.stdin)
    dsn = make_conninfo(**settings, connect_timeout=3)
    if cmd == 'dsns':
        print(json.dumps({role: make_conninfo(dsn, user=role) for role in args}))
    else:
        with psycopg.connect(dsn, options='-c statement_timeout=5000 -c lock_timeout=3000') as connection:
            if cmd == 'sql':
                statement, = args
                cursor = connection.execute(statement)
                print(json.dumps(cursor.fetchall() if cursor.description else None))
            elif cmd == 'grant':
                provision_reader(connection, *args)
            elif cmd == 'revoke':
                revoke_reader(connection, *args)
except psycopg.Error as exc:
    sys.exit(type(exc).__name__ + ': ' + str(exc.sqlstate))
"""


@unittest.skipUnless(os.environ.get("JJAMTONG_FIRST_STORE_PG") == "1", "Isolated PG 17.11 replay is opt-in")
class FirstStaticStoreTest(unittest.TestCase):
    def setUp(self):
        missing = [name for name in ("JJAMTONG_FIRST_STORE_ADMIN_DSN", "JJAMTONG_FIRST_STORE_WHEELS",
                                     "JDK21_HOME", "JJAMTONG_ANALYZER_DEPENDENCIES") if not os.environ.get(name)]
        self.assertFalse(missing, "Real PostgreSQL replay requires " + ", ".join(missing))
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.product = self.directory / "product"
        copy_product(self.product)
        self.assertEqual({path.name for path in self.product.iterdir()}, {"jjamtong"})
        self.home = self.directory / "home"
        self.home.mkdir()
        self.env = {"PATH": os.defpath, "HOME": str(self.home), "TMPDIR": str(self.directory),
                    "EVIDENCE_VENV": str(self.directory / "venv"), "PYTHON3": sys.executable}
        self.python = Path(self.env["EVIDENCE_VENV"]) / "bin/python"
        wheelhouse = Path(os.environ["JJAMTONG_FIRST_STORE_WHEELS"]).resolve(strict=True)
        empty_wheels = self.directory / "empty-wheels"
        empty_wheels.mkdir()
        rejected = self.readme_command("-m pip", EVIDENCE_VENV=self.directory / "rejected-venv",
                                       APPROVED_WHEELHOUSE=empty_wheels, PIP_FIND_LINKS=wheelhouse)
        self.assertNotEqual(rejected.returncode, 0, rejected.stdout)
        self.assertIn("No matching distribution found for psycopg", rejected.stderr)
        inherited_target = self.directory / "inherited-target"
        self.checked(self.readme_command("-m pip", APPROVED_WHEELHOUSE=wheelhouse, PIP_TARGET=inherited_target))
        self.assertFalse(inherited_target.exists())
        version = run([self.python, "-B", "-c", "import psycopg; print(psycopg.__version__, psycopg.pq.__impl__)"],
                      cwd=self.product, env=self.env)
        self.assertEqual(self.checked(version).strip(), "3.2.12 binary")
        self.admin_dsn = os.environ["JJAMTONG_FIRST_STORE_ADMIN_DSN"]
        self.assertEqual(self.db("sql", "SHOW server_version_num"), [["170011"]])
        self.assertEqual(self.db("sql", f"SELECT to_regnamespace('{SCHEMA}')::text"), [[None]],
                         "Replay requires an unused synthetic database")
        self.indexes = prepare_indexes(self, self.directory)
        self.dsns = self.db("dsns", BOOTSTRAP, PUBLISHER, READER, RELAY_READER)

    def readme_command(self, marker, **env):
        readme = (ROOT / "jjamtong/platform/evidence/README.md").read_text(encoding="utf-8")
        examples = re.findall(r"^```sh\n(.*?)^```$", readme, flags=re.MULTILINE | re.DOTALL)
        script, = [example for example in examples if marker in example]
        environment = self.env | {key: str(value) for key, value in env.items()}
        return run(["/bin/sh"], cwd=self.product, env=environment, input=script, timeout=60)

    def checked(self, result):
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result.stdout

    def db(self, *args, error=None):
        env = dict(self.env, JJAMTONG_FIRST_STORE_ADMIN_DSN=self.admin_dsn)
        result = run([self.python, "-B", "-c", _DB], cwd=self.product, env=env, input=json.dumps(args))
        if error is not None:
            self.assertEqual((result.returncode, result.stderr.strip()), (1, error))
            return None
        output = self.checked(result)
        return json.loads(output) if output else None

    def cli(self, role, *args, error=None):
        env = dict(self.env, JJAMTONG_EVIDENCE_DSN=self.dsns[role])
        result = run([self.python, "-B", "-m", PRODUCT, *args], cwd=self.product, env=env)
        for private in (self.dsns[role], self.admin_dsn, str(self.directory), "Traceback", "return n + 2"):
            self.assertNotIn(private, result.stdout + result.stderr)
        if error is not None:
            self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
            self.assertEqual(result.stdout, "")
            self.assertIn(error, result.stderr)
            return result.stderr
        self.assertEqual(result.stderr, "")
        return json.loads(self.checked(result))

    def graph(self, role, tenant, receipt, root, *options, analyzer="javaparser", **kwargs):
        return self.cli(role, "graph", "--tenant", tenant, "--run-id", receipt["analysisRunId"],
                        "--index-sha256", receipt["indexSha256"], "--analyzer", analyzer,
                        "--root", *root, *options, **kwargs)

    def setup_roles(self):
        self.db("sql", f"""
            CREATE ROLE {BOOTSTRAP} LOGIN;
            CREATE ROLE {PUBLISHER} LOGIN;
            CREATE ROLE {READER} LOGIN;
            CREATE ROLE {RELAY_READER} LOGIN;
            REVOKE ALL ON DATABASE jt_first_store FROM PUBLIC;
            GRANT CONNECT ON DATABASE jt_first_store TO {BOOTSTRAP}, {PUBLISHER}, {READER}, {RELAY_READER};
            ALTER ROLE {RELAY_READER} SET default_transaction_read_only = on;
        """)
        self.cli(BOOTSTRAP, "init", error="InsufficientPrivilege")
        self.db("sql", f"GRANT CREATE ON DATABASE jt_first_store TO {BOOTSTRAP}")
        self.assertEqual(self.cli(BOOTSTRAP, "init"), {"schema": SCHEMA, "initialized": True})
        self.db("sql", f"REVOKE CREATE ON DATABASE jt_first_store FROM {BOOTSTRAP}")
        self.db("grant", "relay-team", "jt332_relay_scope")
        self.db("sql", f"GRANT jt332_relay_scope TO {RELAY_READER}")

    def test_offline_install_publish_reopen_and_schema_repair(self):
        self.setup_roles()
        before, after, relay = (self.indexes / f"{run_id}.json" for run_id in
                                ("counter-before", "counter-after", "private-relay-run"))
        self.cli(PUBLISHER, "init", error="InsufficientPrivilege")
        self.cli(PUBLISHER, "publish", "--tenant", "counting", "--index", before, error="InsufficientPrivilege")
        self.checked(self.readme_command("provision_reader(conn, tenant", ADMIN_DSN=self.admin_dsn, TENANT="counting"))
        self.assertEqual(self.db("sql", f"""
            SELECT has_column_privilege('{PUBLISHER}', '{SCHEMA}.analysis', 'index_sha256', 'SELECT'),
                   has_column_privilege('{PUBLISHER}', '{SCHEMA}.analysis', 'document', 'SELECT'),
                   has_table_privilege('{PUBLISHER}', '{SCHEMA}.analysis', 'INSERT'),
                   has_table_privilege('{READER}', '{SCHEMA}.analysis', 'INSERT')
        """), [[True, False, True, False]])
        self.cli(PUBLISHER, "publish", "--tenant", "relay-team", "--index", relay, error="InsufficientPrivilege")
        self.db("sql", f"CREATE POLICY publisher_read_relay ON {SCHEMA}.analysis FOR SELECT TO {PUBLISHER} "
                       "USING (tenant_id = 'relay-team')")
        for table in ("analysis", "method", "call"):
            self.db("sql", f"CREATE POLICY publisher_insert_relay ON {SCHEMA}.{table} FOR INSERT TO {PUBLISHER} "
                           "WITH CHECK (tenant_id = 'relay-team')")
        self.cli(PUBLISHER, "publish", "--tenant", "unassigned", "--index", before, error="InsufficientPrivilege")
        receipts = []
        for tenant, path in (("counting", before), ("counting", after), ("relay-team", relay)):
            receipt = self.cli(PUBLISHER, "publish", "--tenant", tenant, "--index", path)
            self.assertTrue(receipt["created"])
            index = json.loads(path.read_bytes())
            self.assertEqual(receipt["analysisRunId"], index["analysisRunId"])
            self.assertEqual(receipt["indexSha256"], index["indexSha256"])
            receipts.append(receipt)
        a, b, c = receipts
        self.assertEqual(self.cli(PUBLISHER, "publish", "--tenant", "counting", "--index", before),
                         dict(a, created=False))
        self.cli(READER, "publish", "--tenant", "counting", "--index", before, error="ReadOnlySqlTransaction")
        self.db("sql", f"SET LOCAL ROLE {READER}; DELETE FROM {SCHEMA}.analysis", error="InsufficientPrivilege: 42501")
        self.cli(READER, "publish", "--tenant", "counting", "--index", self.indexes / "missing.json",
                 error="Evidence input could not be read")
        malformed = self.indexes / "too-deep.json"
        malformed.write_text("[" * 2000 + '"synthetic-private-input"' + "]" * 2000, encoding="utf-8")
        rejected = self.cli(PUBLISHER, "publish", "--tenant", "counting", "--index", malformed,
                            error="Invalid evidence input")
        self.assertNotIn("synthetic-private-input", rejected)
        forged_index = json.loads(before.read_bytes())
        forged_index.pop("indexSha256")
        forged_index["analysisRunId"] = "payload-extension"
        forged_index["staticEvidence"]["javaparser"]["calls"][0]["sourceBody"] = "synthetic-private-input"
        content = json.dumps(forged_index, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        forged_index["indexSha256"] = sha256(content.encode()).hexdigest()
        invalid_index = self.indexes / "payload-extension.json"
        invalid_index.write_text(json.dumps(forged_index), encoding="utf-8")
        rejected = self.cli(PUBLISHER, "publish", "--tenant", "counting", "--index", invalid_index,
                            error="Invalid evidence input")
        self.assertNotIn("synthetic-private-input", rejected)

        root = ("counter", "demo.count.Counter", "count", "(I)I")
        alternate_root = ("layers:router", "demo.relay.Launch", "dispatch", "(I)I")
        initial = self.graph(READER, "counting", a, root)
        self.assertEqual(initial["status"], "STATIC_CANDIDATES")
        self.assertEqual({(edge["caller"]["name"], edge["target"]["name"]) for edge in initial["calls"]},
                         {("count", "check"), ("count", "settle"), ("check", "settle")})
        documented_graph = self.readme_command("RECEIPT=$(JJAMTONG_EVIDENCE_DSN", PUBLISH_DSN=self.dsns[PUBLISHER],
                                               READ_DSN=self.dsns[READER], TENANT="counting", INDEX_JSON=before,
                                               **dict(zip(("MODULE", "CLASS", "METHOD", "JVM_DESCRIPTOR"), root)))
        self.assertEqual(json.loads(self.checked(documented_graph)), initial)
        print(json.dumps({"status": initial["status"],
                          "calls": [[edge["caller"]["name"], edge["target"]["name"]]
                                    for edge in initial["calls"]]}), flush=True)
        updated = self.graph(READER, "counting", b, root)
        self.assertEqual({edge["target"]["name"] for edge in updated["calls"]}, {"assess", "settle"})
        before_index, after_index = [json.loads(path.read_bytes()) for path in (before, after)]
        provenance = initial["provenance"]
        self.assertEqual(provenance["tenant"], "counting")
        identity = before_index["buildIdentity"]
        self.assertEqual(provenance["buildIdentity"], dict(identity, repositorySha256=sha256(
            json.dumps(identity["repository"]).encode()).hexdigest()))
        self.assertEqual(provenance["analyzer"], {"name": "javaparser", "version": "3.28.2"})
        self.assertEqual(provenance["configSha256"], before_index["configSha256"])
        self.assertEqual(provenance["index"], {"schema": before_index["schema"],
                         **{key: a[key] for key in ("analysisRunId", "indexSha256")}})
        self.assertEqual(provenance["adapterVersion"], before_index["provenance"]["adapterVersion"])
        fields = ("repository", "revision", "build", "module", "artifactSha256")
        self.assertEqual(self.graph(READER, "counting", a, root, "--build-identity",
                                    *(identity[key] for key in fields)), initial)
        other_build = [after_index["buildIdentity"][key] for key in fields]
        self.graph(READER, "counting", a, root, "--build-identity", *other_build, error="Stored build differs")
        same_labels = dict(identity, artifactSha256=after_index["buildIdentity"]["artifactSha256"])
        self.graph(READER, "counting", a, root, "--build-identity", *(same_labels[key] for key in fields),
                   error="Stored build differs")
        self.graph(READER, "counting", a | {"indexSha256": b["indexSha256"]}, root, error="differs from")
        wala = self.graph(READER, "counting", a, root, analyzer="wala")
        self.assertEqual(wala["provenance"]["analyzer"], {"name": "wala", "version": "1.9.0"})
        self.assertIn("check", {edge["target"]["name"] for edge in wala["calls"]})

        limited = self.graph(READER, "counting", a, root, "--edges", "1")
        self.assertEqual((limited["status"], len(limited["calls"])), ("PARTIAL", 1))
        self.assertIn("EDGE_LIMIT", limited["reasons"])
        limited = self.graph(READER, "counting", a, root, "--nodes", "1")
        self.assertEqual((limited["status"], limited["methods"], limited["calls"]), ("PARTIAL", [list(root)], []))
        self.assertIn("NODE_LIMIT", limited["reasons"])
        shallow = self.graph(READER, "counting", a, root, "--depth", "1")
        self.assertEqual((shallow["status"], shallow["reasons"]), ("PARTIAL", ["DEPTH_LIMIT"]))
        self.assertEqual(shallow["methods"], initial["methods"])
        self.assertEqual(shallow["calls"], [edge for edge in initial["calls"] if edge["caller"]["name"] == "count"])
        leaf = self.graph(READER, "counting", a, (*root[:2], "check", root[3]), "--depth", "1")
        self.assertEqual((leaf["status"], leaf["reasons"], len(leaf["calls"])), ("STATIC_CANDIDATES", [], 1))
        unsupported = self.graph(READER, "counting", a, alternate_root)
        self.assertEqual(unsupported, dict(MISSING, status="UNSUPPORTED", reasons=["CROSS_MODULE_NOT_SUPPORTED"]))
        self.assertEqual(self.graph(READER, "counting", dict(a, analysisRunId="never-published"), root), MISSING)
        self.assertEqual(self.graph(READER, "counting", forged_index, root), MISSING)
        missing_root = self.graph(READER, "counting", a, (*root[:3], "(J)I"))
        self.assertEqual((missing_root["status"], missing_root["reasons"], missing_root["calls"]),
                         ("UNRESOLVED", ["ROOT_NOT_IN_ANALYZER"], []))

        alt_result = self.graph(RELAY_READER, "relay-team", c, alternate_root)
        self.assertEqual(alt_result["status"], "PARTIAL")
        self.assertIn("DANGLING_STATIC_CALLS", alt_result["reasons"])
        self.assertTrue(any(edge["target"]["name"] == "transmit" for edge in alt_result["calls"]))
        relay_identity = json.loads(relay.read_bytes())["buildIdentity"]
        public_identity = alt_result["provenance"]["buildIdentity"]
        self.assertNotIn("code.example.invalid", json.dumps(alt_result))
        self.assertNotIn("repository", public_identity)
        self.assertEqual(public_identity["repositorySha256"], sha256(
            json.dumps(relay_identity["repository"]).encode()).hexdigest())
        self.assertEqual(public_identity["module"], "layers:router")
        self.assertEqual(self.graph(RELAY_READER, "relay-team", c, alternate_root, "--build-identity",
                                    *(relay_identity[key] for key in fields)), alt_result)
        self.assertEqual(self.graph(READER, "relay-team", c, alternate_root), MISSING)
        self.assertEqual(self.graph(READER, "relay-team", dict(c, indexSha256="0" * 64), alternate_root), MISSING)
        self.assertEqual(self.graph(READER, "relay-team", dict(c, analysisRunId="never-published"), alternate_root),
                         MISSING)
        self.assert_schema_repair(a, root, initial)
        self.assertEqual(self.cli(PUBLISHER, "publish", "--tenant", "relay-team", "--index", before), a)
        self.assertEqual(self.graph(RELAY_READER, "relay-team", a, root)["provenance"]["tenant"], "relay-team")
        self.assertEqual(self.graph(READER, "counting", a, root), initial)
        self.db("revoke", "jt332_read_scope")
        failure = self.graph(READER, "counting", a, root, error="InsufficientPrivilege")
        for value in (a["analysisRunId"], a["indexSha256"], "demo.count.Counter"):
            self.assertNotIn(value, failure)
        self.assertEqual(self.graph(RELAY_READER, "relay-team", c, alternate_root), alt_result)
        self.assertEqual(list(self.product.rglob("__pycache__")), [])

    def assert_schema_repair(self, receipt, root, initial):
        def catalog():
            return self.db("sql", f"""
                SELECT c.relname, c.oid::text, pg_get_indexdef(i.indexrelid)
                FROM pg_class c LEFT JOIN pg_index i ON i.indexrelid=c.oid
                WHERE c.relnamespace=to_regnamespace('{SCHEMA}') ORDER BY c.relname
            """)

        def structural_state():
            return self.db("sql", f"""
                SELECT 'column', attrelid::regclass::text, attname, format_type(atttypid, atttypmod), attnotnull
                FROM pg_attribute WHERE attrelid IN ('{SCHEMA}.analysis'::regclass, '{SCHEMA}.method'::regclass,
                    '{SCHEMA}.call'::regclass) AND attnum > 0 AND NOT attisdropped
                UNION ALL
                SELECT 'constraint', conrelid::regclass::text, conname, pg_get_constraintdef(oid), convalidated
                FROM pg_constraint WHERE connamespace=to_regnamespace('{SCHEMA}')
                UNION ALL
                SELECT 'trigger', tgrelid::regclass::text, tgname, pg_get_triggerdef(oid), tgenabled IN ('O','A')
                FROM pg_trigger WHERE tgrelid IN ('{SCHEMA}.analysis'::regclass, '{SCHEMA}.method'::regclass,
                    '{SCHEMA}.call'::regclass)
                ORDER BY 1, 2, 3
            """)

        def persisted():
            return {table: self.db("sql", f"SELECT to_jsonb(stored) FROM {SCHEMA}.{table} stored ORDER BY 1")
                    for table in ("analysis", "method", "call")}

        self.db("sql", f"CREATE INDEX analysis_lookup ON {SCHEMA}.analysis (run_id); "
                       f"CREATE INDEX method_lookup ON {SCHEMA}.method ((lower(symbol))) WHERE analyzer = 'wala'")
        original_catalog, original_rows, original_shape = catalog(), persisted(), structural_state()
        self.db("sql", f"DROP INDEX {SCHEMA}.call_outbound")
        self.assertTrue(self.cli(BOOTSTRAP, "init")["initialized"])
        rebuilt = catalog()
        def strip_index_oid(rows):
            return [(name, definition, None if name == "call_outbound" else oid) for name, oid, definition in rows]

        self.assertEqual(strip_index_oid(original_catalog), strip_index_oid(rebuilt))
        self.assertEqual(original_rows, persisted())
        self.assertEqual(original_shape, structural_state())
        self.assertEqual(self.graph(READER, "counting", receipt, root), initial)
        self.assertTrue(self.cli(BOOTSTRAP, "init")["initialized"])
        self.assertEqual(rebuilt, catalog())

        for change, undo, error in (
            (f"DROP INDEX {SCHEMA}.call_outbound; CREATE UNIQUE INDEX global_run_id ON {SCHEMA}.analysis (run_id)",
             f"DROP INDEX {SCHEMA}.global_run_id", "Unexpected unique or exclusion index"),
            (f"DROP INDEX {SCHEMA}.call_outbound; CREATE UNIQUE INDEX folded_symbol ON {SCHEMA}.method "
             "((lower(symbol))) WHERE analyzer = 'wala' AND tenant_id = 'future-tenant'",
             f"DROP INDEX {SCHEMA}.folded_symbol", "Unexpected unique or exclusion index"),
            (f"ALTER TABLE {SCHEMA}.call ADD CONSTRAINT one_caller EXCLUDE USING btree (caller WITH =) "
             "WHERE (tenant_id = 'future-tenant')",
             f"ALTER TABLE {SCHEMA}.call DROP CONSTRAINT one_caller", "Unexpected unique or exclusion index"),
            (f"DROP INDEX {SCHEMA}.call_outbound; ALTER TABLE {SCHEMA}.call DISABLE TRIGGER ALL",
             f"ALTER TABLE {SCHEMA}.call ENABLE TRIGGER ALL", "constraints are incompatible"),
            (f"DROP INDEX {SCHEMA}.call_outbound; ALTER TABLE {SCHEMA}.method DISABLE TRIGGER ALL",
             f"ALTER TABLE {SCHEMA}.method ENABLE TRIGGER ALL", "constraints are incompatible"),
            (f"DROP INDEX {SCHEMA}.call_outbound; CREATE INDEX call_outbound ON {SCHEMA}.call "
             "(tenant_id, run_id, analyzer, caller, target DESC, ordinal)",
             f"DROP INDEX {SCHEMA}.call_outbound", "call_outbound index is incompatible"),
            (f"DROP INDEX {SCHEMA}.call_outbound; ALTER TABLE {SCHEMA}.analysis ALTER COLUMN coverage DROP NOT NULL",
             f"ALTER TABLE {SCHEMA}.analysis ALTER COLUMN coverage SET NOT NULL", "columns are incompatible"),
            (f"DROP INDEX {SCHEMA}.call_outbound; ALTER TABLE {SCHEMA}.call DROP CONSTRAINT call_tenant_id_run_id_analyzer_target_fkey",
             f"ALTER TABLE {SCHEMA}.call ADD FOREIGN KEY (tenant_id, run_id, analyzer, target) REFERENCES {SCHEMA}.method",
             "constraints are incompatible"),
            (f"DROP INDEX {SCHEMA}.call_outbound; CREATE TABLE {SCHEMA}.other_calls () INHERITS ({SCHEMA}.call)",
             f"DROP TABLE {SCHEMA}.other_calls", "tables cannot use inheritance"),
        ):
            with self.subTest(change=change):
                self.db("sql", change)
                current = catalog()
                shape = structural_state()
                self.cli(BOOTSTRAP, "init", error=error)
                self.assertEqual(current, catalog())
                self.assertEqual(shape, structural_state())
                self.assertEqual(original_rows, persisted())
                self.db("sql", undo)
                self.assertTrue(self.cli(BOOTSTRAP, "init")["initialized"])


if __name__ == "__main__":
    unittest.main()
