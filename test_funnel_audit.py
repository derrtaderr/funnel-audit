import csv
import datetime as dt
import os
import tempfile
import unittest

import funnel_audit as fa

TODAY = dt.date(2026, 12, 18)


def opp(i, stage, amount, account="", created="2026-06-01", won=None, closed=None):
    o = {"id": i, "stage": stage, "amount": str(amount), "account": account, "created": created}
    if won is not None:
        o["is_won"] = won
    if closed is not None:
        o["is_closed"] = closed
    return o


class StateTests(unittest.TestCase):
    def test_flags_beat_stage_names(self):
        self.assertEqual(fa.opp_state(opp("1", "Negotiation", 0, won="true", closed="true")), "won")
        self.assertEqual(fa.opp_state(opp("1", "Negotiation", 0, won="false", closed="true")), "lost")

    def test_stage_names_when_no_flags(self):
        self.assertEqual(fa.opp_state(opp("1", "Closed Won", 0)), "won")
        self.assertEqual(fa.opp_state(opp("1", "closedlost", 0)), "lost")
        self.assertEqual(fa.opp_state(opp("1", "Discovery", 0)), "open")


class AuditTests(unittest.TestCase):
    def setUp(self):
        # Two won deals with three people each, one lost, one won with nobody attached.
        self.opps = [
            opp("o1", "Closed Won", 30000, "Acme Inc"),
            opp("o2", "Closed Won", 20000, "Beta LLC"),
            opp("o3", "Closed Lost", 10000, "Gamma"),
            opp("o4", "Closed Won", 50000, "Delta Corp"),
            opp("o5", "Proposal", 40000, "Epsilon", created="2026-11-01"),
        ]
        self.contacts = [
            {"id": "c1", "email": "a1@acme.com"}, {"id": "c2", "email": "a2@acme.com"}, {"id": "c3", "email": "a3@acme.com"},
            {"id": "c4", "email": "b1@beta.io"}, {"id": "c5", "email": "b2@beta.io"}, {"id": "c6", "email": "b3@beta.io"},
            {"id": "c7", "email": "g1@gamma.com"}, {"id": "c8", "email": "e1@epsilon.com"},
        ]
        self.roles = [{"opp_id": o, "contact_id": c} for o, c in
                      [("o1", "c1"), ("o1", "c2"), ("o1", "c3"), ("o2", "c4"), ("o2", "c5"), ("o2", "c6"),
                       ("o3", "c7"), ("o5", "c8")]]
        self.leads = [
            {"id": "l1", "email": "a1@acme.com", "converted": "true", "created": "2026-05-01"},
            {"id": "l2", "email": "x@zeta.com", "converted": "false", "created": "2026-05-01"},
            # Worked recently, never converted, same domain as a contact on open deal o5 created after it.
            {"id": "l3", "email": "boss@epsilon.com", "company": "Epsilon", "converted": "false",
             "created": "2026-10-15", "last_activity": "2026-12-10"},
            # Same, but stale activity: not stranded.
            {"id": "l4", "email": "old@epsilon.com", "converted": "false",
             "created": "2026-10-15", "last_activity": "2026-06-01"},
            # Gmail never matches by domain.
            {"id": "l5", "email": "someone@gmail.com", "converted": "false",
             "created": "2026-10-15", "last_activity": "2026-12-10"},
            {"id": "l6", "email": "b1@beta.io", "converted": "false", "created": "2026-01-01"},
        ]
        self.r = fa.audit(self.leads, self.opps, self.roles, self.contacts, today=TODAY)

    def test_people_per_deal(self):
        # o1:3, o2:3, o3:1, o5:1 -> 8 people over 4 deals
        self.assertAlmostEqual(self.r["people_per_opp"], 2.0)
        self.assertEqual(self.r["n_no_people"], 1)

    def test_won_revenue_with_nobody_attached(self):
        self.assertEqual(self.r["won_total"], 100000)
        self.assertEqual(self.r["won_no_people"], 50000)

    def test_conversion_two_ways(self):
        self.assertAlmostEqual(self.r["lead_to_win"], 3 / 6)
        self.assertAlmostEqual(self.r["opp_win"], 3 / 4)
        # acme, zeta, epsilon, beta by domain; the gmail lead has no company -> 4 accounts
        self.assertEqual(self.r["n_accounts"], 4)
        self.assertAlmostEqual(self.r["account_to_win"], 3 / 4)

    def test_stranded_leads(self):
        ids = [l["id"] for l, _ in self.r["stranded"]]
        self.assertEqual(ids, ["l3"])
        self.assertEqual(self.r["stranded_value"], 40000)

    def test_traced_revenue_uses_lead_emails_on_deal(self):
        # o1 has a1@acme (a lead), o2 has b1@beta (a lead, unconverted); o4 has nobody.
        self.assertEqual(self.r["won_traced"], 50000)

    def test_stranded_ignores_deals_created_before_the_lead(self):
        leads = [{"id": "l", "email": "new@acme.com", "converted": "false",
                  "created": "2026-07-01", "last_activity": "2026-12-01"}]
        r = fa.audit(leads, self.opps, self.roles, self.contacts, today=TODAY)
        self.assertEqual(r["stranded"], [])  # o1 was created 2026-06-01, before the lead

    def test_report_renders(self):
        text = fa.report(self.r)
        self.assertIn("## 3. Conversion, counted three ways", text)
        self.assertIn("boss@epsilon.com", text)


class HubSpotTests(unittest.TestCase):
    def test_deal_links_come_from_contact_export(self):
        leads = [
            {"id": "1", "email": "a@x.com", "deal_ids": "d1;d2"},
            {"id": "2", "email": "b@x.com", "deal_ids": "d1"},
            {"id": "3", "email": "c@y.com", "deal_ids": ""},
        ]
        opps = [opp("d1", "closedwon", 1000), opp("d2", "appointmentscheduled", 500)]
        r = fa.audit(leads, opps, today=TODAY)
        self.assertTrue(r["has_roles"])
        self.assertAlmostEqual(r["people_per_opp"], 1.5)
        self.assertEqual(r["n_converted"], 2)
        self.assertEqual(r["won_traced"], 1000)


class LoadTests(unittest.TestCase):
    def _csv(self, header, rows):
        f = tempfile.NamedTemporaryFile("w", suffix=".csv", delete=False, newline="")
        w = csv.writer(f)
        w.writerow(header)
        w.writerows(rows)
        f.close()
        self.addCleanup(os.unlink, f.name)
        return f.name

    def test_salesforce_api_names(self):
        p = self._csv(["Id", "Email", "IsConverted", "LastActivityDate"], [["00Q1", "a@b.com", "true", "2026-12-01"]])
        rows = fa.load(p, "leads")
        self.assertEqual(rows[0]["converted"], "true")
        self.assertEqual(rows[0]["last_activity"], "2026-12-01")

    def test_hubspot_labels(self):
        p = self._csv(["Record ID", "Email", "Associated Deal IDs", "Create Date"], [["9", "a@b.com", "5;6", "2026-01-02"]])
        rows = fa.load(p, "leads")
        self.assertEqual(rows[0]["deal_ids"], "5;6")

    def test_missing_required_column_exits(self):
        p = self._csv(["Name"], [["x"]])
        with self.assertRaises(SystemExit):
            fa.load(p, "leads")


if __name__ == "__main__":
    unittest.main()
