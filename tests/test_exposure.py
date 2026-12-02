#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""The web-exposure invariants that can be checked from the files alone.

    python3 tests/test_exposure.py

Apache itself is not involved (scripts/check_exposure.py checks the real server from outside).
These tests pin the layout that makes a wrong file mode or a forgotten .htaccess harmless:
  * only the CGI entry points are executable;
  * every directory that holds code, secrets or job files has its own deny-all .htaccess;
  * the example root .htaccess denies by default and enables CGI for mcp.py only.
"""
import os
import re
import subprocess
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CGI_ENTRY_POINTS = {"mcp.py", "caldav/dav.py"}
DENIED_DIRS = ("config", "logs", "cache", "lib", "scripts", "tests")
SKIP = {".git", "__pycache__", ".claude"}


def tracked_files():
    try:
        out = subprocess.check_output(["git", "ls-files", "-s"], cwd=ROOT, universal_newlines=True, stderr=subprocess.DEVNULL)
    except (OSError, subprocess.CalledProcessError):
        return None
    return [(line.split()[0], line.split("\t", 1)[1]) for line in out.splitlines()]


def read(*parts):
    with open(os.path.join(ROOT, *parts)) as f:
        return f.read()


class ExposureTests(unittest.TestCase):
    def executables(self):
        """Every executable .py / .sh on disk except the CGI entry points."""
        found = []
        for base, dirs, names in os.walk(ROOT):
            dirs[:] = [d for d in dirs if d not in SKIP]
            for n in names:
                rel = os.path.relpath(os.path.join(base, n), ROOT)
                if n.endswith((".py", ".sh")) and rel not in CGI_ENTRY_POINTS and os.access(os.path.join(base, n), os.X_OK):
                    found.append(rel)
        return sorted(found)

    def test_the_cgi_entry_points_are_executable(self):
        for path in CGI_ENTRY_POINTS:
            self.assertTrue(os.access(os.path.join(ROOT, path), os.X_OK), path)

    def test_the_command_line_scripts_are_executable(self):
        # They are run directly, and they refuse CGI themselves (next tests), so the mode is not what keeps them safe.
        names = sorted("scripts/" + n for n in os.listdir(os.path.join(ROOT, "scripts")) if n.endswith((".py", ".sh")))
        self.assertGreaterEqual(len(names), 5)
        for rel in names:
            self.assertIn(rel, self.executables(), rel)

    def test_every_executable_script_that_is_not_a_cgi_entry_point_refuses_to_run_as_cgi(self):
        for rel in self.executables():
            text = read(*rel.split("/"))
            if rel.endswith(".py"):
                first_import = re.search(r"(?m)^(?:import (?!os$|sys$)|from )\S+", text)
                guard = text.find("GATEWAY_INTERFACE")
                self.assertGreater(guard, 0, rel + ": no CGI guard")
                self.assertTrue(first_import is None or guard < first_import.start(), rel + ": the guard must come before the first other import")
            else:
                self.assertIn("GATEWAY_INTERFACE", text, rel)
            interpreter = ["bash"] if rel.endswith(".sh") else [sys.executable]
            proc = subprocess.run(interpreter + [os.path.join(ROOT, rel)], env={"PATH": os.environ.get("PATH", ""), "GATEWAY_INTERFACE": "CGI/1.1"},
                                  stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=20, cwd=ROOT)
            self.assertNotEqual(proc.returncode, 0, rel)
            self.assertTrue(proc.stdout.startswith(b"Status: 403 Forbidden\r\nContent-Type: text/plain\r\n\r\n"), "{0}: {1!r}".format(rel, proc.stdout[:80]))
            self.assertEqual(proc.stderr, b"", rel)

    def test_no_other_python_file_is_executable(self):
        self.assertEqual([r for r in self.executables() if r not in self.guarded_names()], [])

    def guarded_names(self):
        return ["scripts/" + n for n in os.listdir(os.path.join(ROOT, "scripts")) if n.endswith((".py", ".sh"))]

    def test_code_and_data_directories_deny_everything(self):
        for d in DENIED_DIRS:
            text = read(d, ".htaccess")
            self.assertRegex(text, r"(?m)^\s*Require all denied\s*$", d)
            self.assertRegex(text, r"(?m)^\s*Deny from all\s*$", d)
            self.assertNotRegex(text, r"(?i)require all granted|allow from all|valid-user|ExecCGI|cgi-script", d)

    def test_no_nested_htaccess_reopens_a_denied_directory(self):
        for d in DENIED_DIRS:
            for base, dirs, names in os.walk(os.path.join(ROOT, d)):
                dirs[:] = [x for x in dirs if x not in SKIP]
                if base != os.path.join(ROOT, d) and ".htaccess" in names:
                    self.fail("nested .htaccess below a denied directory: " + os.path.relpath(base, ROOT))

    def test_every_directory_with_code_is_covered(self):
        for entry in sorted(os.listdir(ROOT)):
            path = os.path.join(ROOT, entry)
            if not os.path.isdir(path) or entry in SKIP or entry.startswith(".") or entry == "caldav":
                continue
            self.assertIn(entry, DENIED_DIRS, "directory {0}/ has no deny-all .htaccess: add it to DENIED_DIRS and create it".format(entry))

    def test_root_example_denies_by_default_and_allows_only_mcp(self):
        text = read(".htaccess.example")
        live = "\n".join(l for l in text.splitlines() if not l.lstrip().startswith("#"))
        self.assertRegex(live, r"(?m)^\s*Require all denied", "root must deny by default")
        self.assertNotRegex(live, r"(?m)^\s*AddHandler", "no handler for every .py")
        handlers = re.findall(r"<Files(?:Match)?\s+\"([^\"]+)\">\s*SetHandler cgi-script", live)
        self.assertEqual(handlers, ["mcp.py"])
        self.assertIn("-Indexes", live)
        self.assertRegex(live, r"RedirectMatch 404 .*\\\.git")

    def test_generated_caldav_htaccess_requires_a_login(self):
        text = read("scripts", "setup.py")
        self.assertIn("Require valid-user", text)
        self.assertIn("AuthType Basic", text)

    def test_gitignore_keeps_secrets_and_captures_out(self):
        text = read(".gitignore")
        for pattern in ("config/mcp_secret", "config/ews_credentials", "config/observed_state.json",
                        "caldav/.htpasswd", "/.htaccess"):
            self.assertIn(pattern, text)


if __name__ == "__main__":
    unittest.main()
