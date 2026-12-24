import unittest

import fix_deals as fd
from fix_case import FixCase


class PlanCase(FixCase):
    """One company, one open deal, and a lead who asked for a demo a month before it."""

    def setUp(self):
        super().setUp()
        self.acct = self.org.add("Account", Name="Acme Inc", Website="https://www.acme.com/about")
        self.deal = self.add_deal("Acme renewal", self.acct, Amount=48000.0)
        self.lead = self.add_lead("Ann Lee", "ann@acme.com", "Acme")

    def add_deal(self, name, account, **kw):
        kw = {"StageName": "Proposal", "CreatedDate": "2026-07-01T09:00:00.000+0000", **kw}
        return self.org.add("Opportunity", Name=name, AccountId=account, **kw)

    def add_lead(self, name, email, company, **kw):
        kw = {"LeadSource": "Demo Request", "CreatedDate": "2026-06-01T09:00:00.000+0000", **kw}
        return self.org.add("Lead", Name=name, Email=email, Company=company, **kw)

    def add_contact(self, name, email, account=None, **kw):
        return self.org.add("Contact", Name=name, Email=email, AccountId=account or self.acct, **kw)

    def attach(self, contact, deal=None):
        return self.org.add("OpportunityContactRole", OpportunityId=deal or self.deal, ContactId=contact)

    def plan(self, *pairs):
        """Plan these (lead, deal) pairs and return the plan's rows."""
        pairs = pairs or [(self.lead, self.deal)]
        self.write_csv("list.csv", [{"lead_id": a, "deal_id": b} for a, b in pairs])
        code, self.out = self.run_cmd("plan", "--from", self.path("list.csv"), "--out", self.path("plan.csv"))
        self.assertEqual(code, 0, self.out)
        self.assertEqual(self.fake.writes, [], "plan must never write")
        return self.read_csv("plan.csv")


class MatchTests(PlanCase):
    def test_a_work_email_on_the_accounts_website_domain_is_proposed_as_a_conversion(self):
        row, = self.plan()
        want = {"approve": "", "status": "proposed", "action": "convert", "lead_id": self.lead, "lead_name": "Ann Lee",
                "email": "ann@acme.com", "company": "Acme", "deal_id": self.deal, "deal_name": "Acme renewal",
                "deal_stage": "Proposal", "deal_amount": "48000", "account_id": self.acct, "account_name": "Acme Inc",
                "contact_id": "", "matched_by": "email domain", "org_id": self.org.id}
        self.assertEqual({k: row[k] for k in want}, want)
        self.assertIn("website", row["why"])
        self.assertIn("1 proposed", self.out)

    def test_a_colleagues_email_on_the_account_is_enough_for_a_domain_match(self):
        self.org.get("Account", self.acct)["Website"] = None
        self.add_contact("Bo", "bo@ACME.com")
        row, = self.plan()
        self.assertEqual((row["status"], row["matched_by"]), ("proposed", "email domain"))
        self.assertIn("contact", row["why"])

    def test_a_contact_with_the_leads_email_is_attached_so_no_second_contact_is_made(self):
        ann = self.add_contact("Ann Lee", "Ann@Acme.com")
        row, = self.plan()
        self.assertEqual((row["status"], row["action"], row["contact_id"], row["matched_by"]),
                         ("proposed", "attach", ann, "email"))
        self.assertIn("lead itself stays open", row["side_effects"])

    def test_the_same_gmail_address_on_a_contact_is_a_match(self):
        self.org.get("Lead", self.lead)["Email"] = "ann@gmail.com"
        ann = self.add_contact("Ann Lee", "ann@gmail.com")
        row, = self.plan()
        self.assertEqual((row["status"], row["contact_id"]), ("proposed", ann))


if __name__ == "__main__":
    unittest.main()
