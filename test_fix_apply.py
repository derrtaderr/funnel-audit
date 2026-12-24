import json
import os
import unittest
from unittest import mock

import fix_deals as fd
from test_fix_plan import PlanCase


class ApplyCase(PlanCase):
    def approve(self, *pairs, only=None, word="yes"):
        """Plan the pairs and approve every row, or only the rows for these deals."""
        if os.path.exists(self.path("plan.csv")):
            os.unlink(self.path("plan.csv"))
        rows = self.plan(*pairs)
        for r in rows:
            if only is None or r["deal_id"] in only:
                r["approve"] = word
        self.write_csv("plan.csv", rows)
        return rows

    def apply(self, *flags):
        self.fake.writes.clear()
        self.code, self.out = self.run_cmd("apply", self.path("plan.csv"), *flags)
        return self.out

    def roles(self, deal=None):
        return [r for r in self.org.all("OpportunityContactRole") if r["OpportunityId"] == (deal or self.deal)]

    def log(self):
        with open(self.path("undo.jsonl")) as f:
            return [json.loads(line) for line in f]


class AttachTests(ApplyCase):
    def setUp(self):
        super().setUp()
        self.ann = self.add_contact("Ann Lee", "ann@acme.com")

    def test_nothing_is_written_without_a_yes(self):
        for word in ("", "no", "y", "yes?", "TRUE"):
            self.approve(word=word)
            self.apply()
            self.assertEqual((self.code, self.fake.writes), (0, []), word)
        self.assertIn("only the word yes", self.out)

    def test_an_approved_row_is_attached_and_read_back(self):
        self.approve(word=" Yes ")
        self.apply()
        self.assertEqual([r["ContactId"] for r in self.roles()], [self.ann])
        self.assertEqual(self.code, 0, self.out)
        self.assertIn("attached and verified", self.out)
        self.assertIn("Ann Lee", self.out)
        self.assertFalse(self.org.get("Lead", self.lead)["IsConverted"])

    def test_a_second_run_writes_nothing(self):
        self.approve()
        self.apply()
        self.apply()
        self.assertEqual((self.code, self.fake.writes, len(self.roles())), (0, [], 1))
        self.assertIn("already done", self.out)

    def test_a_plan_from_another_org_is_refused(self):
        rows = self.approve()
        rows[0]["org_id"] = "00D000000000001EAA"
        self.write_csv("plan.csv", rows)
        self.assertIn("another", self.apply())
        self.assertEqual((self.code, self.fake.writes), (1, []))

    def test_one_line_from_another_org_refuses_the_whole_plan(self):
        rows = self.approve()
        self.write_csv("plan.csv", rows + [{**rows[0], "org_id": ""}])
        self.apply()
        self.assertEqual((self.code, self.fake.writes), (1, []))

    def test_a_file_that_is_not_a_plan(self):
        self.write_csv("plan.csv", [{"approve": "yes", "lead_id": self.lead}])
        self.assertIn("column", self.apply())
        self.assertEqual(self.code, 1)

    def test_a_damaged_id_is_refused_with_its_line(self):
        rows = self.approve()
        rows[0]["deal_id"] = "006/../../x"
        self.write_csv("plan.csv", rows)
        self.assertIn("line 2", self.apply())
        self.assertEqual((self.code, self.fake.writes), (1, []))


class ConvertTests(ApplyCase):
    def test_an_approved_conversion_waits_for_its_own_flag(self):
        self.approve()
        self.apply()
        self.assertEqual((self.code, self.fake.writes), (0, []))
        self.assertIn("--convert-leads", self.out)

    def test_with_the_flag_the_lead_joins_the_existing_deal(self):
        self.approve()
        self.apply("--convert-leads")
        self.assertEqual(self.code, 0, self.out)
        lead = self.org.get("Lead", self.lead)
        self.assertEqual((lead["IsConverted"], lead["ConvertedOpportunityId"], lead["Status"]), (True, self.deal, "Qualified"))
        self.assertEqual([r["ContactId"] for r in self.roles()], [lead["ConvertedContactId"]])
        self.assertEqual(len(self.org.all("Opportunity")), 1)
        self.assertIn("converted and verified", self.out)
        self.apply("--convert-leads")
        self.assertEqual((self.code, self.fake.writes), (0, []))

    def test_a_chosen_status_is_used_and_a_wrong_one_is_refused_before_writing(self):
        self.org.add("LeadStatus", MasterLabel="Customer", SortOrder=3, IsConverted=True)
        self.approve()
        self.assertIn("Qualified, Customer", self.apply("--convert-leads", "--converted-status", "Open"))
        self.assertEqual((self.code, self.fake.writes), (1, []))
        self.apply("--convert-leads", "--converted-status", "Customer")
        self.assertEqual(self.org.get("Lead", self.lead)["Status"], "Customer")

    def test_two_leads_for_one_person_make_one_contact(self):
        twin = self.add_lead("Ann Lee", "ann@acme.com", "Acme")
        self.approve((self.lead, self.deal), (twin, self.deal))
        self.apply("--convert-leads")
        self.assertEqual((len(self.org.all("Contact")), len(self.roles())), (1, 1))
        self.assertIn("already done", self.out)


if __name__ == "__main__":
    unittest.main()
