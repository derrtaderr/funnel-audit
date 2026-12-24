import contextlib
import csv
import io
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import demo

HERE = os.path.dirname(os.path.abspath(__file__))



class DemoTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.dir)

    def run_demo(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = demo.main()
        self.assertEqual(code, 0, out.getvalue())
        return out.getvalue()

    def test_the_reports_numbers_move_by_the_three_rows_approved_and_come_back(self):
        out = self.run_demo()
        self.assertEqual(re.findall(r"on a deal \| (\d) of 7", out), ["1", "4", "3"])
        self.assertEqual(re.findall(r"left off a live deal at their account \| (\d)", out), ["6", "3", "4"])

    def test_every_planted_case_is_proposed_sent_to_a_person_or_skipped(self):
        self.run_demo()
        with open("demo-out/plan.csv", newline="") as f:
            got = {(r["lead_name"], r["status"], r["action"]) for r in csv.DictReader(f)}
        self.assertEqual(got, {
            ("Ana Ortiz", "proposed", "attach"), ("Ben Cole", "proposed", "convert"),
            ("Cleo Hart", "needs a person", "convert"), ("Dev Rao", "needs a person", "convert"),
            ("Eli Stone", "needs a person", "convert"), ("Gus Lind", "skipped", "")})

    def test_it_can_be_run_twice(self):
        self.assertEqual(self.run_demo(), self.run_demo())

    def test_your_own_settings_are_not_touched(self):
        with mock.patch.dict(os.environ, {"SF_INSTANCE_URL": "https://real.my.salesforce.com", "SF_ACCESS_TOKEN": "real"}):
            self.run_demo()
            self.assertEqual(os.environ["SF_ACCESS_TOKEN"], "real")


class PracticeServerTests(unittest.TestCase):
    def test_the_commands_work_from_a_shell_with_the_settings_it_prints(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder)
        server = subprocess.Popen([sys.executable, "-u", os.path.join(HERE, "fake_salesforce.py"), "--port", "0"],
                                  stdout=subprocess.PIPE, text=True)
        self.addCleanup(server.stdout.close)
        self.addCleanup(server.wait)
        self.addCleanup(server.terminate)
        settings = dict(re.fullmatch(r"export (\w+)=(\S+)\n", server.stdout.readline()).groups() for _ in range(2))
        done = subprocess.run([sys.executable, os.path.join(HERE, "fix_deals.py"), "export", "--out", "x"], cwd=folder,
                              env={**os.environ, **settings}, capture_output=True, text=True, timeout=20)
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        self.assertIn("7 leads", done.stdout)


if __name__ == "__main__":
    unittest.main()
