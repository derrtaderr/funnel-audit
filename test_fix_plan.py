import csv
import errno
import os
import unittest
from unittest import mock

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
        self.fake.writes.clear()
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


class OddWebsiteTests(PlanCase):
    BAD = ("http://[acme.com", "acme.com\u2100", "https://acme.com]", "http://[::1", "//[")

    def test_an_address_that_can_not_be_read_counts_as_no_website(self):
        for url in self.BAD:
            with self.subTest(url=url):
                self.org.get("Account", self.acct)["Website"] = url
                self.assertEqual(self.plan()[0]["matched_by"], "company name")

    def test_and_on_an_account_nobody_asked_about(self):
        other = self.org.add("Account", Name="Acme Holdings")
        for url in self.BAD:
            with self.subTest(url=url):
                self.org.get("Account", other)["Website"] = url
                self.assertEqual(self.plan()[0]["status"], "proposed")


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

    def test_a_colleagues_email_domain_alone(self):
        # Two strangers at one email provider we don't know about look just like two colleagues.
        self.org.get("Account", self.acct)["Website"] = None
        self.add_contact("Bo", "bo@ACME.com")
        for lead_company in ("Acme", "Zeta"):
            with self.subTest(lead_company=lead_company):
                self.org.get("Lead", self.lead)["Company"] = lead_company
                row, = self.asks("contact on this account", "Check that it's a company's domain")
                self.assertEqual(row["matched_by"], "colleague's domain")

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

    def test_one_person_with_two_leads_for_one_deal_is_told_on_both(self):
        twin = self.add_lead("Annie Lee", "ANN@acme.com ", "Acme")
        other = self.add_lead("Bo", "bo@acme.com", "Acme")
        for has_contact in (False, True):
            with self.subTest(has_contact=has_contact):
                if has_contact:
                    self.add_contact("Ann Lee", "ann@acme.com")
                rows = {r["lead_id"]: r["why"] for r in self.plan(*[(x, self.deal) for x in (self.lead, twin, other)])}
                self.assertIn(f"This person has another lead for this deal ({twin}). Approve one of them.", rows[self.lead])
                self.assertIn(f"This person has another lead for this deal ({self.lead}). Approve one of them.", rows[twin])
                self.assertNotIn("another lead", rows[other])

    def test_a_second_lead_counts_only_if_its_row_can_be_approved_for_the_same_deal(self):
        self.org.tables["Contact"].clear()
        converted = self.add_lead("Annie Lee", "ann@acme.com", "Acme", IsConverted=True)
        globex = self.add_deal("Globex", self.org.add("Account", Name="Globex"))
        elsewhere = self.add_lead("Annie Lee", "ann@acme.com", "Globex")
        rows = self.plan((self.lead, self.deal), (converted, self.deal), (elsewhere, globex))
        self.assertEqual({r["deal_id"] for r in rows if r["lead_id"] == elsewhere}, {globex})
        for r in rows:
            self.assertNotIn("another lead", r["why"])

    def test_leads_without_an_email_are_not_taken_for_one_person(self):
        self.org.get("Lead", self.lead)["Email"] = None
        for r in self.plan((self.lead, self.deal), (self.add_lead("Bo", None, "Acme"), self.deal)):
            self.assertNotIn("another lead", r["why"])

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


class PeopleOnTheDealTests(PlanCase):
    """Every row shows who is on its deal, so a person can see someone that no rule about names would find."""

    def on_deal(self):
        return self.plan()[0]["on_deal"]

    def test_everyone_with_name_and_email(self):
        self.assertEqual(self.on_deal(), "nobody you can see")
        self.attach(self.add_contact("Zed\nQ", "zed@acme.com"))
        for name, email in (("Annie L.", "a@gmail.com"), ("bo diaz", None)):
            self.attach(self.add_contact(name, email))
        hidden = self.add_contact("Di", None)
        self.attach(hidden)
        self.org.hide(hidden, self.org.user_id)
        self.assertEqual(self.on_deal(), f"Annie L. (a@gmail.com); bo diaz (no email); Zed Q (zed@acme.com); can't be read ({hidden})")

    def test_a_conversion_says_to_check_the_list_first(self):
        self.assertNotIn("on_deal", self.plan()[0]["why"])
        self.attach(self.add_contact("Annie L.", "a@gmail.com"))
        row, = self.plan()
        self.assertIn("The deal already has 1 person on it. Check the on_deal column first: if this lead is there under another "
                      "name or email, leave this row blank.", row["why"])
        self.assertEqual((row["status"], row["action"]), ("proposed", "convert"))
        self.attach(self.add_contact("Bo", None))
        self.assertIn("already has 2 people on it", self.plan()[0]["why"])
        self.add_contact("Ann Lee", "ann@acme.com")
        self.assertNotIn("on_deal", self.plan()[0]["why"], "an attach can be undone, and makes no second contact")

    def test_someone_with_two_roles_is_listed_once(self):
        bo = self.add_contact("Bo", None)
        self.attach(bo)
        self.attach(bo)
        self.assertEqual(self.on_deal(), "Bo (no email)")

    def test_a_contact_without_a_name_still_shows_its_email(self):
        self.attach(self.add_contact(None, "bo@acme.com"))
        self.assertEqual(self.on_deal(), "no name (bo@acme.com)")

    def test_a_long_list_is_cut(self):
        for i in range(10):
            self.attach(self.add_contact(f"P{i:02}", None))
        self.assertNotIn("more", self.on_deal())
        for i in range(10, 13):
            self.attach(self.add_contact(f"P{i:02}", None))
        self.assertTrue(self.on_deal().endswith("P09 (no email); and 3 more"), self.on_deal())

    def test_a_name_never_runs_as_a_formula(self):
        self.attach(self.add_contact("=HYPERLINK(1)", None))
        self.assertEqual(self.on_deal(), "'=HYPERLINK(1) (no email)")

    def test_skipped_rows_have_it_too(self):
        self.attach(self.add_contact("Bo Diaz", "ann@acme.com"))
        row, = self.plan()
        self.assertEqual((row["status"], row["on_deal"]), ("skipped", "Bo Diaz (ann@acme.com)"))
        del self.org.tables["Opportunity"][self.deal]
        self.assertEqual(self.on_deal(), "")

    def test_each_deal_has_its_own_list(self):
        other = self.add_deal("Acme expansion", self.acct)
        self.attach(self.add_contact("Bo", None), other)
        self.assertEqual({r["deal_id"]: r["on_deal"] for r in self.plan()},
                         {self.deal: "nobody you can see", other: "Bo (no email)"})


class SharedEmailTests(PlanCase):
    """An address like info@ belongs to a contact, who need not be the person behind the lead."""

    def setUp(self):
        super().setUp()
        self.org.get("Lead", self.lead)["Email"] = "info@acme.com"

    def test_the_contact_has_another_name(self):
        for name in ("Bo Diaz", "Annie Lee", "Ann", "-"):
            with self.subTest(name=name):
                self.org.tables["Contact"].clear()
                contact = self.add_contact(name, "info@acme.com")
                row, = self.plan()
                self.assertEqual((row["status"], row["action"], row["contact_id"]), ("needs a person", "attach", contact))
                self.assertIn(f"That contact is {name} ({contact}), not Ann Lee. Approving puts {name} on the deal", row["why"])

    def test_the_same_name_typed_differently_is_no_reason(self):
        self.add_contact("ANN  L\u00e9e", "info@acme.com")
        self.assertEqual(self.plan()[0]["status"], "proposed")

    def test_of_two_contacts_the_one_with_the_leads_name_is_used(self):
        bo = self.add_contact("Bo Diaz", "info@acme.com", CreatedDate="2020-01-01T00:00:00.000+0000")
        ann = self.add_contact("Ann LEE", "info@acme.com")
        row, = self.plan()
        self.assertEqual((row["status"], row["contact_id"]), ("needs a person", ann))
        self.assertIn(f"2 contacts on this account have this email. This row uses Ann LEE ({ann}), the one with the lead's name", row["why"])
        self.add_contact("Ann Lee", "info@acme.com", CreatedDate="2100-01-01T00:00:00.000+0000")
        self.assertIn(f"This row uses Ann LEE ({ann}), the oldest with the lead's name", self.plan()[0]["why"])
        self.org.get("Lead", self.lead)["Name"] = "Cy Ray"
        row, = self.plan()
        self.assertEqual((row["status"], row["contact_id"]), ("needs a person", bo))
        self.assertIn(f"This row uses Bo Diaz ({bo}), the oldest", row["why"])

    def test_a_lead_with_no_readable_name_is_not_the_same_person(self):
        self.org.get("Lead", self.lead)["Name"] = "?"
        self.add_contact("-", "info@acme.com")
        self.assertEqual(self.plan()[0]["status"], "needs a person")


class SamePersonOtherEmailTests(PlanCase):
    """People are matched by email. Someone with the same name may be the same person, so a human looks."""

    def looked_at(self, *words, action="convert"):
        row, = self.plan()
        self.assertEqual((row["status"], row["action"]), ("needs a person", action), row["why"])
        for w in words:
            self.assertIn(w, row["why"])

    def test_same_name_on_the_deal_however_it_is_written(self):
        elsewhere = self.org.add("Account", Name="Globex")
        for lead, name, email, account in (
                ("Ann Lee", "Ann Lee", None, self.acct), ("Ann Lee", "ANN  LEE", "ann.lee@gmail.com", self.acct),
                ("Ann Lee", "Ann Lee", "ann@globex.com", elsewhere), ("Zo\u00eb O'Brien", "Zoe OBrien", None, self.acct),
                ("S\u00f8ren \u0141ukasz-Stra\u00dfe", "Soren Lukasz Strasse", None, self.acct),
                ("\u674e \u5b89", "\u674e\u5b89", None, self.acct)):
            with self.subTest(lead=lead, name=name):
                self.org.tables["OpportunityContactRole"].clear()
                self.org.tables["Contact"].clear()
                self.org.get("Lead", self.lead)["Name"] = lead
                contact = self.add_contact(name, email, account)
                self.attach(contact)
                self.looked_at(f"{name} ({contact}, {email or 'no email'}) has the same name and is already on this deal",
                               "If that's the same person, leave this row blank", "second contact")

    def test_same_name_on_the_account_only(self):
        contact = self.add_contact("Ann Lee", None)
        self.looked_at(f"Ann Lee ({contact}, no email) has the same name and is on this account, but not on this deal",
                       "add that contact to the deal by hand")

    def test_beside_the_contact_the_row_attaches(self):
        ann = self.add_contact("Ann Lee", "ann@acme.com")
        twin = self.add_contact("Ann Lee", "ann@home.example")
        self.looked_at(twin, "not on this deal", f"they have two contacts, and this row puts {ann} on the deal", action="attach")
        self.attach(twin)
        self.looked_at(twin, "already on this deal", "on the deal twice", action="attach")

    def test_the_contact_the_row_attaches_and_other_names_are_no_reason(self):
        self.attach(self.add_contact("Bo Ray", "bo@acme.com"))
        self.add_contact("Cy Lee", "cy@acme.com")  # the same last name counts only on the deal
        self.assertEqual(self.plan()[0]["status"], "proposed")
        self.add_contact("Ann Lee", "ann@acme.com")
        self.assertEqual(self.plan()[0]["status"], "proposed")

    def test_same_last_name_on_the_deal(self):
        for lead, name in (("Ann Lee", "A. Lee"), ("Ann Lee", "Annie Lee"), ("Ann Lee", "Bob LEE"), ("Ann Lee", "Lee"),
                           ("Ann Lee Jr.", "Ann M Lee"), ("Ann Lee", "Bob Lee III"), ("Ann Lee Jr", "Bob Lee III"),
                           ("Ann G\u00fcng\u00f6r", "Bob Gungor"), ("Mar\u00eda Garc\u00eda L\u00f3pez", "Maria Garcia"),
                           ("Ann Smith-Jones", "Ann Jones"), ("Ann O'Brien", "Bob O Brien"), ("Ann De Luca", "Bob DeLuca")):
            with self.subTest(lead=lead, name=name):
                self.org.tables["OpportunityContactRole"].clear()
                self.org.tables["Contact"].clear()
                self.org.get("Lead", self.lead)["Name"] = lead
                contact = self.add_contact(name, "x@acme.com")
                self.assertEqual(self.plan()[0]["status"], "proposed", "on the account alone it's no reason")
                self.attach(contact)
                self.looked_at(f"{name} ({contact}, x@acme.com) has the same last name and is already on this deal",
                               "If that's the same person, leave this row blank")

    def test_another_last_name_on_the_deal_is_no_reason(self):
        for name in ("Ann Ray", "Lee Ray", "Ann Slee", "Ann"):
            self.attach(self.add_contact(name, None))
        self.assertEqual(self.plan()[0]["status"], "proposed")

    def test_a_contact_on_the_deal_that_can_not_be_read(self):
        hidden = self.add_contact("Ann Lee", "ann@acme.com")
        self.attach(hidden)
        self.org.hide(hidden, self.org.user_id)
        self.looked_at(hidden, "can't read", "may be this person", "second contact")
        self.add_contact("Ann Lee", "ANN@acme.com")
        self.looked_at(hidden, "can't read", "on the deal twice", action="attach")

    def test_what_only_looks_like_a_shared_last_name_is_no_reason(self):
        for lead, name in (("Ann Ray Jr", "Bob Lee Jr"), ("Ann O'Brien", "Bob Brien")):
            with self.subTest(lead=lead, name=name):
                self.org.tables["OpportunityContactRole"].clear()
                self.org.get("Lead", self.lead)["Name"] = lead
                self.attach(self.add_contact(name, None))
                self.assertEqual(self.plan()[0]["status"], "proposed")

    def test_names_with_nothing_to_compare_are_not_the_same(self):
        self.org.get("Lead", self.lead)["Name"] = "."
        self.attach(self.add_contact("-", "bo@acme.com"))
        self.assertEqual(self.plan()[0]["status"], "proposed")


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


class ListTests(PlanCase):
    def refuse(self, header, *rows):
        self.write_csv("bad.csv", [dict(zip(header, r)) for r in rows], header)
        code, out = self.run_cmd("plan", "--from", self.path("bad.csv"), "--out", self.path("plan.csv"))
        self.assertEqual(code, 1)
        self.assertEqual(self.fake.hits, 0, "a bad list should be caught before calling Salesforce")
        return out

    def test_the_same_person_in_both_lists_is_planned_once(self):
        for name in ("a.csv", "b.csv"):
            self.write_csv(name, [{"lead_id": self.lead, "deal_id": self.deal}])
        self.run_cmd("plan", "--from", self.path("a.csv"), self.path("b.csv"), "--out", self.path("plan.csv"))
        self.assertEqual([r["status"] for r in self.read_csv("plan.csv")], ["proposed"])

    def test_short_ids_from_a_report_work(self):
        row, = self.plan((self.lead[:15], self.deal[:15]))
        self.assertEqual((row["lead_id"], row["deal_id"], row["status"]), (self.lead, self.deal, "proposed"))

    def test_hubspot_ids_are_refused_with_the_line(self):
        out = self.refuse(["lead_id", "deal_id"], [self.lead, self.deal], ["90210", "5551"])
        self.assertIn("line 3", out)
        self.assertIn("HubSpot", out)

    def test_the_wrong_list_is_named(self):
        self.assertIn("lead_id", self.refuse(["deal_id", "deal"], [self.deal, "x"]))

    def test_an_empty_list_makes_an_empty_plan(self):
        self.write_csv("list.csv", [], ["lead_id", "deal_id"])
        code, out = self.run_cmd("plan", "--from", self.path("list.csv"), "--out", self.path("plan.csv"))
        self.assertEqual((code, self.read_csv("plan.csv")), (0, []))
        self.assertIn("Nobody", out)

    def test_a_missing_file_is_one_plain_line(self):
        code, out = self.run_cmd("plan", "--from", self.path("nope.csv"), "--out", self.path("plan.csv"))
        self.assertEqual((code, out.count("\n")), (1, 1))
        self.assertIn("nope.csv", out)

    def test_approvals_are_never_overwritten(self):
        self.plan()
        rows = self.read_csv("plan.csv")
        rows[0]["approve"] = "yes"
        self.write_csv("plan.csv", rows)
        code, out = self.run_cmd("plan", "--from", self.path("list.csv"), "--out", self.path("plan.csv"))
        self.assertEqual(code, 1)
        self.assertIn("approv", out)
        self.assertEqual(self.read_csv("plan.csv")[0]["approve"], "yes")
        self.plan_again_is_fine_without_approvals()

    def semicolons(self, name):
        with open(self.path(name), encoding="utf-8-sig") as f:
            rows = list(csv.reader(f))
        with open(self.path(name), "w", newline="", encoding="utf-8-sig") as f:
            csv.writer(f, delimiter=";").writerows(rows)

    def test_a_list_saved_with_semicolons_or_tabs_works(self):
        for mark in ";\t":
            with self.subTest(mark=mark), open(self.path("list.csv"), "w") as f:
                f.write(f"lead_id{mark}deal_id\n{self.lead}{mark}{self.deal}\n")
            code, out = self.run_cmd("plan", "--from", self.path("list.csv"), "--out", self.path("plan.csv"))
            self.assertEqual((code, self.read_csv("plan.csv")[0]["lead_id"]), (0, self.lead), out)

    def test_approvals_in_a_plan_saved_with_semicolons_are_never_overwritten(self):
        rows = self.plan()
        self.write_csv("plan.csv", [{**rows[0], "approve": "yes", "lead_name": "Lee, Ann"}])
        self.semicolons("plan.csv")
        with open(self.path("plan.csv"), "rb") as f:
            before = f.read()
        code, out = self.run_cmd("plan", "--from", self.path("list.csv"), "--out", self.path("plan.csv"))
        self.assertEqual(code, 1)
        self.assertIn("approv", out)
        with open(self.path("plan.csv"), "rb") as f:
            self.assertEqual(f.read(), before)

    def test_a_plan_that_can_not_be_saved_says_so_and_leaves_nothing(self):
        self.write_csv("list.csv", [{"lead_id": self.lead, "deal_id": self.deal}])
        with mock.patch.object(fd.os, "replace", side_effect=OSError(errno.ENOSPC, "No space left on device")):
            code, out = self.run_cmd("plan", "--from", self.path("list.csv"), "--out", self.path("plan.csv"))
        self.assertEqual((code, os.listdir(self.dir)), (1, ["list.csv"]))
        self.assertIn("Couldn't save", out)
        self.assertIn("plan.csv", out)

    def test_blank_rows_in_a_list_are_skipped(self):
        with open(self.path("list.csv"), "w") as f:
            f.write(f"lead_id,deal_id\n,\n{self.lead},{self.deal}\n\n , \n")
        code, out = self.run_cmd("plan", "--from", self.path("list.csv"), "--out", self.path("plan.csv"))
        self.assertEqual((code, len(self.read_csv("plan.csv"))), (0, 1), out)

    def test_a_file_that_is_not_a_plan_is_never_replaced(self):
        self.write_csv("list.csv", [{"lead_id": self.lead, "deal_id": self.deal}])
        for name, text in (("leads.csv", "Id,Name\n1,Ann\n"), ("notes.txt", "call Ann\n"), ("list.csv", None), ("old.xls", "\udcff\udcfe")):
            with self.subTest(name=name):
                if text:
                    with open(self.path(name), "w", encoding="utf-8", errors="surrogateescape") as f:
                        f.write(text)
                with open(self.path(name), "rb") as f:
                    before = f.read()
                code, out = self.run_cmd("plan", "--from", self.path("list.csv"), "--out", self.path(name))
                self.assertEqual(code, 1)
                self.assertIn("isn't a plan", out)
                with open(self.path(name), "rb") as f:
                    self.assertEqual(f.read(), before)

    def plan_again_is_fine_without_approvals(self):
        rows = self.read_csv("plan.csv")
        rows[0]["approve"] = ""
        self.write_csv("plan.csv", rows)
        self.plan()

    def test_excel_is_told_the_text_is_unicode(self):
        # Without the mark Excel reads the file in an older format, and Zoë comes back damaged and is refused.
        self.org.get("Lead", self.lead)["Name"] = "Zo\u00eb \u6797"
        self.plan()
        with open(self.path("plan.csv"), "rb") as f:
            self.assertTrue(f.read().startswith(b"\xef\xbb\xbf"))
        self.assertEqual(self.read_csv("plan.csv")[0]["lead_name"], "Zo\u00eb \u6797")

    def test_formulas_in_crm_text_are_made_harmless(self):
        self.org.get("Lead", self.lead)["Name"] = "=cmd|' /C calc'!A0"
        self.org.get("Lead", self.lead)["LeadSource"] = "@SUM(A1)"
        row, = self.plan()
        self.assertEqual((row["lead_name"], row["fills_lead_source"]), ("'=cmd|' /C calc'!A0", "'@SUM(A1)"))


if __name__ == "__main__":
    unittest.main()
