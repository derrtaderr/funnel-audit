import os
import unittest

import fix_deals as fd
import funnel_audit as fa
from fix_case import FixCase


class ExportTests(FixCase):
    def setUp(self):
        super().setUp()
        o = self.org
        self.acct = o.add("Account", Name="Acme")
        self.deal = o.add("Opportunity", Name="Acme deal", AccountId=self.acct, StageName="Proposal", Amount=48000.0,
                          CreatedDate="2026-07-01T09:00:00.000+0000")
        self.ann = o.add("Contact", Name="Ann", Email="ann@acme.com", AccountId=self.acct)
        self.role = o.add("OpportunityContactRole", OpportunityId=self.deal, ContactId=self.ann)
        o.add("Lead", Name="Ann", Email="ann@acme.com", Company="Acme", LeadSource="Demo Request", IsConverted=True,
              ConvertedOpportunityId=self.deal, CreatedDate="2026-06-01T09:00:00.000+0000")
        self.bo = o.add("Lead", Name="Bo", Email="bo@acme.com", Company="Acme", LeadSource="Demo Request",
                        CreatedDate="2026-06-02T09:00:00.000+0000", LastActivityDate="2026-12-01")

    def load(self):
        return [fa.load(self.path(f"out/{n}.csv"), k) for n, k in
                (("leads", "leads"), ("opportunities", "opps"), ("contact_roles", "roles"), ("contacts", "contacts"))]

    def contents(self):
        return {n: self.read_csv(f"out/{n}") for n in os.listdir(self.path("out"))}

    def test_the_report_reads_the_export_as_is(self):
        self.fake.page_size = 1
        code, out = self.run_cmd("export", "--out", self.path("out"))
        self.assertEqual(code, 0, out)
        r = fa.audit(*self.load(), today=fa.parse_date("2026-12-18"))
        self.assertEqual((r["n_leads"], r["n_hr"], len(r["hr_on_deal"])), (2, 2, 1))
        self.assertEqual([(l["id"], o["id"]) for l, o in r["hr_off_deal"]], [(self.bo, self.deal)])
        self.assertEqual(r["stranded_value"], 48000)
        self.assertIn("2 leads", out)
        self.assertEqual(self.fake.writes, [])

    def test_a_failed_export_leaves_the_last_good_files_alone(self):
        self.run_cmd("export", "--out", self.path("out"))
        before = self.contents()
        self.org.add("Lead", Name="Cy")
        self.fake.answer_next("GET", 200, {"records": [], "done": True})
        self.fake.answer_next("GET", 403, [{"errorCode": "REQUEST_LIMIT_EXCEEDED", "message": ""}])
        code, out = self.run_cmd("export", "--out", self.path("out"))
        self.assertEqual(code, 1)
        self.assertIn("request limit", out)
        self.assertEqual(self.contents(), before)

    def test_an_empty_org_still_writes_readable_files(self):
        for t in self.org.tables.values():
            t.clear()
        self.assertEqual(self.run_cmd("export", "--out", self.path("out"))[0], 0)
        self.assertEqual(self.load(), [[], [], [], []])

    def test_formulas_in_crm_text_are_made_harmless(self):
        self.org.add("Lead", Name="Eve", Email="eve@evil.com", Company='=HYPERLINK("http://evil.com","Acme")')
        self.org.get("Opportunity", self.deal)["Amount"] = -500.0
        self.run_cmd("export", "--out", self.path("out"))
        self.assertIn('\'=HYPERLINK("http://evil.com","Acme")', [r["Company"] for r in self.read_csv("out/leads.csv")])
        self.assertEqual(self.read_csv("out/opportunities.csv")[0]["Amount"], "-500.0")

    def test_a_file_that_is_not_an_export_is_never_replaced(self):
        os.makedirs(self.path("out"))
        with open(self.path("out/contacts.csv"), "w") as f:
            f.write("Name,Phone\nAnn,555\n")
        code, out = self.run_cmd("export", "--out", self.path("out"))
        self.assertEqual((code, os.listdir(self.path("out")), self.fake.hits), (1, ["contacts.csv"], 0))
        self.assertIn("contacts.csv", out)

    def test_nor_is_one_that_has_more_columns_than_ours(self):
        os.makedirs(self.path("out"))
        for header in ("Id,Email,Notes", "Email,Id", "Id,Email,"):
            with self.subTest(header=header):
                with open(self.path("out/contacts.csv"), "w") as f:
                    f.write(header + "\nx,y,z\n")
                self.assertEqual(self.run_cmd("export", "--out", self.path("out"))[0], 1)
                with open(self.path("out/contacts.csv")) as f:
                    self.assertEqual(f.read(), header + "\nx,y,z\n")

    def test_exporting_again_to_the_same_folder_is_fine(self):
        for _ in range(2):
            self.assertEqual(self.run_cmd("export", "--out", self.path("out"))[0], 0)


class SafeCellTests(unittest.TestCase):
    def test_only_text_that_starts_like_a_formula_changes(self):
        for bad in ("=1+1", "+1+cmd", "-2+3", "@SUM(A1)", "\t=1", "\r=1", "  =1", "\uff1d1"):
            self.assertEqual(fd.safe_cell(bad), "'" + bad)
        for fine in ("Acme", "a=b", "-500.0", "+15", "", "2026-01-01"):
            self.assertEqual(fd.safe_cell(fine), fine)
        self.assertEqual((fd.safe_cell(None), fd.safe_cell(True), fd.safe_cell(5.0)), ("", "true", "5.0"))


if __name__ == "__main__":
    unittest.main()
