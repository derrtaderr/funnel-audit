import os
import unittest
from unittest import mock

import fake_salesforce as fs
import fix_deals as fd
from fix_case import FixCase


class SettingsTests(unittest.TestCase):
    def connect(self, url, token="t0ken"):
        with mock.patch.dict(os.environ, {"SF_INSTANCE_URL": url, "SF_ACCESS_TOKEN": token}):
            return fd.connect()

    def refused(self, *a):
        with self.assertRaises(fd.Problem) as c:
            self.connect(*a)
        return str(c.exception)

    def test_missing_settings_are_named(self):
        self.assertIn("SF_INSTANCE_URL", self.refused(""))
        self.assertIn("SF_ACCESS_TOKEN", self.refused("https://x.my.salesforce.com", " "))

    def test_trailing_slash_is_fine(self):
        self.assertEqual(self.connect("https://x.my.salesforce.com/").url, "https://x.my.salesforce.com")

    def test_the_token_is_never_sent_in_the_clear(self):
        self.assertIn("https", self.refused("http://x.my.salesforce.com"))
        self.assertIn("https", self.refused("http://localhost.evil.com"))

    def test_the_browser_address_is_not_the_api_address(self):
        self.assertIn("my.salesforce.com", self.refused("https://x.lightning.force.com"))

    def test_an_address_with_more_than_a_host_is_refused(self):
        for url in ("https://x.my.salesforce.com/home", "https://user:pw@x.my.salesforce.com", "https://", "x.my.salesforce.com"):
            self.refused(url)

    def test_an_address_that_can_not_be_one_is_a_plain_line(self):
        for url in ("https://[foo", "https://\u0430cme.my.salesforce.com", "https://a..b.com", f"https://{'a' * 70}.com", "https://-a.com",
                    "https://a_b.com", "https://x.my.salesforce.com#", "https://x.my.salesforce.com?", "https://x.com:port",
                    "https://x.com:99999", "https://x.com:", "https://x y.com", "https://x.com\\@evil.com", "https://x.com\t.evil.com",
                    "https://[::1", "https://\u212aa.com", "https://x.com:\u0661"):
            with self.subTest(url=url):
                self.assertIn("SF_INSTANCE_URL", self.refused(url))

    def test_addresses_that_are_fine(self):
        for url in ("https://x--dev.sandbox.my.salesforce.com", "https://x.my.salesforce.com:443", "http://127.0.0.1:8765", "http://[::1]:80",
                    "HTTPS://X.my.salesforce.com"):
            with self.subTest(url=url):
                self.assertEqual(self.connect(url).url, url)

    def test_a_token_with_a_line_break_is_refused_without_showing_it(self):
        self.assertNotIn("abc", self.refused("https://x.my.salesforce.com", "abc\r\nX-Evil: 1"))


class QueryTests(FixCase):
    def test_reads_every_page(self):
        self.fake.page_size = 2
        for i in range(5):
            self.org.add("Account", Name=f"N{i}")
        rows = fd.connect().query("SELECT Name FROM Account ORDER BY Name")
        self.assertEqual([r["Name"] for r in rows], ["N0", "N1", "N2", "N3", "N4"])


class PlainErrorTests(FixCase):
    """Each failure a person can act on is one plain line."""

    def said(self, status, body):
        self.fake.answer_next("GET", status, body)
        with self.assertRaises(fd.Problem) as c:
            list(fd.connect().query("SELECT Id FROM Account"))
        text = str(c.exception)
        self.assertNotIn("\n", text)
        return text, c.exception

    def error(self, code, message="", fields=()):
        return [{"errorCode": code, "message": message, "fields": list(fields)}]

    def test_expired_token_stops_the_run(self):
        text, e = self.said(401, self.error("INVALID_SESSION_ID", "Session expired or invalid"))
        self.assertIn("SF_ACCESS_TOKEN", text)
        self.assertTrue(e.stop)

    def test_rate_limit_stops_the_run(self):
        text, e = self.said(403, self.error("REQUEST_LIMIT_EXCEEDED", "TotalRequests Limit exceeded."))
        self.assertIn("request limit", text)
        self.assertTrue(e.stop)

    def test_missing_permission(self):
        text, e = self.said(403, self.error("INSUFFICIENT_ACCESS_OR_READONLY", "insufficient access rights"))
        self.assertIn("permission", text)
        self.assertFalse(e.stop)

    def test_hidden_field_is_a_permission_problem(self):
        text, _ = self.said(400, self.error("INVALID_FIELD", "\nSELECT Amount\n  ^\nNo such column 'Amount' on entity 'Opportunity'."))
        self.assertIn("permission", text)
        self.assertIn("'Amount'", text)

    def test_required_custom_field_is_named(self):
        text, _ = self.said(400, self.error("REQUIRED_FIELD_MISSING", "Required fields are missing: [Region__c]", ["Region__c"]))
        self.assertIn("required field", text)
        self.assertIn("Region__c", text)

    def test_validation_rule_keeps_the_orgs_own_words(self):
        text, _ = self.said(400, self.error("FIELD_CUSTOM_VALIDATION_EXCEPTION", "Pick a buying role first"))
        self.assertIn("validation rule", text)
        self.assertIn("Pick a buying role first", text)

    def test_other_errors_show_the_code(self):
        self.assertIn("UNABLE_TO_LOCK_ROW", self.said(400, self.error("UNABLE_TO_LOCK_ROW", "unable to obtain lock"))[0])

    def test_a_web_page_instead_of_an_answer(self):
        self.assertIn("503", self.said(503, "<html>Down for maintenance</html>")[0])
        self.assertIn("answer", self.said(200, "<html>Log in</html>")[0])

    def test_control_characters_never_reach_the_terminal(self):
        text, _ = self.said(400, self.error("FIELD_CUSTOM_VALIDATION_EXCEPTION", "bad\x1b[2J\u202egnp"))
        self.assertNotRegex(text, "[\x00-\x1f\u202e]")


class ConnectionTests(FixCase):
    def query(self):
        with self.assertRaises(fd.Problem) as c:
            list(fd.connect().query("SELECT Id FROM Account"))
        return str(c.exception)

    def test_nothing_listening(self):
        self.fake.close()
        self.assertIn("reach", self.query())

    def test_a_slow_answer_is_given_up_on(self):
        self.fake.delay = 1
        with mock.patch.object(fd, "TIMEOUT", 0.1):
            self.assertIn("in time", self.query())

    def test_a_redirect_is_not_followed_so_the_token_stays_put(self):
        self.fake.answer_next("GET", 302, "", {"Location": self.fake.url + "/elsewhere"})
        self.assertIn("SF_INSTANCE_URL", self.query())
        self.assertEqual(self.fake.hits, 1)


class ProxyTests(FixCase):
    PROXY = {"http_proxy": "http://127.0.0.1:9", "https_proxy": "http://127.0.0.1:9", "all_proxy": "http://127.0.0.1:9", "no_proxy": ""}

    def test_this_machine_is_never_reached_through_a_proxy(self):
        self.org.add("Account", Name="A")
        for url in (self.fake.url, self.fake.url.replace("127.0.0.1", "localhost")):
            with self.subTest(url=url), mock.patch.dict(os.environ, {**self.PROXY, "SF_INSTANCE_URL": url}):
                self.assertEqual(len(list(fd.connect().query("SELECT Id FROM Account"))), 1)

    def test_your_real_salesforce_still_uses_it(self):
        with mock.patch.dict(os.environ, {**self.PROXY, "SF_INSTANCE_URL": "https://x.my.salesforce.com"}):
            with self.assertRaises(fd.Problem) as c:
                fd.connect().whoami()
        self.assertIn("refused", str(c.exception))  # by the proxy on port 9, so nothing left this machine


class OddAnswerTests(FixCase):
    """An answer that parses but isn't what was asked for is a plain line, and after a write it proves nothing."""

    def refused(self, call, *args):
        with self.assertRaises(fd.Problem) as c:
            call(*args)
        self.assertTrue(c.exception.unsure)
        return str(c.exception)

    def soap(self, inner, action="convertLead"):
        return fs.envelope(f"{action}Response", inner)

    def test_a_query(self):
        for body in ([], {}, "null", {"records": None}, {"records": [1]}, {"records": [{"Name": "no id"}]}, '"text"'):
            with self.subTest(body=body):
                self.fake.answer_next("GET", 200, body)
                self.refused(fd.connect().find, "Account", ["Name"], "Name", ["x"])

    def test_a_new_contact_role(self):
        for body in ({"success": True}, [], "null", {"id": None}, {"id": 5}, {"id": "003000001000001AAA"}):
            with self.subTest(body=body):
                self.fake.answer_next("POST", 201, body)
                self.refused(fd.connect().attach, "006000001000001AAA", "003000001000001AAA")

    def test_a_conversion(self):
        for inner in ("<success>true</success>", "<success>true</success><contactId/>", "<contactId>003000001000001AAA</contactId>",
                      "<success>false</success><errors><statusCode>UNKNOWN_EXCEPTION</statusCode></errors>", ""):
            with self.subTest(inner=inner):
                self.fake.answer_next("convertLead", 200, self.soap(inner))
                self.refused(fd.connect().convert, "00Q000001000001AAA", "001000001000001AAA", "006000001000001AAA", "Qualified")

    def test_who_the_token_belongs_to(self):
        self.fake.answer_next("SOAP", 200, self.soap("<userId>x</userId>", "getUserInfo"))
        self.refused(fd.connect().whoami)


class IdTests(unittest.TestCase):
    def test_short_ids_from_reports_become_full_ids(self):
        # The example Salesforce uses in its own docs for 15 and 18 character ids.
        self.assertEqual(fd.full_id("001A0000006Vm9r", "Account"), "001A0000006Vm9rIAC")
        self.assertEqual(fd.full_id(" 001A0000006Vm9rIAC ", "Account"), "001A0000006Vm9rIAC")

    def test_anything_else_is_refused(self):
        for bad in ("", None, "12345", "001A0000006Vm9rAAA", "006A0000006Vm9r", "001A0000006Vm9' OR", "001A0000006Vm9r/../x"):
            self.assertIsNone(fd.full_id(bad, "Account"), bad)


class EscapeTests(FixCase):
    NASTY = ["O'Brien", "a\\", "x' OR Name != '", "50%_off", 'say "hi"', "line\nbreak\ttab", "\\'"]

    def test_text_can_not_break_out_of_a_query(self):
        for n in self.NASTY:
            self.org.add("Account", Name=n)
        sf = fd.connect()
        for n in self.NASTY:
            self.assertEqual([r["Name"] for r in sf.query(f"SELECT Name FROM Account WHERE Name = {fd.quote(n)}")], [n])

    def test_wildcards_in_text_are_not_wild(self):
        for n in ("50%_off", "50 xoff", "a\\b"):
            self.org.add("Account", Name=n)
        sf = fd.connect()
        for n in ("50%_off", "a\\b"):
            self.assertEqual([r["Name"] for r in sf.query(f"SELECT Name FROM Account WHERE Name LIKE {fd.quote_like(n)}")], [n])

    def test_long_lists_are_split_into_several_queries(self):
        for i in range(250):
            self.org.add("Account", Name=f"N{i}")
        rows = fd.connect().find("Account", ["Name"], "Name", [f"N{i}" for i in range(250)] + ["N1"])
        self.assertEqual(len(rows), 250)
        self.assertEqual(self.fake.hits, 3)
        self.assertEqual(fd.connect().find("Account", ["Name"], "Name", []), [])


class SoapTests(FixCase):
    def test_says_which_org_and_user_the_token_belongs_to(self):
        self.assertEqual(fd.connect().whoami(), {"org": self.org.id, "org_name": "Demo Org", "user": self.org.user_id})

    def test_the_token_is_sent_once_in_the_place_that_was_tested(self):
        # The live check of convertLead used the session header alone.
        fd.connect().whoami()
        self.assertIsNone(self.fake.last_headers["Authorization"])

    def test_a_fault_is_the_same_plain_line(self):
        with mock.patch.dict(os.environ, {"SF_ACCESS_TOKEN": "old"}):
            with self.assertRaises(fd.Problem) as c:
                fd.connect().whoami()
        self.assertIn("SF_ACCESS_TOKEN", str(c.exception))
        self.assertTrue(c.exception.stop)

    def test_an_answer_that_is_not_xml(self):
        for body in ("<html>Log in", ""):
            self.fake.answer_next("SOAP", 200, body)
            with self.assertRaises(fd.Problem):
                fd.connect().whoami()


class WriteTests(FixCase):
    def setUp(self):
        super().setUp()
        self.acct = self.org.add("Account", Name="Acme")
        self.deal = self.org.add("Opportunity", Name="Acme deal", AccountId=self.acct)
        self.lead = self.org.add("Lead", Name="Ann", Email="ann@acme.com", Company="Acme", LeadSource="Demo Request")
        self.sf = fd.connect()

    def test_attach_gives_back_the_new_role(self):
        ann = self.org.add("Contact", Name="Ann", AccountId=self.acct)
        role = self.org.get("OpportunityContactRole", self.sf.attach(self.deal, ann))
        self.assertEqual((role["OpportunityId"], role["ContactId"]), (self.deal, ann))

    def test_convert_uses_the_deal_that_exists_and_tells_nobody(self):
        contact = self.sf.convert(self.lead, self.acct, self.deal, "Qualified")
        self.assertEqual(self.org.get("Lead", self.lead)["ConvertedContactId"], contact)
        self.assertEqual(len(self.org.all("Opportunity")), 1)
        sent = self.fake.writes[0][2]
        self.assertIn("<sendNotificationEmail>false</sendNotificationEmail>", sent)
        self.assertIn("<overwriteLeadSource>false</overwriteLeadSource>", sent)
        self.assertNotIn("ownerId", sent)

    def test_a_status_name_can_not_break_the_xml(self):
        name = "R&D <won> \"yes\""
        self.org.add("LeadStatus", MasterLabel=name, IsConverted=True)
        self.sf.convert(self.lead, self.acct, self.deal, name)
        self.assertEqual(self.org.get("Lead", self.lead)["Status"], name)

    def test_a_refused_conversion_is_a_plain_line(self):
        with self.assertRaises(fd.Problem) as c:
            self.sf.convert(self.lead, self.acct, self.deal, "Open")
        self.assertIn("INVALID_STATUS", str(c.exception))
        self.assertFalse(c.exception.unsure)


if __name__ == "__main__":
    unittest.main()
