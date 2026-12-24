import errno
import json
import os
import unittest
from unittest import mock

import fix_deals as fd
from test_fix_apply import ApplyCase, Crash


class UndoCase(ApplyCase):
    def setUp(self):
        super().setUp()
        self.ann = self.add_contact("Ann Lee", "ann@acme.com")
        self.theirs = self.attach(self.add_contact("Cy", "cy@acme.com"))

    def undo(self, name="undo.jsonl"):
        self.fake.writes.clear()
        self.code, self.out = self.run_cmd("undo", self.path(name))
        return self.out

    def made(self):
        """The contact role apply made, or None."""
        return next((r for r in self.roles() if r["ContactId"] == self.ann), None)

    def applied(self):
        self.approve()
        self.apply()
        self.assertIsNotNone(self.made(), self.out)


class UndoTests(UndoCase):
    def test_removes_what_apply_added_and_nothing_else(self):
        self.applied()
        self.undo()
        self.assertEqual((self.code, [r["Id"] for r in self.roles()]), (0, [self.theirs]), self.out)
        self.assertIn("1 removed", self.out)

    def test_it_names_the_contact_that_was_taken_off(self):
        self.org.get("Contact", self.ann)["Name"] = "Bo\x1b[2J Diaz"
        self.applied()
        self.undo()
        self.assertIn(f"contact Bo[2J Diaz ({self.ann}) on deal {self.deal}: removed", self.out)

    def test_a_contact_that_can_not_be_looked_up_is_still_taken_off(self):
        self.applied()
        self.org.hide(self.ann, self.org.user_id)
        self.undo()
        self.assertEqual((self.code, self.made()), (0, None), self.out)
        self.assertIn(f"contact {self.ann} on deal {self.deal}: removed", self.out)
        self.org.hidden.clear()
        self.apply()
        real = fd.Salesforce.find

        def find(sf, kind, *rest, **kw):
            if kind == "Contact":
                raise fd.Problem("Salesforce couldn't answer (HTTP 503). Try again later.")
            return real(sf, kind, *rest, **kw)
        with mock.patch.object(fd.Salesforce, "find", find):
            self.undo()
        self.assertEqual((self.code, self.made()), (0, None), self.out)

    def test_a_second_undo_does_nothing(self):
        self.applied()
        self.undo()
        self.undo()
        self.assertEqual((self.code, self.fake.writes), (0, []))
        self.assertIn("Nothing left to undo", self.out)

    def test_a_role_someone_has_filled_in_since_is_left_alone(self):
        self.applied()
        for change in ({"Role": "Decision Maker"}, {"IsPrimary": True}, {"ContactId": self.org.add("Contact", Name="Di")}):
            with self.subTest(change=change):
                role = next(r for r in self.roles() if r["Id"] != self.theirs)
                old = dict(role)
                role.update(change)
                self.undo()
                self.assertEqual((self.code, self.fake.writes), (1, []))
                self.assertIn("changed since", self.out)
                role.update(old)

    def test_a_role_automation_filled_in_at_once_can_still_be_undone(self):
        real = self.fake.add_role
        self.fake.add_role = lambda values: real({**values, "Role": "Other", "IsPrimary": True})
        self.applied()
        self.undo()
        self.assertEqual((self.code, len(self.roles())), (0, 1), self.out)

    def test_already_removed_by_hand(self):
        self.applied()
        del self.org.tables["OpportunityContactRole"][self.made()["Id"]]
        self.undo()
        self.assertEqual((self.code, self.fake.writes), (0, []))
        self.assertIn("already gone", self.out)

    def test_conversions_are_listed_as_final(self):
        bo = self.add_lead("Bo", "bo@acme.com", "Acme")
        self.approve((self.lead, self.deal), (bo, self.deal))
        self.apply("--convert-leads")
        self.undo()
        self.assertIn(f"lead {bo}", self.out)
        self.assertIn("can't be undone", self.out)
        self.assertTrue(self.org.get("Lead", bo)["IsConverted"])
        self.assertEqual((self.code, self.made()), (0, None))

    def die_before_the_record_is_finished(self):
        self.approve()
        real = fd.UndoLog.write

        def write(log, eid, **fields):
            if fields.get("state") == "done":
                raise Crash
            return real(log, eid, **fields)
        with mock.patch.object(fd.UndoLog, "write", write), self.assertRaises(Crash):
            self.apply()

    def left_for_a_person(self):
        self.undo()
        self.assertEqual((self.code, self.fake.writes), (1, []), self.out)
        for words in ("LEFT FOR YOU", self.made()["Id"], f"{self.fake.url}/{self.deal}", "1 left for you"):
            self.assertIn(words, self.out)

    def test_a_role_salesforce_never_confirmed_is_left_for_a_person(self):
        self.die_before_the_record_is_finished()
        self.left_for_a_person()
        self.left_for_a_person()  # it stays on the list until someone deals with it
        del self.org.tables["OpportunityContactRole"][self.made()["Id"]]
        self.undo()
        self.assertEqual(self.code, 0, self.out)
        self.assertIn("already gone", self.out)

    def test_a_role_added_by_hand_after_a_lost_write_is_never_deleted(self):
        self.approve()
        self.fake.answer_next("POST", 503, "busy")  # nothing was written
        self.apply()
        self.org.add("OpportunityContactRole", OpportunityId=self.deal, ContactId=self.ann)  # the same user, by hand
        self.left_for_a_person()

    def test_nor_after_another_apply_has_counted_it_as_done(self):
        self.approve()
        self.fake.answer_next("POST", 503, "busy")
        self.apply()
        self.org.add("OpportunityContactRole", OpportunityId=self.deal, ContactId=self.ann, Role="Economic Buyer", IsPrimary=True)
        self.assertIn("already done", self.apply())
        self.left_for_a_person()

    def test_another_users_unfinished_write_is_left_and_the_rest_is_undone(self):
        self.applied()
        bo = self.add_contact("Bo", "bo@acme.com")
        self.approve((self.add_lead("Bo", "bo@acme.com", "Acme"), self.deal))
        self.fake.hold_next("POST")
        self.apply()
        self.fake.land()
        self.org.user_id = self.org.new_id("User")
        self.undo()
        self.assertEqual((self.code, {r["ContactId"] for r in self.roles()} & {self.ann, bo}), (1, {bo}), self.out)
        self.assertIn("another Salesforce user", self.out)

    def test_a_dropped_answer_leaves_the_role_for_a_person_too(self):
        self.approve()
        self.fake.drop_next("POST")
        self.apply()
        self.left_for_a_person()

    def test_one_failure_does_not_stop_the_rest_and_can_be_tried_again(self):
        bo = self.add_contact("Bo", "bo@acme.com")
        bo_lead = self.add_lead("Bo", "bo@acme.com", "Acme")
        self.approve((self.lead, self.deal), (bo_lead, self.deal))
        self.apply()
        self.fake.answer_next("DELETE", 403, [{"errorCode": "INSUFFICIENT_ACCESS_OR_READONLY", "message": "no"}])
        self.undo()
        self.assertEqual((self.code, len(self.roles())), (1, 2))
        self.undo()
        self.assertEqual((self.code, [r["Id"] for r in self.roles()]), (0, [self.theirs]))
        self.assertIsNotNone(bo)

    def test_no_answer_to_the_delete_is_checked(self):
        self.applied()
        self.fake.drop_next("DELETE")
        self.undo()
        self.assertEqual((self.code, self.made()), (0, None), self.out)

    def test_undo_then_apply_works_again(self):
        self.applied()
        self.undo()
        self.apply()
        self.assertEqual((self.code, len(self.roles())), (0, 2))
        self.undo()
        self.assertEqual((self.code, len(self.roles())), (0, 1))


class DiskTests(UndoCase):
    def test_a_removal_that_could_not_be_saved_is_called_that(self):
        self.applied()
        with mock.patch.object(os, "fsync", side_effect=OSError(errno.ENOSPC, "No space left on device")):
            self.undo()
        self.assertEqual((self.code, self.made()), (1, None))
        self.assertNotIn("NOT DONE", self.out)
        self.assertIn("Removed, but that couldn't be saved. Run undo again.", self.out)
        self.assertIn("No space left", self.out)
        self.assertIn("1 removed", self.out)
        self.undo()
        self.assertEqual(self.code, 0, self.out)

    def test_it_stops_there_and_the_next_run_does_the_rest(self):
        bo = self.add_contact("Bo", "bo@acme.com")
        self.approve((self.lead, self.deal), (self.add_lead("Bo", "bo@acme.com", "Acme"), self.deal))
        self.apply()
        self.assertEqual(self.code, 0, self.out)
        with mock.patch.object(os, "fsync", side_effect=OSError(errno.ENOSPC, "No space left on device")):
            self.undo()
        self.assertEqual((self.code, len(self.fake.writes)), (1, 1), self.out)
        self.undo()
        self.assertEqual((self.code, {r["ContactId"] for r in self.roles()} & {self.ann, bo}), (0, set()), self.out)

    def test_one_that_was_already_gone_is_not_called_removed(self):
        self.applied()
        del self.org.tables["OpportunityContactRole"][self.made()["Id"]]
        with mock.patch.object(os, "fsync", side_effect=OSError(errno.ENOSPC, "No space left on device")):
            self.undo()
        self.assertEqual(self.code, 1)
        self.assertIn("Already gone, but that couldn't be saved. Run undo again.", self.out)


class CanNotSeeTests(UndoCase):
    """An empty answer means the role is gone only if this user can read the deal it was on."""

    def left_open(self, *words):
        self.undo()
        self.assertEqual((self.code, self.fake.writes), (1, []), self.out)
        self.assertNotIn("already gone:", self.out)
        self.assertIn("0 already gone", self.out)
        self.assertNotIn("undone", [e.get("state") for e in self.log()])
        for w in words:
            self.assertIn(w, self.out)

    def then_removed_by_someone_who_can(self):
        self.undo()
        self.assertEqual((self.code, self.made()), (0, None), self.out)

    def test_the_deal_is_hidden(self):
        self.applied()
        first = self.org.user_id
        for user in (first, self.org.new_id("User")):
            with self.subTest(same_user=user == first):
                self.org.user_id = user
                self.org.hide(self.deal, user)
                self.left_open("deleted, or you can't see it", "Run undo again as someone who can", "If the deal was deleted")
        self.org.hidden.clear()
        self.then_removed_by_someone_who_can()

    def test_every_contact_role_is_hidden(self):
        self.applied()
        self.org.hidden.add("OpportunityContactRole")
        self.left_open("can't see any contact roles", f"{self.fake.url}/{self.deal}")
        self.org.hidden.clear()
        self.then_removed_by_someone_who_can()

    def test_a_deleted_deal_looks_the_same(self):
        self.applied()
        del self.org.tables["Opportunity"][self.deal]
        self.org.tables["OpportunityContactRole"].pop(self.made()["Id"])
        self.left_open("deleted, or you can't see it", "nothing left to undo")

    def test_the_deal_goes_out_of_sight_while_the_delete_gets_no_answer(self):
        self.applied()
        self.fake.on_write = lambda: self.org.hide(self.deal, self.org.user_id)
        self.fake.drop_next("DELETE")
        self.undo()
        self.assertEqual((self.code, len(self.fake.writes)), (1, 1), self.out)
        self.assertNotIn("undone", [e.get("state") for e in self.log()])

    def test_the_last_contact_role_in_the_org_can_be_removed(self):
        self.applied()
        for role in [r["Id"] for r in self.org.all("OpportunityContactRole") if r["Id"] != self.made()["Id"]]:
            del self.org.tables["OpportunityContactRole"][role]
        self.fake.drop_next("DELETE")
        self.then_removed_by_someone_who_can()


class DamagedFileTests(UndoCase):
    """A line that can't be read may be a write that nobody will hear about, so it's always said and never exit 0."""

    def lines(self):
        with open(self.path("undo.jsonl"), encoding="utf-8-sig") as f:
            return f.read().splitlines()

    def two_people(self):
        self.approve((self.lead, self.deal), (self.add_lead("Bo", "bo@acme.com", "Acme"), self.deal))
        self.add_contact("Bo", "bo@acme.com")
        self.approve(*[(r["lead_id"], r["deal_id"]) for r in self.read_csv("plan.csv")])
        self.apply()
        self.whole = self.lines()
        self.first = [i for i, x in enumerate(self.whole) if json.loads(x)["id"] == json.loads(self.whole[0])["id"]]

    def damaged(self, lines, left):
        with open(self.path("undo.jsonl"), "w") as f:
            f.write("\n".join(lines) + "\n")
        self.undo()
        self.assertEqual((self.code, len(self.roles())), (1, left), self.out)
        self.assertIn("can't be read", self.out)
        self.assertIn("undo.jsonl", self.out)

    def test_every_line_of_a_write_cut_short(self):
        self.two_people()
        self.damaged([x[:20] if i in self.first else x for i, x in enumerate(self.whole)], left=2)  # theirs and the lost one
        self.undo()
        self.assertEqual(self.code, 1)
        self.assertNotIn("Nothing left", self.out)

    def test_the_first_line_of_a_write_gone(self):
        self.two_people()
        self.damaged(self.whole[1:], left=2)

    def test_junk_among_good_lines(self):
        # A power cut can leave a run of zero bytes where a line should be.
        for junk in (b"\0" * 40, b"\xff\xfe", b"call Ann about this", b"[1]"):
            with self.subTest(junk=junk):
                if os.path.exists(self.path("undo.jsonl")):
                    os.unlink(self.path("undo.jsonl"))
                self.applied()
                with open(self.path("undo.jsonl"), "ab") as f:
                    f.write(junk + b"\n")
                self.undo()
                self.assertEqual((self.code, self.made()), (1, None), self.out)
                self.assertIn("1 record in", self.out)

    def test_a_value_that_makes_no_sense(self):
        for key, value in (("state", "odd"), ("state", 5), ("user", None), ("user", "x"), ("contact", None), ("contact", 5), ("role", 5),
                           ("role", "x"), ("action", "delete"), ("at", "yesterday"), ("at", "2026-12-24"), ("deal", ["a"]), ("lead", "")):
            with self.subTest(key=key, value=value):
                for role in [r["Id"] for r in self.roles() if r["Id"] != self.theirs]:
                    del self.org.tables["OpportunityContactRole"][role]
                if os.path.exists(self.path("undo.jsonl")):
                    os.unlink(self.path("undo.jsonl"))
                self.applied()
                lines = [json.dumps({**json.loads(x), key: value}) for x in self.lines()]
                self.damaged(lines, left=2)

    def test_a_file_saved_by_a_text_editor_still_works(self):
        self.applied()
        with open(self.path("undo.jsonl"), encoding="utf-8") as f:
            text = f.read()
        with open(self.path("undo.jsonl"), "w", encoding="utf-8-sig", newline="\r\n") as f:
            f.write(text)
        self.undo()
        self.assertEqual((self.code, self.made()), (0, None), self.out)

    def test_a_file_with_no_writes_in_it(self):
        open(self.path("undo.jsonl"), "w").close()
        self.assertIn("no writes", self.undo())
        self.assertEqual(self.code, 0)

    def test_apply_says_so_and_still_does_the_row(self):
        self.approve()
        with open(self.path("undo.jsonl"), "w") as f:
            f.write('{"id": "12345\n')
        self.apply()
        self.assertEqual((self.code, len(self.fake.writes)), (1, 1), self.out)
        self.assertIn("can't be read", self.out)


class BadFileTests(UndoCase):
    def test_a_missing_file_is_not_created(self):
        self.assertIn("nope.jsonl", self.undo("nope.jsonl"))
        self.assertEqual(self.code, 1)
        self.assertFalse(os.path.exists(self.path("nope.jsonl")))

    def test_another_orgs_file_is_refused(self):
        self.applied()
        self.org.id = self.org.new_id("Organization")
        self.assertIn("another", self.undo())
        self.assertEqual((self.code, self.fake.writes), (1, []))

    def test_a_file_that_is_not_an_undo_record(self):
        for text in ("lead_id,deal_id\nx,y\n", "[1]\n", '{"id": "a"}\n', '{"a": 1}\n', "null\n", "hello", "\xff\xfe"):
            with self.subTest(text=text):
                with open(self.path("x.jsonl"), "w", encoding="latin-1") as f:
                    f.write(text)
                self.undo("x.jsonl")
                self.assertEqual((self.code, self.fake.writes), (1, []))
                self.assertIn("x.jsonl", self.out)

    def test_a_role_id_changed_by_hand_deletes_nothing(self):
        self.applied()
        with open(self.path("undo.jsonl")) as f:
            text = f.read()
        for swap in (self.theirs, "../../sobjects/Account/1"):
            with self.subTest(swap=swap):
                with open(self.path("undo.jsonl"), "w") as f:
                    f.write(text.replace(self.made()["Id"], swap))
                self.undo()
                self.assertEqual((self.code, self.fake.writes), (1, []), self.out)


if __name__ == "__main__":
    unittest.main()
