# SPDX-License-Identifier: GPL-2.0-or-later
"""scripts/setup.py: what it writes, that it leaves existing files alone, the password hash, and the final login check."""
import importlib.util
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
from fake_exchange import FakeExchange  # noqa: E402

spec = importlib.util.spec_from_file_location("setup_script", os.path.join(ROOT, "scripts", "setup.py"))
setup_script = importlib.util.module_from_spec(spec)
spec.loader.exec_module(setup_script)


class HashTests(unittest.TestCase):
    def test_apr1_known_values(self):
        self.assertEqual(setup_script.apr1("hello", "saltsalt"), "$apr1$saltsalt$qdT0pAqsa0h/01U4EjwJY1")

    @unittest.skipUnless(shutil.which("openssl"), "no openssl")
    def test_apr1_agrees_with_openssl(self):
        for pw, salt in (("hello", "saltsalt"), ("a-much-longer-password-0123456789", "abcdefgh"), ("pässwörd", "zzzzzzzz"), ("x", "A.b/C9z0")):
            ref = subprocess.run(["openssl", "passwd", "-apr1", "-salt", salt, "-stdin"], input=pw.encode(), stdout=subprocess.PIPE).stdout.decode().strip()
            self.assertEqual(setup_script.apr1(pw, salt), ref)

    def test_random_text(self):
        a, b = setup_script.random_text(28), setup_script.random_text(28)
        self.assertEqual((len(a), a == b), (28, False))
        self.assertTrue(set(setup_script.random_text(64, "0123456789abcdef")) <= set("0123456789abcdef"))


class RunTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fx = FakeExchange()

    @classmethod
    def tearDownClass(cls):
        cls.fx.stop()

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)
        for name in ("scripts", "lib"):
            shutil.copytree(os.path.join(ROOT, name), os.path.join(self.tmp, name), ignore=shutil.ignore_patterns("__pycache__"))
        os.mkdir(os.path.join(self.tmp, "caldav"))
        shutil.copy(os.path.join(ROOT, ".htaccess.example"), self.tmp)

    def run_setup(self, *args, **env):
        e = {"PATH": os.environ.get("PATH", "")}
        e.update(env)
        return subprocess.run([sys.executable, os.path.join(self.tmp, "scripts", "setup.py")] + list(args), env=e, stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60, cwd=self.tmp)

    def read(self, *p):
        with open(os.path.join(self.tmp, *p)) as f:
            return f.read()

    def mode(self, *p):
        return stat.S_IMODE(os.stat(os.path.join(self.tmp, *p)).st_mode)

    def good_args(self):
        return ["--url", self.fx.url, "--user", self.fx.state.user, "--timezone", "W. Europe Standard Time"]

    def test_first_run_creates_everything_and_logs_in(self):
        r = self.run_setup(*self.good_args(), EWS_PASSWORD=self.fx.state.password)
        out = r.stdout.decode()
        self.assertEqual(r.returncode, 0, out + r.stderr.decode())
        cfg = json.loads(self.read("config", "ews_credentials"))
        self.assertEqual((cfg["username"], cfg["password"], cfg["timezone"]), (self.fx.state.user, self.fx.state.password, "W. Europe Standard Time"))
        self.assertEqual(self.mode("config", "ews_credentials"), 0o600)
        self.assertEqual(self.mode("config"), 0o700)
        secret = self.read("config", "mcp_secret")
        token = secret.strip().splitlines()[-1].split(": ")[1]
        self.assertRegex(token, r"^[0-9a-f]{64}$")
        self.assertIn("x-api-key: " + token, out)
        self.assertEqual(self.mode("config", "mcp_secret"), 0o600)
        user, pw = [l.split(":", 1)[1].strip() for l in out.splitlines() if l.strip().startswith(("user:", "password:"))]
        user, hashed = self.read("caldav", ".htpasswd").strip().split(":", 1)
        self.assertEqual(hashed, setup_script.apr1(pw, hashed.split("$")[2]))
        self.assertIn("Require valid-user", self.read("caldav", ".htaccess"))
        self.assertIn("AuthUserFile " + self.tmp + "/caldav/.htpasswd", self.read("caldav", ".htaccess"))
        self.assertTrue(os.path.exists(os.path.join(self.tmp, ".htaccess")))
        self.assertIn("exchange", out)
        self.assertIn("OK", out)
        self.assertNotIn(self.fx.state.password, out + r.stderr.decode(), "the Exchange password is never printed")

    def test_second_run_changes_nothing_and_shows_no_secrets(self):
        self.run_setup(*self.good_args(), EWS_PASSWORD=self.fx.state.password)
        before = [self.read("config", "ews_credentials"), self.read("config", "mcp_secret"), self.read("caldav", ".htpasswd")]
        r = self.run_setup("--no-check")
        out = r.stdout.decode()
        self.assertEqual(r.returncode, 0, out)
        self.assertEqual(before, [self.read("config", "ews_credentials"), self.read("config", "mcp_secret"), self.read("caldav", ".htpasswd")])
        self.assertNotIn(before[1].strip().splitlines()[-1].split(": ")[1], out)
        self.assertNotIn("password:", out)

    def test_new_secret_and_new_caldav_password_replace_only_those(self):
        self.run_setup(*self.good_args(), "--no-check", EWS_PASSWORD="x")
        cred, secret, htpasswd = self.read("config", "ews_credentials"), self.read("config", "mcp_secret"), self.read("caldav", ".htpasswd")
        r = self.run_setup("--no-check", "--new-secret", "--new-caldav-password", "--caldav-user", "phone", "--apache-path", "/srv/web/ews/")
        self.assertEqual(r.returncode, 0, r.stdout.decode())
        self.assertEqual(cred, self.read("config", "ews_credentials"))
        self.assertNotEqual(secret, self.read("config", "mcp_secret"))
        self.assertTrue(self.read("caldav", ".htpasswd").startswith("phone:"))
        self.assertNotEqual(htpasswd, self.read("caldav", ".htpasswd"))
        self.assertIn("AuthUserFile /srv/web/ews/caldav/.htpasswd", self.read("caldav", ".htaccess"))

    def test_wrong_password_is_reported(self):
        r = self.run_setup(*self.good_args(), EWS_PASSWORD="wrong")
        self.assertEqual(r.returncode, 1)
        self.assertIn("BAD_AUTH", r.stdout.decode())

    def test_missing_input_and_bad_options(self):
        r = self.run_setup("--no-check")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("needed", r.stderr.decode())
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "config", "ews_credentials")))
        self.assertEqual(self.run_setup("--bogus").returncode, 2)
        r = self.run_setup(*self.good_args(), "--no-check", "--caldav-user", "bad user;", EWS_PASSWORD="x")
        self.assertNotEqual(r.returncode, 0)

    def test_no_caldav_leaves_the_directory_alone(self):
        self.run_setup(*self.good_args(), "--no-check", "--no-caldav", EWS_PASSWORD="x")
        self.assertEqual(os.listdir(os.path.join(self.tmp, "caldav")), [])


if __name__ == "__main__":
    unittest.main()
