import csv
import datetime as dt
import errno
import json
import os
import subprocess
import sys
import unittest
from unittest import mock

import fix_deals as fd
from test_fix_plan import PlanCase


class ApplyCase(PlanCase):
    def setUp(self):
        super().setUp()
        self.attach(self.org.new_id("Contact"), self.org.new_id("Opportunity"))  # someone on some other deal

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

    def much_later(self):
        """Pretend the wait after an unknown write is over."""
        over = mock.patch.object(fd, "WAIT", 0)
        over.start()
        self.addCleanup(over.stop)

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

    def test_the_result_names_the_contact_that_was_put_on(self):
        self.org.get("Contact", self.ann)["Name"] = "Bo Diaz"
        who = f"Ann Lee, as contact Bo Diaz ({self.ann}) -> Acme renewal: "
        self.approve()
        self.apply()
        self.assertIn(who + "attached and verified", self.out)
        self.apply()
        self.assertIn(who + "already done", self.out)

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

    def test_a_plan_saved_in_an_old_encoding_says_how_to_save_it(self):
        self.approve()
        with open(self.path("plan.csv"), "ab") as f:
            f.write(b"\xe9\n")
        self.assertIn("CSV UTF-8", self.apply())
        self.assertIn("plan.csv", self.out)
        self.assertEqual((self.code, self.fake.writes), (1, []))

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


class ChangedSinceThePlanTests(ApplyCase):
    def refused(self, *words):
        self.apply("--convert-leads")
        self.assertEqual((self.code, self.fake.writes), (1, []), self.out)
        for w in words:
            self.assertIn(w, self.out)

    def test_each_fact_the_person_saw(self):
        deal, lead = self.org.get("Opportunity", self.deal), self.org.get("Lead", self.lead)
        for row, field, new, said in ((deal, "StageName", "Negotiation", "deal stage was 'Proposal', now 'Negotiation'"),
                                      (deal, "Amount", 1.0, "deal amount"), (deal, "Name", "Other", "deal name"),
                                      (lead, "Email", "ann@new.acme.com", "email"), (lead, "Company", "Acme GmbH", "company"),
                                      (lead, "Name", "Ann Li", "lead name")):
            with self.subTest(field=field, new=new):
                old = row[field]
                self.approve()
                row[field] = new
                self.refused(said, "Run plan again")
                row[field] = old

    def test_the_contact_moved_to_another_account(self):
        ann = self.add_contact("Ann", "ann@acme.com")
        self.approve()
        self.org.get("Contact", ann)["AccountId"] = self.org.add("Account", Name="Globex")
        self.refused("action was 'attach', now 'convert'")

    def test_the_contact_was_renamed(self):
        ann = self.add_contact("Ann Lee", "ann@acme.com")
        self.assertEqual(self.approve()[0]["contact_name"], "Ann Lee")
        self.org.get("Contact", ann)["Name"] = "Bo Diaz"
        self.refused("contact name was 'Ann Lee', now 'Bo Diaz'", "Run plan again")

    def test_a_contact_appeared_so_converting_would_make_a_second_one(self):
        self.approve()
        self.add_contact("Ann", "ann@acme.com")
        self.refused("action was 'convert', now 'attach'")

    def test_gone_lost_or_converted_somewhere_else(self):
        self.approve()
        self.org.get("Opportunity", self.deal).update(IsClosed=True, StageName="Closed Lost")
        self.refused("lost")
        self.org.get("Opportunity", self.deal).update(IsClosed=False, StageName="Proposal")
        self.org.get("Lead", self.lead).update(IsConverted=True, ConvertedContactId=None)
        self.refused("Already converted")
        del self.org.tables["Lead"][self.lead]
        self.refused("deleted")

    def test_now_on_another_deal_at_the_company(self):
        ann = self.add_contact("Ann", "ann@acme.com")
        other = self.add_deal("Acme expansion", self.acct)
        self.approve(only=[self.deal])
        self.attach(ann, other)
        self.refused("Acme expansion")

    def test_a_new_live_deal_or_lookalike_account(self):
        self.approve()
        other = self.add_deal("Acme expansion", self.acct)
        self.refused("new live deal", other)
        del self.org.tables["Opportunity"][other]
        twin = self.org.add("Account", Name="Acme")
        self.refused("another account", twin)

    def test_a_contact_with_the_same_email_added_since(self):
        # On no account, on another account, and a second one on this account.
        for account in (None, self.org.add("Account", Name="Globex")):
            with self.subTest(account=account):
                self.org.tables["Contact"].clear()
                self.approve()
                new = self.org.add("Contact", Name="Ann Lee", Email="ANN@acme.com", AccountId=account)
                self.refused("another contact with this email", new)
        self.org.tables["Contact"].clear()
        self.add_contact("Ann Lee", "ann@acme.com", CreatedDate="2020-01-01T00:00:00.000+0000")
        self.approve()
        self.refused("another contact with this email", self.add_contact("Ann Lee", "ann@acme.com"))

    def test_a_contact_the_plan_already_named_is_no_change(self):
        ann = self.org.add("Contact", Name="Ann Lee", Email="ann@acme.com")
        self.assertIn(ann, self.approve()[0]["why"])
        self.apply("--convert-leads")
        self.assertEqual(self.code, 0, self.out)

    def test_someone_who_may_be_this_person_turned_up_since(self):
        me = self.org.user_id
        for has_contact in (False, True):
            for name, on, seen in (("Ann Lee", False, True), ("Ann Lee", True, True), ("Bob Lee", True, True), ("Di", True, False)):
                with self.subTest(has_contact=has_contact, name=name, on=on, seen=seen):
                    for kind in ("Contact", "OpportunityContactRole"):
                        self.org.tables[kind].clear()
                    if has_contact:
                        self.add_contact("Ann Lee", "ann@acme.com")
                    self.approve()
                    new = self.add_contact(name, None)
                    if on:
                        self.attach(new)
                    if not seen:
                        self.org.hide(new, me)
                    self.refused("someone who may be this person", new)

    def test_the_people_on_the_deal_changed_since(self):
        bo = self.add_contact("Bo Diaz", "bo@gmail.com")
        for has_contact in (False, True):
            with self.subTest(has_contact=has_contact):
                self.org.tables["OpportunityContactRole"].clear()
                if has_contact:
                    self.add_contact("Ann Lee", "ann@acme.com")
                self.approve()
                role = self.attach(bo)
                self.refused("now on the deal: Bo Diaz (bo@gmail.com)", "Run plan again")
                self.assertNotIn("the people on the deal were", self.out)
                self.approve()
                del self.org.tables["OpportunityContactRole"][role]
                self.refused(f"no longer on the deal: {bo}")
                self.attach(bo)
                self.approve()
                for field, value, said in (("Name", "Annie L.", "Annie L. (bo@gmail.com)"), ("Email", None, "Bo Diaz (no email)")):
                    old = self.org.get("Contact", bo)[field]
                    self.org.get("Contact", bo)[field] = value
                    self.refused(f"the people on the deal were 'Bo Diaz (bo@gmail.com)', now '{said}'")
                    self.org.get("Contact", bo)[field] = old

    def test_a_name_that_looks_like_a_formula_is_no_change(self):
        self.attach(self.add_contact("=Bo", None))
        self.approve()
        self.apply("--convert-leads")
        self.assertEqual((self.code, len(self.roles())), (0, 2), self.out)

    def test_a_change_past_the_tenth_person_counts_too(self):
        many = [self.add_contact(f"P{i:02}", None) for i in range(12)]
        roles = [self.attach(c) for c in many]
        self.approve()
        self.org.tables["OpportunityContactRole"].pop(roles[-1])
        self.attach(self.add_contact("P99", None))
        self.refused("now on the deal: P99", f"no longer on the deal: {many[-1]}")

    def test_people_this_plans_own_rows_put_on_the_deal_are_no_change(self):
        # The usual way through: contacts first, then a second run for the conversions.
        self.add_contact("Bo Ray", "bo@acme.com")
        self.attach(self.add_contact("Zed", None))
        bo, cy = (self.add_lead(n, e, "Acme") for n, e in (("Bo Ray", "bo@acme.com"), ("Cy Hart", "cy@acme.com")))
        self.approve((bo, self.deal), (self.lead, self.deal), (cy, self.deal))
        self.apply()
        self.assertEqual((self.code, len(self.roles())), (0, 2), self.out)
        self.apply("--convert-leads")
        self.assertEqual((self.code, len(self.roles())), (0, 4), self.out)

    def test_someone_an_earlier_run_added_and_a_new_plan_listed_is_no_change(self):
        self.add_contact("Bo Ray", "bo@acme.com")
        pairs = ((self.add_lead("Bo Ray", "bo@acme.com", "Acme"), self.deal), (self.lead, self.deal))
        self.approve(*pairs)
        self.apply()
        self.assertIn("Bo Ray", self.approve(*pairs)[1]["on_deal"])  # Bo's row is skipped now, with a yes in it
        self.apply("--convert-leads")
        self.assertEqual((self.code, len(self.roles())), (0, 2), self.out)

    def test_someone_our_row_put_elsewhere_or_that_was_undone_is_a_change_here(self):
        bo = self.add_contact("Bo Ray", "bo@acme.com")
        other = self.add_deal("Globex", self.org.add("Account", Name="Globex"))
        for deal in (other, self.deal):
            with self.subTest(same_deal=deal == self.deal):
                self.org.get("Contact", bo)["AccountId"] = self.org.get("Opportunity", deal)["AccountId"]
                self.approve((self.add_lead("Bo Ray", "bo@acme.com", "Acme"), deal), (self.lead, self.deal))
                self.apply()
                self.assertIn("1 written", self.out)
                if deal == self.deal:
                    self.assertEqual(self.run_cmd("undo", self.path("undo.jsonl"))[0], 0)
                role = self.attach(bo)
                self.refused("now on the deal: Bo Ray")
                del self.org.tables["OpportunityContactRole"][role]
                self.org.tables["OpportunityContactRole"].clear()

    def test_people_another_plan_put_on_the_deal_are_a_change(self):
        self.add_contact("Bo Ray", "bo@acme.com")
        bo = self.add_lead("Bo Ray", "bo@acme.com", "Acme")
        self.approve()
        os.rename(self.path("plan.csv"), self.path("first.csv"))
        self.approve((bo, self.deal))
        self.apply()
        self.assertEqual(self.code, 0, self.out)
        os.replace(self.path("first.csv"), self.path("plan.csv"))
        self.fake.writes.clear()
        self.refused("now on the deal: Bo Ray")

    def test_someone_the_plan_named_was_put_on_the_deal_since(self):
        twin = self.add_contact("Ann Lee", None)
        self.approve()
        self.attach(twin)
        self.refused("someone who may be this person")

    def test_a_yes_after_reading_about_the_other_person_counts(self):
        twin = self.add_contact("Ann Lee", None)
        self.attach(twin)
        self.attach(twin)
        self.assertIn(twin, self.approve()[0]["why"])
        self.apply("--convert-leads")
        self.assertEqual((self.code, len(self.roles())), (0, 3), self.out)

    def test_a_match_that_got_weaker(self):
        self.approve()
        self.org.get("Account", self.acct)["Website"] = None
        self.refused("matched by was 'email domain', now 'company name'")

    def test_a_lead_source_the_plan_did_not_mention(self):
        self.org.get("Opportunity", self.deal)["LeadSource"] = "Webinar"
        self.approve()
        self.org.get("Opportunity", self.deal)["LeadSource"] = None
        self.refused("lead source")

    def test_an_edited_deal_id_does_not_match_its_own_row(self):
        other = self.add_deal("Acme renewal", self.acct, Amount=48000.0)
        rows = self.approve(only=[self.deal])
        for r in rows:
            r["deal_id"] = other
        self.write_csv("plan.csv", rows)
        self.refused("Run plan again")

    def test_a_skipped_row_can_not_be_approved(self):
        self.org.get("Opportunity", self.deal).update(IsClosed=True)
        self.approve()
        self.org.get("Opportunity", self.deal).update(IsClosed=False)
        self.refused("skipped")

    def test_changes_made_by_our_own_earlier_rows_do_not_count(self):
        # The first conversion fills the lead source and adds a contact on the domain.
        self.org.get("Account", self.acct)["Website"] = None
        bo = self.add_lead("Bo Ray", "bo@acme.com", "Acme")
        self.approve((self.lead, self.deal), (bo, self.deal))
        self.apply("--convert-leads")
        self.assertEqual((self.code, len(self.roles())), (0, 2), self.out)

    def test_a_deal_name_the_spreadsheet_turned_into_a_date_can_be_typed_back(self):
        self.org.get("Opportunity", self.deal)["Name"] = "Mar 2026"
        self.add_contact("Ann", "ann@acme.com")
        rows = self.approve()
        self.write_csv("plan.csv", [{**rows[0], "deal_name": "Mar-26"}])
        self.refused("deal name was 'Mar-26', now 'Mar 2026'")
        self.write_csv("plan.csv", [{**rows[0], "deal_name": "Mar 2026"}])
        self.apply()
        self.assertEqual(self.code, 0, self.out)

    def test_blank_rows_from_a_spreadsheet_are_skipped(self):
        self.add_contact("Ann", "ann@acme.com")
        self.approve()
        with open(self.path("plan.csv"), "a", newline="", encoding="utf-8") as f:
            f.write("," * (len(fd.COLUMNS) - 1) + "\r\n,,,,\r\n , \r\n\r\n" + "," * 40 + "\r\n")
        self.apply()
        self.assertEqual((self.code, len(self.roles())), (0, 1), self.out)

    def test_a_row_that_was_cut_short_is_called_that(self):
        self.approve()
        with open(self.path("plan.csv"), "a", newline="", encoding="utf-8") as f:
            f.write("yes,proposed,attach\r\n")
        self.apply()
        self.assertEqual((self.code, self.fake.writes), (1, []))
        self.assertIn("line 3 is missing its org_id", self.out)

    def test_a_plan_saved_with_semicolons_works(self):
        self.org.get("Lead", self.lead)["Name"] = 'Lee; "Ann", Dr'
        rows = self.approve()
        with open(self.path("plan.csv"), "w", newline="", encoding="utf-8-sig") as f:
            w = csv.DictWriter(f, list(rows[0]), delimiter=";")
            w.writeheader()
            w.writerows(rows)
        self.apply("--convert-leads")
        self.assertEqual((self.code, len(self.roles())), (0, 1), self.out)

    def test_a_spreadsheet_that_rewrites_the_amount_is_fine(self):
        self.add_contact("Ann", "ann@acme.com")
        rows = self.approve()
        rows[0]["deal_amount"] = "48,000.00"
        self.write_csv("plan.csv", rows)
        self.apply()
        self.assertEqual(self.code, 0, self.out)

    def test_formula_guarded_text_is_not_a_change(self):
        self.org.get("Opportunity", self.deal)["Name"] = "=Acme"
        self.add_contact("Ann", "ann@acme.com")
        self.approve()
        self.apply()
        self.assertEqual(self.code, 0, self.out)

    def test_the_same_personal_address_turned_up_on_another_account(self):
        self.org.get("Lead", self.lead)["Email"] = "ann@gmail.com"
        self.approve()
        twin = self.org.add("Account", Name="Globex")
        self.add_contact("Ann", "ann@gmail.com", twin)
        self.refused("another account", twin)


class FailureTests(ApplyCase):
    def setUp(self):
        super().setUp()
        self.ann = self.add_contact("Ann Lee", "ann@acme.com")
        self.bo = self.add_contact("Bo Ray", "bo@acme.com")
        self.bo_lead = self.add_lead("Bo Ray", "bo@acme.com", "Acme")
        self.pairs = [(self.lead, self.deal), (self.bo_lead, self.deal)]

    def test_two_approved_deals_for_one_lead_means_neither(self):
        other = self.add_deal("Acme expansion", self.acct)
        self.approve()
        self.apply()
        self.assertEqual((self.code, self.fake.writes), (1, []))
        self.assertIn("2 deals approved", self.out)
        self.assertEqual(self.roles(other) + self.roles(), [])

    def test_one_bad_row_does_not_stop_the_next(self):
        self.approve(*self.pairs)
        self.fake.answer_next("POST", 400, [{"errorCode": "FIELD_CUSTOM_VALIDATION_EXCEPTION", "message": "Pick a role", "fields": []}])
        self.apply()
        self.assertEqual(self.code, 1)
        self.assertIn("Pick a role", self.out)
        self.assertEqual([r["ContactId"] for r in self.roles()], [self.bo])
        self.apply()
        self.assertEqual((self.code, len(self.roles())), (0, 2), "a rerun picks up the one that failed")

    def test_an_expired_token_stops_the_run_and_says_what_was_left(self):
        self.approve(*self.pairs)
        self.fake.answer_next("POST", 401, [{"errorCode": "INVALID_SESSION_ID", "message": ""}])
        self.apply()
        self.assertEqual((self.code, self.roles()), (1, []))
        self.assertIn("SF_ACCESS_TOKEN", self.out)
        self.assertIn("1 row was not tried", self.out)

    def test_the_summary_counts_every_kind(self):
        rows = self.approve(*self.pairs)
        self.write_csv("plan.csv", [{**r, "approve": "yes" if r["contact_id"] == self.bo else ""} for r in rows])
        self.apply()
        self.write_csv("plan.csv", rows)
        self.assertIn("1 written, 0 found, 0 not verified, 0 unknown, 1 already done, 0 waiting, 0 not done", self.apply())


class UndoRecordTests(ApplyCase):
    def setUp(self):
        super().setUp()
        self.ann = self.add_contact("Ann Lee", "ann@acme.com")

    def test_the_record_is_on_disk_before_the_write_and_finished_after(self):
        seen = []
        self.fake.on_write = lambda: seen.extend(self.log())
        self.approve()
        self.apply()
        self.assertEqual([(e["state"], e["deal"], e["contact"]) for e in seen], [("writing", self.deal, self.ann)])
        self.assertEqual([(e["state"], e["role"]) for e in self.log()[1:2]], [("done", self.roles()[0]["Id"])])
        self.assertTrue(self.log()[-1]["verified"])

    def test_the_record_is_forced_to_disk_before_salesforce_is_asked(self):
        order, real = [], os.fsync
        self.fake.on_write = lambda: order.append("write")

        def fsync(fd):
            order.append("disk")
            real(fd)
        self.approve()
        with mock.patch.object(os, "fsync", fsync):
            self.apply()
        self.assertEqual(order[order.index("write") - 1], "disk")
        self.assertEqual(order[order.index("write") + 1], "disk")

    def test_it_holds_ids_only_and_only_you_can_read_it(self):
        self.approve()
        self.apply()
        with open(self.path("undo.jsonl")) as f:
            text = f.read()
        for private in ("ann", "Lee", "acme", "Acme", self.org.token):
            self.assertNotIn(private, text)
        self.assertEqual(os.stat(self.path("undo.jsonl")).st_mode & 0o077, 0)

    def test_no_record_means_no_write(self):
        self.approve()
        self.apply("--undo-file", self.path("no/such/folder/undo.jsonl"))
        self.assertEqual((self.code, self.fake.writes), (1, []))

    def test_a_refused_write_is_recorded_as_not_written(self):
        self.approve()
        self.fake.answer_next("POST", 400, [{"errorCode": "UNABLE_TO_LOCK_ROW", "message": "busy", "fields": []}])
        self.apply()
        self.assertEqual(self.log()[-1]["state"], "not written")

    def test_a_record_from_another_org_is_not_mixed_in(self):
        with open(self.path("undo.jsonl"), "w") as f:
            f.write(json.dumps({"id": "x", "state": "done", "org": "00D000000000001EAA", "action": "attach",
                                "lead": self.lead, "deal": self.deal}) + "\n")
        self.approve()
        self.assertIn("another", self.apply())
        self.assertEqual((self.code, self.fake.writes), (1, []))

    def test_two_runs_at_once_are_refused(self):
        self.approve()
        held = fd.UndoLog(self.path("undo.jsonl"), self.org.id)
        self.assertIn("already running", self.apply())
        self.assertEqual((self.code, self.fake.writes), (1, []))
        held.close()
        self.apply()
        self.assertEqual(self.code, 0, self.out)


class DiskTests(ApplyCase):
    """A save that fails is not a file that couldn't be read."""

    def setUp(self):
        super().setUp()
        self.add_contact("Ann Lee", "ann@acme.com")
        self.approve()

    def full_disk_on_save(self, n):
        real, calls = os.fsync, []

        def fsync(fd):
            calls.append(fd)
            if len(calls) == n:
                raise OSError(errno.ENOSPC, "No space left on device")
            real(fd)
        with mock.patch.object(os, "fsync", fsync):
            self.apply()
        self.assertEqual(self.code, 1)
        self.assertNotIn("Couldn't read", self.out)
        self.assertIn("Couldn't save", self.out)
        self.assertIn("undo.jsonl", self.out)
        self.assertIn("No space left", self.out)

    def test_after_the_row_was_checked_it_does_not_say_not_done(self):
        self.full_disk_on_save(5)
        self.assertEqual(len(self.roles()), 1)
        self.assertNotIn("NOT DONE", self.out)
        self.assertIn("WRITTEN BUT NOT VERIFIED", self.out)

    def test_before_the_write(self):
        self.full_disk_on_save(2)  # the first is the folder of the new file
        self.assertEqual(self.fake.writes, [])

    def test_after_the_write_it_says_which_one_and_the_next_run_recovers(self):
        self.full_disk_on_save(3)
        self.assertEqual(len(self.roles()), 1)
        self.assertIn("Run the same command again", self.out)
        self.apply()
        self.assertEqual((self.code, self.fake.writes, len(self.roles())), (0, [], 1), self.out)


class ReadBackTests(ApplyCase):
    """Written is not the same as right: each row is read again before it is called verified."""

    def setUp(self):
        super().setUp()
        self.owner = self.org.new_id("User")
        self.org.get("Opportunity", self.deal)["OwnerId"] = self.owner
        self.add_contact("Ann Lee", "ann@acme.com")
        self.approve()

    def not_verified(self, *words):
        self.apply()
        self.assertEqual(self.code, 1)
        self.assertIn("WRITTEN BUT NOT VERIFIED", self.out)
        self.assertIn("1 not verified", self.out)
        for w in words:
            self.assertIn(w, self.out)
        self.assertNotIn(True, [e.get("verified") for e in self.log()])

    def test_owner_stage_and_amount_are_left_alone(self):
        before = dict(self.org.get("Opportunity", self.deal))
        self.apply()
        self.assertEqual(self.org.get("Opportunity", self.deal), before)

    def test_automation_that_moves_the_deal_is_reported(self):
        for field, value, said in (("StageName", "Negotiation", "stage"), ("Amount", 1.0, "amount"),
                                   ("OwnerId", self.org.new_id("User"), "owner")):
            with self.subTest(field=field):
                self.org.tables["OpportunityContactRole"].clear()
                deal = self.org.get("Opportunity", self.deal)
                old = deal[field]
                self.fake.on_write = lambda: deal.update({field: value})
                self.not_verified(f"the deal's {said} changed")
                self.fake.on_write = lambda: None
                deal[field] = old
                os.unlink(self.path("undo.jsonl"))

    def test_a_contact_role_removed_by_automation_is_reported(self):
        real = self.fake.rest

        def rest(method, path, body):
            out = real(method, path, body)
            if method == "POST":
                self.org.tables["OpportunityContactRole"].clear()
            return out
        self.fake.rest = rest
        self.not_verified("does not show on the deal")

    def test_someone_with_the_same_name_added_at_the_same_moment_is_reported(self):
        def someone_else(name):
            self.fake.on_write = lambda: None
            self.new = self.add_contact(name, "x@gmail.com")
            self.attach(self.new)
        for contact, added in (("Ann Lee", "ANN LEE"), ("Bo Diaz", "Ann Lee"), ("Bo Diaz", "Bo Diaz"), (None, "Ann Lee")):
            with self.subTest(contact=contact, added=added):
                for kind in ("Contact", "OpportunityContactRole"):
                    self.org.tables[kind].clear()
                if contact:
                    self.add_contact(contact, "ann@acme.com")
                self.attach(self.add_contact("Zed", None))
                self.approve()
                self.fake.on_write = lambda added=added: someone_else(added)
                self.apply("--convert-leads")
                self.assertEqual(self.code, 1, self.out)
                self.assertIn(f"WRITTEN BUT NOT VERIFIED: {added} ({self.new}, x@gmail.com) was added to the deal at the same moment",
                              self.out)
                os.unlink(self.path("undo.jsonl"))
                self.org.get("Lead", self.lead).update(IsConverted=False, ConvertedContactId=None, ConvertedOpportunityId=None)

    def test_someone_the_plan_listed_or_with_another_name_is_not_reported(self):
        self.attach(self.add_contact("Ann Lee", "old@gmail.com"))
        self.approve()

        def someone_else():
            self.fake.on_write = lambda: None
            self.attach(self.add_contact("Cy Hart", None))
        self.fake.on_write = someone_else
        self.apply()
        self.assertEqual(self.code, 0, self.out)

    def test_a_deal_that_goes_out_of_sight_is_not_called_changed(self):
        self.fake.on_write = lambda: self.org.hide(self.deal, self.org.user_id)
        self.not_verified("The deal was deleted, or you can't see it")
        for wrong in ("changed", "does not show"):
            self.assertNotIn(wrong, self.out)

    def test_a_write_that_never_showed_is_not_made_again(self):
        self.org.hidden.add("OpportunityContactRole")
        self.not_verified("does not show on the deal", "they may already have been on it")
        self.apply()
        self.assertEqual((self.code, self.fake.writes), (1, []))
        self.assertIn("An earlier run added this person", self.out)
        self.assertIn(self.roles()[0]["Id"], self.out)

    def test_someone_taken_off_the_deal_later_can_be_added_again(self):
        self.apply()
        self.org.tables["OpportunityContactRole"].clear()
        self.apply()
        self.assertEqual((self.code, len(self.roles())), (0, 1), self.out)

    def test_another_run_that_added_the_same_person_at_the_same_moment(self):
        ann = self.org.all("Contact")[0]["Id"]
        self.fake.on_write = lambda: self.org.add("OpportunityContactRole", OpportunityId=self.deal, ContactId=ann, Role="Buyer")
        self.not_verified("on the deal 2 times", f"{self.fake.url}/{self.deal}", *[r["Id"] for r in self.roles()])
        done = next(e for e in self.log() if e.get("state") == "done")
        self.assertEqual(done["role"], self.roles()[-1]["Id"], "the record must name the role this run made")
        self.assertEqual([e["role_name"] for e in self.log() if "role_name" in e], [None], "and not the other one's role name")

    def test_another_run_that_converted_the_same_person_at_the_same_moment(self):
        self.org.tables["Contact"].clear()
        self.approve()

        def other_run():
            self.attach(self.add_contact("Ann Lee", "Ann@acme.com"))
        self.fake.on_write = other_run
        self.apply("--convert-leads")
        self.assertEqual(self.code, 1)
        self.assertIn("on the deal 2 times", self.out)

    def test_a_read_that_fails_after_the_write_keeps_the_record(self):
        self.fake.on_write = lambda: self.fake.answer_next("GET", 403, [{"errorCode": "REQUEST_LIMIT_EXCEEDED", "message": ""}])
        self.not_verified("request limit")
        self.assertIn("done", [e.get("state") for e in self.log()])


class OutputTests(ApplyCase):
    def test_a_name_the_terminal_can_not_show_does_not_stop_the_run(self):
        self.org.get("Lead", self.lead)["Name"] = "\u6797"
        bo = self.add_lead("Bo Ray", "bo@acme.com", "Acme")
        self.approve((self.lead, self.deal), (bo, self.deal))
        got = subprocess.run([sys.executable, fd.__file__, "apply", self.path("plan.csv"), "--convert-leads"], capture_output=True,
                             env={**os.environ, "PYTHONIOENCODING": "cp1252", "PYTHONUTF8": "0"}, timeout=30)
        self.assertEqual((got.returncode, got.stderr), (0, b""))
        self.assertIn(b"2 written", got.stdout)
        self.assertEqual(len(self.roles()), 2)


class Crash(BaseException):
    """The program dying on the spot: nothing in fix_deals catches this."""


class CrashTests(ApplyCase):
    def setUp(self):
        super().setUp()
        self.ann = self.add_contact("Ann Lee", "ann@acme.com")

    def die_in(self, owner, name, *flags):
        """Run apply and die on entering this function."""
        with mock.patch.object(owner, name, side_effect=Crash):
            with self.assertRaises(Crash):
                self.apply(*flags)

    def last_state(self):
        return {e["id"]: e["state"] for e in self.log() if "state" in e}

    def die_after_the_write(self, *flags):
        real = fd.UndoLog.write

        def write(log, eid, **fields):
            if fields.get("state") == "done":
                raise Crash
            return real(log, eid, **fields)
        with mock.patch.object(fd.UndoLog, "write", write):
            with self.assertRaises(Crash):
                self.apply(*flags)

    def test_dying_between_the_write_and_the_record_never_attaches_twice(self):
        self.approve()
        self.die_after_the_write()
        self.assertEqual(list(self.last_state().values()), ["writing"])
        self.apply()
        self.assertEqual((self.code, self.fake.writes, len(self.roles())), (0, [], 1))
        self.assertEqual(list(self.last_state().values()), ["done"])
        self.assertIn(self.roles()[0]["Id"], [e.get("role") for e in self.log()])
        self.assertIn("earlier run", self.out)

    def test_dying_before_the_write_is_picked_up_again(self):
        self.approve()
        self.die_in(fd.Salesforce, "attach")
        self.much_later()
        self.apply()
        self.assertEqual((self.code, len(self.roles())), (0, 1))
        self.assertEqual(sorted(self.last_state().values()), ["done", "not written"])

    def test_someone_elses_work_after_a_crash_is_not_claimed(self):
        self.approve()
        self.die_in(fd.Salesforce, "attach")
        self.org.add("OpportunityContactRole", OpportunityId=self.deal, ContactId=self.ann, CreatedById=self.org.new_id("User"))
        self.much_later()
        self.apply()
        self.assertEqual((self.fake.writes, list(self.last_state().values())), ([], ["not written"]))

    def test_dying_after_a_conversion(self):
        self.org.tables["Contact"].clear()
        self.approve()
        self.die_after_the_write("--convert-leads")
        self.apply("--convert-leads")
        self.assertEqual((self.code, self.fake.writes, len(self.roles())), (0, [], 1))
        self.assertEqual(list(self.last_state().values()), ["done"])

    def test_a_lead_someone_converted_elsewhere_after_a_crash_is_not_claimed(self):
        self.org.tables["Contact"].clear()
        self.approve()
        self.die_in(fd.Salesforce, "convert", "--convert-leads")
        self.org.get("Lead", self.lead).update(IsConverted=True, ConvertedOpportunityId=self.org.new_id("Opportunity"))
        self.much_later()
        self.apply("--convert-leads")
        self.assertEqual((self.fake.writes, list(self.last_state().values())), ([], ["not written"]))

    def test_a_line_cut_short_by_the_crash(self):
        self.approve()
        self.die_after_the_write()
        with open(self.path("undo.jsonl"), "a") as f:
            f.write('{"id": "' + self.log()[0]["id"] + '", "sta')
        self.apply()
        self.assertEqual((self.code, self.fake.writes, len(self.roles())), (0, [], 1), self.out)
        self.apply()
        self.assertEqual(self.code, 0, self.out)

    def test_no_answer_but_the_write_landed(self):
        self.approve()
        self.fake.drop_next("POST")
        self.apply()
        self.assertEqual((self.code, len(self.fake.writes), len(self.roles())), (0, 1, 1), self.out)
        self.assertEqual(list(self.last_state().values()), ["done"])

    def test_a_write_found_by_looking_is_counted_as_found_not_as_verified(self):
        self.approve()
        self.fake.drop_next("POST")
        self.assertIn("1 found", self.apply())
        self.assertIn("0 written", self.out)
        self.assertIn("undo will leave it to you", self.out)
        self.assertNotIn(True, [e.get("verified") for e in self.log()])

    def test_the_next_run_says_what_it_found(self):
        self.approve()
        self.die_after_the_write()
        self.assertIn("1 found in Salesforce, 0 not written", self.apply())

    def test_every_person_put_on_a_deal_has_one_done_line(self):
        bo = self.add_lead("Bo Ray", "bo@acme.com", "Acme")
        self.add_contact("Bo Ray", "bo@acme.com")
        self.approve((self.lead, self.deal), (bo, self.deal))
        self.die_after_the_write()
        self.apply()
        self.apply()
        with open(self.path("undo.jsonl")) as f:
            self.assertEqual((f.read().count('"state": "done"'), len(self.roles())), (2, 2))

    def test_no_answer_and_nothing_landed(self):
        self.approve()
        self.fake.answer_next("POST", 503, "<html>busy</html>")
        self.apply()
        self.assertEqual((self.code, self.roles()), (1, []))
        self.assertIn("Wait a few minutes", self.out)
        self.assertEqual(list(self.last_state().values()), ["writing"], "it could still land late")
        self.much_later()
        self.apply()
        self.assertEqual((self.code, len(self.roles())), (0, 1))

    def test_no_answer_and_no_way_to_check(self):
        self.approve()
        self.fake.drop_next("POST")
        self.fake.on_write = lambda: self.fake.answer_next("GET", 503, "busy")
        self.apply()
        self.assertEqual(self.code, 1)
        self.assertIn("UNKNOWN", self.out)
        self.fake.on_write = lambda: None
        self.apply()
        self.assertEqual((self.code, self.fake.writes, len(self.roles())), (0, [], 1))

    def test_a_conversion_with_no_answer(self):
        self.org.tables["Contact"].clear()
        self.approve()
        self.fake.drop_next("convertLead")
        self.apply("--convert-leads")
        self.assertEqual((self.code, len(self.fake.writes), len(self.roles())), (0, 1, 1), self.out)

    def test_ctrl_c_is_one_plain_line(self):
        self.approve()
        with mock.patch.object(fd.Salesforce, "attach", side_effect=KeyboardInterrupt):
            self.apply()
        self.assertEqual(self.code, 130)
        self.assertIn("Run the same command again", self.out)


def rest_error(code="UNKNOWN_EXCEPTION"):
    return [{"errorCode": code, "message": "oops", "fields": []}]


def soap_fault(code="UNKNOWN_EXCEPTION"):
    return ('<e:Envelope xmlns:e="http://schemas.xmlsoap.org/soap/envelope/"><e:Body><e:Fault>'
            f"<faultcode>sf:{code}</faultcode><faultstring>{code}: oops</faultstring></e:Fault></e:Body></e:Envelope>")


class UnknownWriteTests(ApplyCase):
    """A write with no clear answer can still land later, so nothing more may be written until that is settled."""

    def setUp(self):
        super().setUp()
        self.ann = self.add_contact("Ann Lee", "ann@acme.com")
        self.bo = self.add_contact("Bo Ray", "bo@acme.com")
        self.bo_lead = self.add_lead("Bo Ray", "bo@acme.com", "Acme")

    def test_the_run_stops_and_names_the_row(self):
        self.approve((self.lead, self.deal), (self.bo_lead, self.deal))
        self.fake.hold_next("POST")
        self.apply()
        self.assertEqual((self.code, self.roles()), (1, []))
        for words in (f"Ann Lee, as contact Ann Lee ({self.ann}) -> Acme renewal: UNKNOWN", "Wait a few minutes", "1 row was not tried", "1 unknown"):
            self.assertIn(words, self.out)

    def refused_every_time(self):
        self.approve((self.lead, self.deal), (self.bo_lead, self.deal))
        self.fake.answer_next("POST", 500, [{"errorCode": "UNKNOWN_EXCEPTION", "message": "no luck", "fields": []}])
        self.apply()
        self.assertIn("UNKNOWN", self.out)

    def test_the_message_is_made_of_whole_sentences(self):
        self.refused_every_time()
        self.assertIn("no luck. The write may", self.out)

    def test_a_row_that_keeps_failing_can_be_left_out(self):
        self.refused_every_time()
        self.assertIn("If the same row fails again, clear its yes and carry on with the others", self.out)
        rows = self.read_csv("plan.csv")
        self.write_csv("plan.csv", [{**r, "approve": "yes" if r["lead_id"] == self.bo_lead else ""} for r in rows])
        self.much_later()
        self.apply()
        self.assertEqual((self.code, [r["ContactId"] for r in self.roles()]), (0, [self.bo]), self.out)

    def test_the_message_names_the_undo_record_to_keep_using(self):
        # A plan moved or made again in another folder starts a new undo record, which knows nothing of the wait.
        self.approve()
        self.fake.hold_next("POST")
        here = os.getcwd()
        os.chdir(self.dir)
        self.addCleanup(os.chdir, here)
        full = os.path.join(os.getcwd(), "undo.jsonl")
        for _ in range(2):  # the run it happens in, and the next one
            self.code, self.out = self.run_cmd("apply", "plan.csv")
            self.assertEqual(self.code, 1)
            self.assertIn("Keep using this undo record", self.out)
            self.assertIn(f'--undo-file "{full}"', self.out)
        os.makedirs("other")
        os.rename("plan.csv", "other/plan.csv")
        self.code, self.out = self.run_cmd("apply", "other/plan.csv", "--undo-file", full)
        self.assertIn("UNKNOWN", self.out)
        self.assertEqual(self.roles(), [])

    def test_running_again_too_soon_writes_nothing(self):
        self.approve((self.lead, self.deal), (self.bo_lead, self.deal))
        self.fake.hold_next("POST")
        self.apply()
        self.apply()
        self.assertEqual((self.code, self.fake.writes), (1, []))
        self.assertIn("may still finish", self.out)
        self.fake.land()
        self.apply()
        self.assertEqual((self.code, len(self.roles())), (0, 2), self.out)

    def test_after_a_few_minutes_it_is_written_again(self):
        self.approve()
        self.fake.answer_next("POST", 503, "busy")
        self.apply()
        self.much_later()
        self.apply()
        self.assertEqual((self.code, len(self.roles())), (0, 1), self.out)
        self.assertEqual([e["state"] for e in self.log() if "state" in e], ["writing", "not written", "writing", "done"])

    def lost_and_never_landed(self):
        self.approve((self.lead, self.deal), (self.bo_lead, self.deal))
        self.fake.answer_next("POST", 503, "busy")
        self.apply()
        self.much_later()

    def test_another_users_unfinished_write_is_left_alone(self):
        self.lost_and_never_landed()
        first, self.org.user_id = self.org.user_id, self.org.new_id("User")
        before = self.log()
        self.apply()
        self.assertEqual((self.code, self.fake.writes, self.log()), (1, [], before))
        for words in ("another Salesforce user", first, "Or look at", "a new name"):
            self.assertIn(words, self.out)
        self.assertNotIn("Keep using this undo record", self.out)
        self.org.user_id = first
        self.apply()
        self.assertEqual((self.code, len(self.roles())), (0, 2), self.out)

    def test_someone_who_can_not_see_contact_roles_can_not_settle_it(self):
        self.lost_and_never_landed()
        self.attach(self.ann)
        self.org.hidden.add("OpportunityContactRole")
        before = self.log()
        self.apply()
        self.assertEqual((self.code, self.fake.writes, self.log()), (1, [], before))
        self.assertIn("can't see any contact roles, or your org has none yet", self.out)
        self.assertNotIn("Keep using this undo record", self.out)
        self.org.hidden.clear()
        self.apply()
        self.assertEqual(len([r for r in self.roles() if r["ContactId"] == self.ann]), 1)

    def test_the_message_gives_one_way_out(self):
        self.approve()
        self.fake.hold_next("POST")
        self.apply()
        self.apply()
        self.assertIn("Keep using this undo record", self.out)
        self.assertNotIn("a new name", self.out)
        # Someone else must not start a new undo record while the write can still land.
        self.org.user_id = self.org.new_id("User")
        self.apply()
        self.assertRegex(self.out, r"Or wait until \d\d:\d\d and then look at")
        self.assertNotIn("Keep using this undo record", self.out)

    def test_the_wait_is_as_long_as_salesforce_can_take(self):
        self.approve()
        self.fake.answer_next("POST", 503, "busy")
        self.apply()
        entry = self.log()[0]
        for minutes, unknown in ((9, True), (11, False)):
            sent = dt.datetime.now(dt.timezone.utc) - dt.timedelta(minutes=minutes)
            with open(self.path("undo.jsonl"), "w") as f:
                f.write(json.dumps({**entry, "at": sent.isoformat(timespec="seconds")}) + "\n")
            self.apply()
            self.assertEqual("UNKNOWN" in self.out, unknown, self.out)

    def stays_open(self, hidden, *words):
        first, before = self.org.user_id, self.log()
        self.much_later()
        self.org.hide(hidden, first)
        self.apply("--convert-leads")
        self.assertEqual((self.code, self.fake.writes, self.log()), (1, [], before), self.out)
        for w in ("deleted, or you can't see it", "Run it again as a user who can", "a new name", *words):
            self.assertIn(w, self.out)
        self.assertNotIn("Keep using this undo record", self.out)
        self.org.hidden.clear()
        self.apply("--convert-leads")
        self.assertEqual((self.code, self.fake.writes, len(self.roles())), (0, [], 1), self.out)

    def test_an_attach_on_a_deal_that_is_hidden_now_can_not_be_settled(self):
        self.approve()
        self.fake.hold_next("POST")
        self.apply()
        self.fake.land()
        self.stays_open(self.deal, "The deal was deleted")

    def test_a_conversion_of_a_lead_that_is_hidden_now_can_not_be_settled(self):
        self.org.tables["Contact"].clear()
        self.approve()
        self.fake.hold_next("convertLead")
        self.apply("--convert-leads")
        self.fake.land()
        self.stays_open(self.lead, "The lead was deleted")

    def test_a_late_conversion_never_makes_a_second_contact(self):
        self.org.tables["Contact"].clear()
        self.approve()
        self.fake.hold_next("convertLead")
        self.apply("--convert-leads")
        self.apply("--convert-leads")
        self.fake.land()
        self.apply("--convert-leads")
        self.assertEqual((self.code, len(self.org.all("Contact")), len(self.roles())), (0, 1, 1), self.out)


class SamePersonTwiceTests(ApplyCase):
    """Two approved rows for one person on one deal: only the first is done, whatever the first one's answer was."""

    def refused_second(self, *flags):
        self.approve((self.lead, self.deal), (self.twin, self.deal))
        self.apply(*flags)
        self.assertEqual((self.code, len(self.fake.writes), len(self.roles())), (1, 1, 1), self.out)
        self.assertIn("same person as a row above", self.out)
        self.assertIn("Clear the yes", self.out)

    def test_two_leads_with_one_email(self):
        self.twin = self.add_lead("Annie Lee", "ANN@acme.com ", "Acme")
        self.refused_second("--convert-leads")
        self.assertFalse(self.org.get("Lead", self.twin)["IsConverted"])

    def test_two_leads_for_one_contact(self):
        self.add_contact("Ann Lee", "ann@acme.com")
        self.twin = self.add_lead("Ann Lee", "ann@acme.com", "Acme")
        self.refused_second()


class ErrorAfterTheWriteTests(ApplyCase):
    """An error answer doesn't prove nothing was written. Only a refusal we know to be clean does."""

    def test_an_attach_that_landed_behind_a_server_error(self):
        self.add_contact("Ann Lee", "ann@acme.com")
        for status, body in ((500, rest_error()), (503, rest_error("SERVER_UNAVAILABLE")), (408, rest_error()), (502, "<html>"),
                             (404, "<html>")):
            with self.subTest(status=status):
                self.org.tables["OpportunityContactRole"].clear()
                self.approve()
                self.fake.break_after("POST", status, body)
                self.apply()
                self.assertNotIn("not written", [e.get("state") for e in self.log()])
                self.assertIn(self.roles()[0]["Id"], [e.get("role") for e in self.log()])

    def test_a_write_that_landed_behind_an_answer_that_was_cut_off(self):
        self.add_contact("Ann Lee", "ann@acme.com")
        for status in (201, 400, 500):
            with self.subTest(status=status):
                self.org.tables["OpportunityContactRole"].clear()
                self.approve()
                self.fake.break_after("POST", status, "[{", cut=True)
                self.apply()
                self.assertIn("1 found", self.out)
                self.assertIn(self.roles()[0]["Id"], [e.get("role") for e in self.log()])

    def test_a_conversion_that_landed_behind_a_fault(self):
        self.approve()
        self.fake.break_after("convertLead", 500, soap_fault())
        self.apply("--convert-leads")
        contact = self.org.get("Lead", self.lead)["ConvertedContactId"]
        self.assertIn(contact, [e.get("contact") for e in self.log()])
        self.assertNotIn("not written", [e.get("state") for e in self.log()])

    def test_a_clean_refusal_is_still_recorded_as_not_written(self):
        self.approve()
        self.fake.answer_next("convertLead", 500, soap_fault("INVALID_SESSION_ID"))
        self.apply("--convert-leads")
        self.assertEqual([e["state"] for e in self.log()], ["writing", "not written"])


if __name__ == "__main__":
    unittest.main()
