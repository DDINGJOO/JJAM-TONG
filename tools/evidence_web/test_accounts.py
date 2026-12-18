"""The local user registry is tenant-scoped and takes effect at the next request."""
from base64 import b64encode
from concurrent.futures import ThreadPoolExecutor
import io
import json
from pathlib import Path
import secrets
import stat
import tempfile
import unittest
from unittest.mock import patch

from .accounts import Accounts, disable, main, set_password


def basic(user, password):
    return "Basic " + b64encode((user + ":" + password).encode()).decode("ascii")


class AccountTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "accounts.json"
        self.tenant = "research-west"
        self.secret = "임시:" + secrets.token_hex(16)

    def register(self, user="mina"):
        set_password(self.path, self.tenant, user, self.secret)
        return Accounts(self.path, self.tenant)

    def test_reload_rotation_disable_and_distinct_user(self):
        auth = self.register()
        self.assertEqual(self.tenant, auth.tenant)
        first = basic("mina", self.secret)
        self.assertEqual("mina", auth.authenticate(first))
        self.assertIsNone(auth.authenticate(basic("mina", self.secret + "x")))
        self.assertIsNone(auth.authenticate(basic("other", self.secret)))
        self.register("review.east")
        replacement = secrets.token_hex(24)
        set_password(self.path, self.tenant, "mina", replacement)
        self.assertIsNone(auth.authenticate(first))
        self.assertEqual("mina", auth.authenticate(basic("mina", replacement)))
        disable(self.path, self.tenant, "mina")
        self.assertIsNone(auth.authenticate(basic("mina", replacement)))
        self.assertEqual("review.east", auth.authenticate(basic("review.east", self.secret)))

    def test_private_salted_verifiers_and_independent_updates(self):
        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(self.register, ("first", "second")))
        text = self.path.read_text()
        self.assertNotIn(self.secret, text)
        self.assertEqual(0o600, stat.S_IMODE(self.path.stat().st_mode))
        users = json.loads(text)["users"]
        self.assertNotEqual(users["first"]["salt"], users["second"]["salt"])
        self.assertNotEqual(users["first"]["verifier"], users["second"]["verifier"])

    def test_reject_other_tenant_and_invalid_configuration(self):
        auth = self.register()
        with self.assertRaises(ValueError):
            Accounts(self.path, "another")
        with self.assertRaises(ValueError):
            disable(self.path, "another", "mina")
        original = self.path.read_text()
        data = json.loads(original)
        for malformed in ("", "null", "{", "[" * 2000, " " * (256 * 1024) + original,
                          json.dumps(dict(data, extra="x")),
                          json.dumps(dict(data, tenant="other")),
                          json.dumps(dict(data, users={"mina": {"salt": "00"}})),
                          '{"tenant":"research-west",' + original[1:]):
            self.path.write_text(malformed)
            self.assertIsNone(auth.authenticate(basic("mina", self.secret)))
            with self.assertRaises(ValueError):
                Accounts(self.path, self.tenant)
        self.path.unlink()
        self.assertIsNone(auth.authenticate(basic("mina", self.secret)))

    def test_failed_update_retains_previous_file_and_removes_temporary_copy(self):
        self.register()
        previous = self.path.read_bytes()
        with patch("os.replace", side_effect=OSError), self.assertRaises(OSError):
            disable(self.path, self.tenant, "mina")
        self.assertEqual(previous, self.path.read_bytes())
        self.assertEqual([self.path], list(self.path.parent.iterdir()))
        self.path.write_text("{}")
        with self.assertRaises(ValueError):
            disable(self.path, self.tenant, "mina")
        self.assertEqual("{}", self.path.read_text())

    def test_path_and_permissions(self):
        auth = self.register()
        self.path.chmod(0o644)
        self.assertIsNone(auth.authenticate(basic("mina", self.secret)))
        self.path.chmod(0o600)
        target = self.path.with_name("target")
        self.path.rename(target)
        self.path.symlink_to(target)
        self.assertIsNone(auth.authenticate(basic("mina", self.secret)))
        with self.assertRaises((OSError, ValueError)):
            disable(self.path, self.tenant, "mina")
        with self.assertRaises(ValueError):
            Accounts(Path(__file__), self.tenant)

    def test_input_contract(self):
        for name in ("", " Mixed", "Alice", "a:b", "user\n", "비교"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                self.register(name)
        for invalid in ("short", self.secret + "\n", "x" * 1025):
            with self.assertRaises(ValueError):
                set_password(self.path, self.tenant, "mina", invalid)
        auth = self.register()
        for header in (None, "", "Bearer x", "Basic ", "Basic !!!", "Basic YTpi", "Basic /w==",
                       basic("mina", self.secret) + " ", "Basic " + "A" * 10000):
            self.assertIsNone(auth.authenticate(header))

    def test_interactive_commands_do_not_echo_password(self):
        args = ["accounts", str(self.path), "--tenant", self.tenant, "--user", "mina"]
        with patch("sys.stdout", new_callable=io.StringIO) as out, \
                patch("sys.stderr", new_callable=io.StringIO) as err, \
                patch("getpass.getpass", return_value=self.secret) as prompt:
            with patch("sys.argv", args):
                main()
            self.assertEqual(2, prompt.call_count)
            auth = Accounts(self.path, self.tenant)
            self.assertEqual("mina", auth.authenticate(basic("mina", self.secret)))
            with patch("sys.argv", args + ["--disable"]):
                main()
            self.assertEqual(2, prompt.call_count)
            self.assertIsNone(auth.authenticate(basic("mina", self.secret)))
            self.assertNotIn(self.secret, out.getvalue() + err.getvalue())

    def test_mismatched_confirmation_never_creates_a_file(self):
        args = ["accounts", str(self.path), "--tenant", self.tenant, "--user", "mina"]
        with patch("sys.argv", args), patch("sys.stderr", new_callable=io.StringIO) as err, \
                patch("getpass.getpass", side_effect=[self.secret, self.secret + "x"]), \
                self.assertRaises(SystemExit) as failure:
            main()
        self.assertEqual(2, failure.exception.code)
        self.assertFalse(self.path.exists())
        self.assertNotIn(self.secret, err.getvalue())
