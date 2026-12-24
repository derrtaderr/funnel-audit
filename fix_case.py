"""Shared setup for the fix_deals tests: a fake Salesforce, a temp folder and a way to run commands."""
import contextlib
import csv
import io
import os
import shutil
import tempfile
import unittest
from unittest import mock

import fake_salesforce as fs
import fix_deals as fd


class FixCase(unittest.TestCase):
    def setUp(self):
        self.org = fs.Org()
        self.fake = fs.FakeSalesforce(self.org)
        self.addCleanup(self.fake.close)
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)
        env = mock.patch.dict(os.environ, {"SF_INSTANCE_URL": self.fake.url, "SF_ACCESS_TOKEN": self.org.token})
        env.start()
        self.addCleanup(env.stop)

    def path(self, name):
        return os.path.join(self.dir, name)

    def run_cmd(self, *argv):
        """Run a command. Returns (exit code, everything it printed)."""
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            try:
                code = fd.main([str(a) for a in argv])
            except SystemExit as e:
                code = e.code
                if isinstance(code, str):
                    print(code)
                    code = 1
        self.assertNotIn(self.org.token, out.getvalue(), "the token was printed")
        self.assertNotIn("Traceback", out.getvalue())
        return code or 0, out.getvalue()

    def read_csv(self, name):
        with open(self.path(name), newline="", encoding="utf-8-sig") as f:
            return list(csv.DictReader(f))

    def write_csv(self, name, rows, header=None):
        with open(self.path(name), "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, header or list(rows[0]))
            w.writeheader()
            w.writerows(rows)
        return self.path(name)
