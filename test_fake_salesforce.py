"""The fake has to behave like Salesforce, or the tests that lean on it prove nothing."""
import json
import unittest
import urllib.error
import urllib.parse
import urllib.request

import fake_salesforce as fs


class FakeCase(unittest.TestCase):
    def setUp(self):
        self.org = fs.Org()
        self.sf = fs.FakeSalesforce(self.org)
        self.addCleanup(self.sf.close)

    def call(self, method, path, body=None, token=None, headers=None):
        """Return (status, body text) from a raw HTTP call, with none of our own client code."""
        h = {"Authorization": f"Bearer {token or self.org.token}", "Content-Type": "application/json"}
        h.update(headers or {})
        data = body.encode() if isinstance(body, str) else json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.sf.url + path, data=data, method=method, headers=h)
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, r.read().decode()
        except urllib.error.HTTPError as e:
            with e:
                return e.code, e.read().decode()

    def soql(self, q):
        status, body = self.call("GET", "/services/data/v68.0/query?q=" + urllib.parse.quote(q))
        return status, json.loads(body)

    def names(self, q):
        status, body = self.soql(q)
        self.assertEqual(status, 200, body)
        return [r["Name"] for r in body["records"]]


class QueryTests(FakeCase):
    def setUp(self):
        super().setUp()
        self.acme = self.org.add("Account", Name="Acme", Website="https://www.acme.com")
        self.obrien = self.org.add("Account", Name="O'Brien 100% \\ Co", Website=None)
        self.deal = self.org.add("Opportunity", Name="Acme deal", AccountId=self.acme, StageName="Proposal", Amount=100.0)

    def test_ids_are_real_salesforce_shape(self):
        self.assertRegex(self.acme, r"^001[A-Za-z0-9]{15}$")
        self.assertEqual(len(self.deal), 18)

    def test_bad_token_is_refused(self):
        status, body = self.call("GET", "/services/data/v68.0/query?q=SELECT+Id+FROM+Account", token="nope")
        self.assertEqual((status, json.loads(body)[0]["errorCode"]), (401, "INVALID_SESSION_ID"))

    def test_where_equals_in_like_and_null(self):
        self.assertEqual(self.names("SELECT Name FROM Account WHERE Name = 'acme'"), ["Acme"])
        self.assertEqual(self.names(f"SELECT Name FROM Account WHERE Id IN ('{self.acme}', 'x')"), ["Acme"])
        self.assertEqual(self.names("SELECT Name FROM Account WHERE Website LIKE '%acme.com%'"), ["Acme"])
        self.assertEqual(self.names("SELECT Name FROM Account WHERE Website = null"), ["O'Brien 100% \\ Co"])
        self.assertEqual(self.names("SELECT Name FROM Account WHERE (Name = 'x' OR Name = 'Acme') AND Website != null"), ["Acme"])

    def test_escapes_are_read_the_way_salesforce_reads_them(self):
        self.assertEqual(self.names(r"SELECT Name FROM Account WHERE Name = 'O\'Brien 100% \\ Co'"), ["O'Brien 100% \\ Co"])
        self.assertEqual(self.names(r"SELECT Name FROM Account WHERE Name LIKE '%100\%%'"), ["O'Brien 100% \\ Co"])
        self.assertEqual(self.names(r"SELECT Name FROM Account WHERE Name LIKE 'A\%'"), [])

    def test_unescaped_quote_is_a_malformed_query(self):
        status, body = self.soql("SELECT Name FROM Account WHERE Name = 'O'Brien'")
        self.assertEqual((status, body[0]["errorCode"]), (400, "MALFORMED_QUERY"))

    def test_unknown_field_is_refused(self):
        status, body = self.soql("SELECT Nope FROM Account")
        self.assertEqual((status, body[0]["errorCode"]), (400, "INVALID_FIELD"))

    def test_parent_fields_come_back_nested(self):
        _, body = self.soql("SELECT Id, Account.Name FROM Opportunity")
        self.assertEqual(body["records"][0]["Account"]["Name"], "Acme")

    def test_long_results_come_in_pages(self):
        self.sf.page_size = 2
        for i in range(3):
            self.org.add("Account", Name=f"N{i}")
        self.assertEqual(len(self.soql("SELECT Name FROM Account ORDER BY Name LIMIT 1")[1]["records"]), 1)
        _, first = self.soql("SELECT Name FROM Account ORDER BY Name")
        self.assertEqual((len(first["records"]), first["done"], first["totalSize"]), (2, False, 5))
        _, body = self.call("GET", first["nextRecordsUrl"])
        second = json.loads(body)
        self.assertEqual((len(second["records"]), second["done"]), (2, False))
        self.assertTrue(json.loads(self.call("GET", second["nextRecordsUrl"])[1])["done"])


class ContactRoleTests(FakeCase):
    PATH = "/services/data/v68.0/sobjects/OpportunityContactRole"

    def setUp(self):
        super().setUp()
        acct = self.org.add("Account", Name="Acme")
        self.deal = self.org.add("Opportunity", Name="Acme deal", AccountId=acct)
        self.person = self.org.add("Contact", Name="Ann", Email="ann@acme.com", AccountId=acct)

    def test_create_then_delete(self):
        status, body = self.call("POST", self.PATH, {"OpportunityId": self.deal, "ContactId": self.person})
        rid = json.loads(body)["id"]
        self.assertEqual((status, json.loads(body)["success"]), (201, True))
        self.assertEqual(self.org.get("OpportunityContactRole", rid)["ContactId"], self.person)
        self.assertEqual(self.call("DELETE", f"{self.PATH}/{rid}"), (204, ""))
        self.assertEqual(self.org.all("OpportunityContactRole"), [])
        self.assertEqual(self.call("DELETE", f"{self.PATH}/{rid}")[0], 404)

    def test_the_same_person_can_be_added_twice(self):
        # Salesforce does not stop this, so the tool has to.
        for _ in range(2):
            self.call("POST", self.PATH, {"OpportunityId": self.deal, "ContactId": self.person})
        self.assertEqual(len(self.org.all("OpportunityContactRole")), 2)

    def test_missing_deal_is_refused(self):
        status, body = self.call("POST", self.PATH, {"ContactId": self.person})
        self.assertEqual((status, json.loads(body)[0]["errorCode"], json.loads(body)[0]["fields"]),
                         (400, "REQUIRED_FIELD_MISSING", ["OpportunityId"]))

    def test_every_write_is_counted(self):
        self.call("POST", self.PATH, {"OpportunityId": self.deal, "ContactId": self.person})
        self.soql("SELECT Id FROM Contact")
        self.assertEqual([w[0] for w in self.sf.writes], ["POST"])


class ConvertLeadTests(FakeCase):
    """What a developer org did on API 68.0: a lead converted into an existing account and deal."""

    def setUp(self):
        super().setUp()
        self.acct = self.org.add("Account", Name="Acme")
        self.deal = self.org.add("Opportunity", Name="Acme deal", AccountId=self.acct, StageName="Proposal", Amount=5.0)
        self.lead = self.org.add("Lead", Name="Ann Lee", Email="ann@acme.com", Company="Acme", LeadSource="Demo Request")

    def soap(self, inner, token=None):
        body = ('<?xml version="1.0"?><e:Envelope xmlns:e="http://schemas.xmlsoap.org/soap/envelope/" '
                'xmlns="urn:partner.soap.sforce.com"><e:Header><SessionHeader><sessionId>'
                f'{token or self.org.token}</sessionId></SessionHeader></e:Header><e:Body>{inner}</e:Body></e:Envelope>')
        return self.call("POST", "/services/Soap/u/68.0", body,
                         headers={"Content-Type": "text/xml", "SOAPAction": "convertLead"})

    def convert(self, status="Qualified", deal=None, **kw):
        return self.soap(f"<convertLead><leadConverts><accountId>{self.acct}</accountId><convertedStatus>{status}"
                         "</convertedStatus><doNotCreateOpportunity>false</doNotCreateOpportunity>"
                         f"<leadId>{self.lead}</leadId><opportunityId>{deal or self.deal}</opportunityId>"
                         "</leadConverts></convertLead>", **kw)

    def test_converts_into_the_existing_deal(self):
        status, body = self.convert()
        self.assertEqual(status, 200)
        self.assertIn("<success>true</success>", body)
        lead = self.org.get("Lead", self.lead)
        self.assertEqual((lead["IsConverted"], lead["ConvertedOpportunityId"]), (True, self.deal))
        self.assertEqual(len(self.org.all("Opportunity")), 1)
        role, = self.org.all("OpportunityContactRole")
        self.assertEqual((role["ContactId"], role["Role"], role["IsPrimary"]), (lead["ConvertedContactId"], None, False))
        self.assertEqual(self.org.get("Opportunity", self.deal)["LeadSource"], "Demo Request")

    def test_a_filled_lead_source_is_kept(self):
        self.org.get("Opportunity", self.deal)["LeadSource"] = "Webinar"
        self.convert()
        self.assertEqual(self.org.get("Opportunity", self.deal)["LeadSource"], "Webinar")

    def test_second_conversion_and_wrong_status_fail_inside_a_200(self):
        self.assertIn("INVALID_STATUS", self.convert(status="Open")[1])
        self.convert()
        status, body = self.convert()
        self.assertEqual(status, 200)
        self.assertIn("<success>false</success>", body)
        self.assertIn("CANNOT_UPDATE_CONVERTED_LEAD", body)

    def test_bad_session_is_a_fault(self):
        status, body = self.convert(token="nope")
        self.assertEqual(status, 500)
        self.assertIn("<faultcode>sf:INVALID_SESSION_ID</faultcode>", body)

    def test_user_info_names_the_org(self):
        _, body = self.soap("<getUserInfo/>")
        self.assertIn(f"<organizationId>{self.org.id}</organizationId>", body)
        self.assertIn(f"<userId>{self.org.user_id}</userId>", body)


class AwkwardMomentTests(FakeCase):
    """The ways a real org can leave a caller not knowing what happened."""

    def setUp(self):
        super().setUp()
        acct = self.org.add("Account", Name="Acme")
        self.deal = self.org.add("Opportunity", Name="Acme deal", AccountId=acct)
        self.person = self.org.add("Contact", Name="Ann", AccountId=acct)
        self.body = {"OpportunityId": self.deal, "ContactId": self.person}

    def roles(self):
        return self.org.all("OpportunityContactRole")

    def test_a_write_can_land_after_the_caller_gave_up(self):
        self.sf.hold_next("POST")
        with self.assertRaises(OSError):
            self.call("POST", ContactRoleTests.PATH, self.body)
        self.assertEqual(self.roles(), [])
        self.sf.land()
        self.assertEqual(len(self.roles()), 1)

    def test_a_write_can_land_and_still_answer_with_a_readable_error(self):
        self.sf.break_after("POST", 500, [{"errorCode": "UNKNOWN_EXCEPTION", "message": "oops", "fields": []}])
        status, body = self.call("POST", ContactRoleTests.PATH, self.body)
        self.assertEqual((status, json.loads(body)[0]["errorCode"], len(self.roles())), (500, "UNKNOWN_EXCEPTION", 1))

    def test_a_role_added_by_hand_looks_like_one_added_by_the_token(self):
        self.call("POST", ContactRoleTests.PATH, self.body)
        self.org.add("OpportunityContactRole", **self.body)
        a, b = self.roles()
        self.assertEqual({k for k in a if a[k] != b[k]} - {"CreatedDate"}, {"Id"})

    def test_some_users_can_not_see_contact_roles(self):
        self.org.add("OpportunityContactRole", **self.body)
        self.org.hidden.add("OpportunityContactRole")
        self.assertEqual(self.soql("SELECT Id FROM OpportunityContactRole")[1]["records"], [])

    def test_the_contact_on_a_role_comes_back_empty_when_it_is_hidden(self):
        role = self.org.add("OpportunityContactRole", **self.body)
        self.org.hide(self.body["ContactId"], self.org.user_id)
        row, = self.soql("SELECT Id, ContactId, Contact.Name, Contact.Email FROM OpportunityContactRole")[1]["records"]
        self.assertEqual((row["Id"], row["ContactId"], row["Contact"]), (role, self.body["ContactId"], None))

    def test_one_user_can_be_kept_from_seeing_one_deal_or_one_lead(self):
        self.org.add("OpportunityContactRole", **self.body)
        lead = self.org.add("Lead", Name="Bo", Email="bo@acme.com", Company="Acme")
        other = self.org.add("Opportunity", Name="Other")
        me = self.org.user_id
        self.org.hide(self.deal, me)
        self.org.hide(lead, me)

        def seen():
            return [[r["Id"] for r in self.soql(f"SELECT Id FROM {kind}")[1]["records"]]
                    for kind in ("Opportunity", "OpportunityContactRole", "Lead")]
        self.assertEqual(seen(), [[other], [], []])
        self.org.user_id = self.org.new_id("User")
        self.assertEqual([len(ids) for ids in seen()], [2, 1, 1])


if __name__ == "__main__":
    unittest.main()
