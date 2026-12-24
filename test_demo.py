import contextlib
import csv
import io
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import demo
import fix_deals
import funnel_audit
from test_fix_plan import PlanCase

HERE = os.path.dirname(os.path.abspath(__file__))



class DemoCase(unittest.TestCase):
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


class DemoTests(DemoCase):
    def test_the_reports_numbers_move_by_the_three_rows_approved_and_come_back(self):
        out = self.run_demo()
        self.assertEqual(re.findall(r"on a deal \| (\d) of 7", out), ["1", "4", "3"])
        self.assertEqual(re.findall(r"left off a live deal at their account \| (\d)", out), ["6", "3", "4"])

    def test_every_planted_case_is_proposed_sent_to_a_person_or_skipped(self):
        self.run_demo()
        with open("demo-out/plan.csv", newline="", encoding="utf-8-sig") as f:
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


class SuccessMeasureTests(PlanCase):
    """Which numbers in the report move for a stranded lead that never asked for a demo (metrics.md)."""

    def numbers(self):
        self.assertEqual(self.run_cmd("export", "--out", self.path("e"))[0], 0)
        with contextlib.redirect_stdout(io.StringIO()):
            funnel_audit.main(["--leads", self.path("e/leads.csv"), "--opps", self.path("e/opportunities.csv"),
                               "--roles", self.path("e/contact_roles.csv"), "--contacts", self.path("e/contacts.csv"),
                               "--today", "2026-12-18", "--out", self.path("r.md"), "--fix-lists", self.path("fixes")])
        with open(self.path("r.md"), encoding="utf-8") as f:
            text = f.read()
        return (int(re.search(r"\*\*(\d+) leads were never converted", text).group(1)),
                int(re.search(r"Hand-raisers on a deal \| (\d+) of", text).group(1)))

    def lowers_section_4_only(self, action):
        self.org.get("Lead", self.lead).update(LeadSource="Webinar", LastActivityDate="2026-12-01")
        self.add_lead("Hal", "hal@zed.com", "Zed", LastActivityDate="2026-12-01")  # a demo request with no deal
        self.assertEqual(self.numbers(), (1, 0))
        self.assertEqual(self.run_cmd("plan", "--from", self.path("fixes/stranded_leads.csv"), "--out", self.path("plan.csv"))[0], 0)
        row, = self.read_csv("plan.csv")
        self.assertEqual(row["action"], action)
        self.write_csv("plan.csv", [{**row, "approve": "yes"}])
        self.assertIn("and verified", self.run_cmd("apply", self.path("plan.csv"), "--convert-leads")[1])
        self.assertEqual(self.numbers(), (0, 0))

    def test_converting_one(self):
        self.lowers_section_4_only("convert")

    def test_the_first_person_on_a_deal_can_reveal_a_colleague_left_off_it(self):
        self.org.get("Lead", self.lead).update(Company="Acme Inc", LastActivityDate="2026-12-01")
        self.add_lead("Bo Ray", "bo@acme.com", "Acme Holdings", LastActivityDate="2026-12-01")
        self.assertEqual(self.numbers(), (1, 0))
        self.attach(self.add_contact("Ann Lee", "ann@acme.com"))
        self.assertEqual(self.numbers(), (1, 1))  # Ann is on the deal, and now Bo is known to be left off it

    def test_attaching_one(self):
        self.add_contact("Ann Lee", "ann@acme.com")
        self.lowers_section_4_only("attach")


class ReadmeTests(DemoCase):
    """The README is where a stranger starts, so what it shows has to be what happens."""

    def setUp(self):
        super().setUp()
        with open(os.path.join(HERE, "README.md"), encoding="utf-8") as f:
            self.readme = f.read()

    def test_the_demo_output_shown_is_the_demo_output(self):
        shown = re.search(r"python3 demo\.py\n```.*?```text\n(.*?)```", self.readme, re.S).group(1)
        real = iter(self.run_demo().splitlines())
        for line in shown.splitlines():
            if line and line != "...":
                self.assertIn(line, real, "not in the demo output, or out of order")

    def test_every_command_shown_is_one_the_script_accepts(self):
        lines = re.findall(r"^python3 fix_deals\.py (.+)$", self.readme.replace("\\\n", " "), re.M)
        self.assertEqual({line.split()[0] for line in lines}, {"export", "plan", "apply", "undo"})
        for line in lines:
            with self.subTest(line=line):
                fix_deals.parser().parse_args(shlex.split(line))

    def test_every_option_is_in_the_readme(self):
        for flag in ("--convert-leads", "--converted-status", "--undo-file"):
            self.assertIn(flag, self.readme)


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
