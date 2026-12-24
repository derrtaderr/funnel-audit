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


class NeedsAPersonTests(PlanCase):
    def asks(self, *words, rows=1):
        got = self.plan()
        self.assertEqual([r["status"] for r in got], ["needs a person"] * rows)
        for r in got:
            for w in words:
                self.assertIn(w, r["why"])
        return got

    def test_company_name_alone(self):
        self.org.get("Lead", self.lead)["Email"] = "ann@elsewhere.com"
        row, = self.asks("company name")
        self.assertEqual(row["matched_by"], "company name")

    def test_a_personal_address_never_counts_as_a_domain(self):
        self.org.get("Lead", self.lead)["Email"] = "ann@gmail.com"
        self.org.get("Account", self.acct)["Website"] = "gmail.com"
        self.add_contact("Bo", "bo@gmail.com")
        self.assertEqual(self.asks("company name")[0]["matched_by"], "company name")

    def test_nothing_in_common(self):
        self.org.get("Lead", self.lead).update(Email=None, Company="Zeta")
        self.assertEqual(self.asks("Nothing")[0]["matched_by"], "nothing")

    def test_names_with_no_latin_letters_are_not_all_the_same_company(self):
        self.org.get("Lead", self.lead).update(Email=None, Company="\u682a\u5f0f\u4f1a\u793e")
        self.org.get("Account", self.acct)["Name"] = "\u6709\u9650"
        self.assertEqual(self.asks()[0]["matched_by"], "nothing")

    def test_two_live_deals_get_a_row_each(self):
        other = self.add_deal("Acme expansion", self.acct, Amount=9000.0)
        rows = self.asks("2 live deals", rows=2)
        self.assertEqual({r["deal_id"]: r["other_deals"] for r in rows}, {self.deal: other, other: self.deal})

    def test_an_older_deal_counts_only_while_it_is_open(self):
        old = {"CreatedDate": "2025-01-01T09:00:00.000+0000"}
        self.add_deal("Won last year", self.acct, StageName="Closed Won", IsClosed=True, IsWon=True, **old)
        self.add_deal("Lost", self.acct, StageName="Closed Lost", IsClosed=True)
        self.assertEqual([r["status"] for r in self.plan()], ["proposed"])
        self.add_deal("Still open", self.acct, **old)
        self.asks("2 live deals", rows=2)

    def test_two_companies_with_one_name(self):
        twin = self.org.add("Account", Name="ACME, LLC")
        self.assertEqual(self.asks("Another account")[0]["other_accounts"], twin)

    def test_two_accounts_with_one_website(self):
        twin = self.org.add("Account", Name="Globex", Website="acme.com")
        self.org.add("Account", Name="Near miss", Website="notacme.com")
        self.assertEqual(self.asks("Another account")[0]["other_accounts"], twin)

    def test_a_colleague_on_another_account(self):
        twin = self.org.add("Account", Name="Globex")
        self.add_contact("Bo", "bo@acme.com", twin)
        self.assertEqual(self.asks("Another account")[0]["other_accounts"], twin)

    def test_the_same_person_on_another_account_would_become_two_contacts(self):
        self.org.get("Lead", self.lead)["Email"] = "ann@gmail.com"
        ann = self.add_contact("Ann", "ann@gmail.com", self.org.add("Account", Name="Globex"))
        row, = self.asks("second contact", ann)
        self.assertEqual(row["action"], "convert")

    def test_two_contacts_with_the_leads_email(self):
        self.add_contact("Ann new", "ann@acme.com", CreatedDate="2026-05-01T00:00:00.000+0000")
        old = self.add_contact("Ann old", "ann@acme.com", CreatedDate="2020-05-01T00:00:00.000+0000")
        self.assertEqual(self.asks("2 contacts")[0]["contact_id"], old)


class SkippedTests(PlanCase):
    def skipped(self, *words, pairs=()):
        row, = self.plan(*pairs)
        self.assertEqual((row["status"], row["action"]), ("skipped", ""))
        for w in words:
            self.assertIn(w, row["why"])
        return row

    def test_already_on_the_deal(self):
        self.attach(self.add_contact("Ann", "ANN@acme.com"))
        self.skipped("Already on")

    def test_already_on_another_live_deal_at_the_account(self):
        # Attaching to the listed deal as well would put one demo request on two deals.
        other = self.add_deal("Acme expansion", self.acct)
        self.attach(self.add_contact("Ann", "ann@acme.com"), other)
        rows = self.plan()
        self.assertEqual({r["status"] for r in rows}, {"skipped"})
        self.assertIn(other, rows[0]["why"])

    def test_already_converted_names_the_contact_left_off(self):
        ann = self.add_contact("Ann", "ann@acme.com")
        self.org.get("Lead", self.lead).update(IsConverted=True, ConvertedContactId=ann, ConvertedAccountId=self.acct)
        self.skipped("Already converted", ann)

    def test_converted_onto_this_deal(self):
        self.org.get("Lead", self.lead).update(IsConverted=True, ConvertedOpportunityId=self.deal)
        self.skipped("Already on")

    def test_lead_deleted(self):
        del self.org.tables["Lead"][self.lead]
        self.assertEqual(self.skipped("lead", "deleted")["lead_id"], self.lead)

    def test_deal_deleted(self):
        del self.org.tables["Opportunity"][self.deal]
        self.assertEqual(self.skipped("deal", "deleted")["deal_id"], self.deal)

    def test_deal_lost(self):
        self.org.get("Opportunity", self.deal).update(StageName="Closed Lost", IsClosed=True)
        self.skipped("lost")

    def test_deal_without_an_account(self):
        self.org.get("Opportunity", self.deal)["AccountId"] = None
        self.skipped("no account")

    def test_a_dead_deal_does_not_hide_the_live_one_in_the_same_list(self):
        lost = self.add_deal("Lost", self.acct, StageName="Closed Lost", IsClosed=True)
        rows = self.plan((self.lead, lost), (self.lead, self.deal))
        self.assertEqual({r["deal_id"]: r["status"] for r in rows}, {lost: "skipped", self.deal: "proposed"})


class SideEffectTests(PlanCase):
    def test_a_conversion_says_it_is_final_and_fills_a_blank_lead_source(self):
        row, = self.plan()
        self.assertIn("can't be undone", row["side_effects"])
        self.assertIn("lead source is blank and will be filled with 'Demo Request'", row["side_effects"])
        self.assertEqual(row["fills_lead_source"], "Demo Request")

    def test_a_deal_with_a_lead_source_keeps_it(self):
        self.org.get("Opportunity", self.deal)["LeadSource"] = "Webinar"
        row, = self.plan()
        self.assertEqual(row["fills_lead_source"], "")
        self.assertNotIn("lead source", row["side_effects"])

    def test_attaching_never_fills_the_lead_source(self):
        self.add_contact("Ann", "ann@acme.com")
        row, = self.plan()
        self.assertEqual(row["fills_lead_source"], "")
        self.assertIn("Can be undone", row["side_effects"])


if __name__ == "__main__":
    unittest.main()
