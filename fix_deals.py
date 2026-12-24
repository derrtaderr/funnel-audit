#!/usr/bin/env python3
"""fix_deals: attach the people the leak report found to the Salesforce deal they belong on.

Standard library only. Unlike funnel_audit.py, this script connects to Salesforce.
"""
import argparse
import csv
import http.client
import json
import os
import re
import sys
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from collections import Counter
from xml.sax.saxutils import escape

import funnel_audit as fa

API = "68.0"
TIMEOUT = 60  # seconds to wait for one answer
LOCAL = ("127.0.0.1", "localhost", "::1")


PREFIX = {"Account": "001", "Contact": "003", "Opportunity": "006", "Lead": "00Q",
          "OpportunityContactRole": "00K", "Organization": "00D", "User": "005"}


class SalesforceError(Exception):
    """Something Salesforce, or the connection to it, would not do. The text is ready to show a person.

    stop:   every later call would fail the same way, so end the run.
    unsure: no answer came back, so a write may or may not have happened.
    """

    def __init__(self, text, stop=False, unsure=False):
        super().__init__(clean(text))
        self.stop, self.unsure = stop, unsure


def clean(text):
    """One line, without control or invisible characters, so CRM text can't touch the terminal."""
    text = re.sub(r"\s+", " ", str(text))
    return "".join(c for c in text if unicodedata.category(c)[0] != "C").strip()


def explain(code, message, fields=()):
    """Turn a Salesforce error into one plain line."""
    named = ", ".join(fields)
    if code in ("INVALID_SESSION_ID", "INVALID_AUTH_HEADER"):
        return SalesforceError("Your Salesforce access token has expired or isn't valid. Get a new one and set "
                               "SF_ACCESS_TOKEN again.", stop=True)
    if code == "REQUEST_LIMIT_EXCEEDED":
        return SalesforceError("Salesforce's request limit for your org is used up for now. Try again later.", stop=True)
    if code == "REQUIRED_FIELD_MISSING":
        return SalesforceError(f"Your org has a required field this tool doesn't fill: {named or message}. "
                               "Do this one by hand in Salesforce.")
    if code == "FIELD_CUSTOM_VALIDATION_EXCEPTION":
        return SalesforceError(f"A validation rule in your org blocked this: {message}")
    if code in ("INVALID_FIELD", "INVALID_TYPE") or code.startswith(("INSUFFICIENT_ACCESS", "API_DISABLED")):
        return SalesforceError(f"Your Salesforce user is missing a permission this needs. Salesforce said: {message}")
    return SalesforceError(f"Salesforce refused this ({code}): {message}")


def full_id(value, kind):
    """The 18-character form of a Salesforce id, or None if it isn't an id of that kind.

    Reports export 15-character ids. The last three characters are a check on the first 15.
    """
    v = (value or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9]{15}(?:[A-Z0-5]{3})?", v) or not v.startswith(PREFIX[kind]):
        return None
    check = ""
    for i in (0, 5, 10):
        check += "ABCDEFGHIJKLMNOPQRSTUVWXYZ012345"[sum(1 << k for k, c in enumerate(v[i:i + 5]) if c.isupper())]
    return v[:15] + check if v[15:] in ("", check) else None


def escaped(text):
    for raw, safe in (("\\", "\\\\"), ("'", "\\'"), ("\n", "\\n"), ("\r", "\\r"), ("\t", "\\t"), ("\b", "\\b"), ("\f", "\\f")):
        text = text.replace(raw, safe)
    return text


def quote(text):
    """Text as a query string that can't end early."""
    return f"'{escaped(text)}'"


def quote_like(text):
    """Text to look for anywhere inside a field, with % and _ meaning themselves."""
    return "'%" + escaped(text).replace("%", "\\%").replace("_", "\\_") + "%'"


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """Following a redirect would send the token to another address."""

    def redirect_request(self, *args):
        return None


class Salesforce:
    def __init__(self, url, token):
        self.url, self._token = url, token
        self._open = urllib.request.build_opener(NoRedirect).open

    def _send(self, method, path, body=None, headers=None):
        req = urllib.request.Request(self.url + path, data=body, method=method,
                                     headers={"Authorization": f"Bearer {self._token}", **(headers or {})})
        try:
            with self._open(req, timeout=TIMEOUT) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            with e:
                raise self._refusal(e.code, e.read()) from None
        except TimeoutError:
            raise SalesforceError("Salesforce didn't answer in time.", unsure=True) from None
        except (OSError, http.client.HTTPException) as e:
            if isinstance(getattr(e, "reason", None), TimeoutError):
                raise SalesforceError("Salesforce didn't answer in time.", unsure=True) from None
            raise SalesforceError(f"Couldn't reach Salesforce at {self.url}: {getattr(e, 'reason', None) or e}",
                                  unsure=True) from None

    @staticmethod
    def _refusal(status, body):
        fault = tree(body)
        if fault is not None and fault.findtext(".//faultcode"):
            code = fault.findtext(".//faultcode").split(":")[-1]
            return explain(code, (fault.findtext(".//faultstring") or "").replace(f"{code}: ", "", 1))
        if 300 <= status < 400:
            return SalesforceError("Salesforce sent this request to another address. Check SF_INSTANCE_URL.", stop=True)
        try:
            first = json.loads(body)[0]
            return explain(first["errorCode"], first.get("message") or "", first.get("fields") or ())
        except (ValueError, LookupError, TypeError):
            return SalesforceError(f"Salesforce couldn't answer (HTTP {status}). Try again later.", unsure=status >= 500)

    def soap(self, action, inner=""):
        """Call one SOAP action and return its <result>, with namespaces dropped."""
        body = ('<?xml version="1.0" encoding="UTF-8"?><env:Envelope xmlns:env="http://schemas.xmlsoap.org/soap/envelope/" '
                f'xmlns="urn:partner.soap.sforce.com"><env:Header><SessionHeader><sessionId>{escape(self._token)}</sessionId>'
                f"</SessionHeader></env:Header><env:Body><{action}>{inner}</{action}></env:Body></env:Envelope>")
        root = tree(self._send("POST", f"/services/Soap/u/{API}", body.encode(),
                               {"Content-Type": "text/xml; charset=UTF-8", "SOAPAction": action}))
        result = root.find(f".//{action}Response/result") if root is not None else None
        if result is None:
            raise not_an_answer()
        return result

    def whoami(self):
        r = self.soap("getUserInfo")
        return {"org": full_id(r.findtext("organizationId"), "Organization"), "org_name": r.findtext("organizationName") or "",
                "user": full_id(r.findtext("userId"), "User")}

    def query(self, soql):
        """Every row of a query, across all its pages."""
        path = f"/services/data/v{API}/query?" + urllib.parse.urlencode({"q": soql})
        while path:
            page = parsed(self._send("GET", path))
            yield from page["records"]
            path = page.get("nextRecordsUrl")

    def find(self, kind, fields, field, values, like=False):
        """Rows where a field is one of the values, or contains one of them. Long lists take several queries."""
        values, size, rows = sorted(set(values)), 50 if like else 100, {}
        for i in range(0, len(values), size):
            part = values[i:i + size]
            where = (" OR ".join(f"{field} LIKE {quote_like(v)}" for v in part) if like
                     else f"{field} IN ({', '.join(map(quote, part))})")
            for r in self.query(f"SELECT Id, {', '.join(fields)} FROM {kind} WHERE {where}"):
                rows[r["Id"]] = r
        return list(rows.values())


def parsed(body):
    try:
        return json.loads(body)
    except ValueError:
        raise not_an_answer() from None


def not_an_answer():
    return SalesforceError("Salesforce sent something that isn't an answer. Check SF_INSTANCE_URL.", unsure=True)


def tree(body):
    """Parsed XML without namespaces, or None if it isn't XML."""
    try:
        root = ET.fromstring(body)
    except (ET.ParseError, ValueError):
        return None
    for el in root.iter():
        el.tag = el.tag.split("}")[-1]
    return root


def connect():
    """Read the address and the token from the environment."""
    url = os.environ.get("SF_INSTANCE_URL", "").strip().rstrip("/")
    token = os.environ.get("SF_ACCESS_TOKEN", "").strip()
    if not url:
        raise SalesforceError("Set SF_INSTANCE_URL to your Salesforce address, like https://yourcompany.my.salesforce.com")
    if not token:
        raise SalesforceError("Set SF_ACCESS_TOKEN to a Salesforce access token.")
    if re.search(r"[^\x21-\x7e]", token):
        raise SalesforceError("SF_ACCESS_TOKEN has a space or line break inside it. Copy it again.")
    p = urllib.parse.urlsplit(url)
    if p.scheme != "https" and not (p.scheme == "http" and p.hostname in LOCAL):
        raise SalesforceError("SF_INSTANCE_URL has to start with https://, so your token is never sent in the clear.")
    if not p.hostname or p.username or p.path or p.query or p.fragment:
        raise SalesforceError("SF_INSTANCE_URL should be only the address, like https://yourcompany.my.salesforce.com")
    if p.hostname.endswith(".lightning.force.com"):
        raise SalesforceError("SF_INSTANCE_URL is the browser address. Use the one that ends in my.salesforce.com")
    return Salesforce(url, token)


# --- files ---------------------------------------------------------------------------------------------------

def safe_cell(value):
    """A CSV cell a spreadsheet will show as text, never run as a formula."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return str(value).lower()
    text = str(value)
    if text.strip()[:1] in tuple("=+-@\uff1d\uff0b\uff0d\uff20") and not re.fullmatch(r"[+-]?\d+(\.\d+)?", text):
        return "'" + text
    return text


def write_csv(path, header, rows):
    """Write next to the target, then swap it in, so a failure never leaves half a file."""
    tmp = path + ".part"
    with open(tmp, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(header)
        w.writerows([safe_cell(v) for v in row] for row in rows)
    os.replace(tmp, path)


# --- export --------------------------------------------------------------------------------------------------

EXPORTS = [  # file, object, and the fields funnel_audit.py reads
    ("leads", "Lead", ["Id", "Name", "Email", "Company", "IsConverted", "ConvertedOpportunityId", "LeadSource",
                       "CreatedDate", "LastActivityDate"]),
    ("opportunities", "Opportunity", ["Id", "Name", "Account.Name", "AccountId", "CreatedDate", "StageName", "IsClosed",
                                      "IsWon", "Amount"]),
    ("contact_roles", "OpportunityContactRole", ["OpportunityId", "ContactId"]),
    ("contacts", "Contact", ["Id", "Email"]),
]


def cell(row, field):
    for part in field.split("."):
        row = (row or {}).get(part)
    return row


def cmd_export(args):
    sf = connect()
    pulled = [(name, fields, list(sf.query(f"SELECT {', '.join(fields)} FROM {kind}"))) for name, kind, fields in EXPORTS]
    os.makedirs(args.out, exist_ok=True)
    for name, fields, rows in pulled:
        write_csv(os.path.join(args.out, f"{name}.csv"), [f.replace(".", " ") for f in fields],
                  ([cell(r, f) for f in fields] for r in rows))
    counts = ", ".join(f"{len(rows):,} {name.replace('_', ' ')}" for name, _, rows in pulled)
    print(f"Pulled {counts} into {args.out}")
    return 0


# --- plan ----------------------------------------------------------------------------------------------------

COLUMNS = ["approve", "status", "action", "lead_id", "lead_name", "email", "company", "deal_id", "deal_name", "deal_stage",
           "deal_amount", "account_id", "account_name", "contact_id", "matched_by", "why", "side_effects", "org_id"]
PROPOSED, ASK, SKIPPED = "proposed", "needs a person", "skipped"


class World:
    """Everything Salesforce holds now about some leads and the deals they may belong on."""

    def __init__(self, sf, pairs):
        lead_ids, deal_ids = {a for a, _ in pairs}, {b for _, b in pairs}
        self.leads = by_id(sf.find("Lead", ["Name", "Email", "Company", "LeadSource"], "Id", lead_ids))
        self.deals = by_id(sf.find("Opportunity", ["Name", "AccountId", "Account.Name", "Account.Website", "StageName",
                                                   "Amount"], "Id", deal_ids))
        emails = {lower(r["Email"]) for r in self.leads.values()} - {""}
        domains = {fa.domain(e) for e in emails} - {None}
        fields = ["Name", "Email", "AccountId"]
        self.contacts = by_id(sf.find("Contact", fields, "Email", emails)
                              + sf.find("Contact", fields, "Email", {"@" + d for d in domains}, like=True))

    def match(self, lead, deal):
        """How this lead ties to the deal's account: (matched by, why, the contact with the same email)."""
        email, dom = lower(lead["Email"]), fa.domain(lead["Email"])
        here = [c for c in self.contacts.values() if c["AccountId"] == deal["AccountId"]]
        same = [c for c in here if email and lower(c["Email"]) == email]
        if same:
            return "email", "The lead's email is the email of a contact on this account.", same[0]
        if dom and site(cell(deal, "Account.Website")) == dom:
            return "email domain", "The lead's work email matches the account's website.", None
        return "email domain", "The lead's work email domain is also a contact's on this account.", None


def by_id(rows):
    return {r["Id"]: r for r in rows}


def lower(text):
    return (text or "").strip().lower()


def site(url):
    """The domain of a website address, however it was typed."""
    url = lower(url)
    host = urllib.parse.urlsplit(url if "//" in url else "//" + url).hostname or ""
    return host[4:] if host.startswith("www.") else host


def amount(value):
    return "" if value is None else f"{value:.2f}".removesuffix(".00")


def plan_row(world, lead_id, deal_id):
    lead, deal = world.leads[lead_id], world.deals[deal_id]
    how, why, contact = world.match(lead, deal)
    if contact:
        effects = "Can be undone. The lead itself stays open."
    else:
        effects = "Can't be undone."
    return {"approve": "", "status": PROPOSED, "action": "attach" if contact else "convert",
            "lead_id": lead_id, "lead_name": lead["Name"], "email": lead["Email"], "company": lead["Company"],
            "deal_id": deal_id, "deal_name": deal["Name"], "deal_stage": deal["StageName"], "deal_amount": amount(deal["Amount"]),
            "account_id": deal["AccountId"], "account_name": cell(deal, "Account.Name"), "contact_id": contact and contact["Id"],
            "matched_by": how, "why": why, "side_effects": effects}


def read_list(path):
    """The (lead id, deal id) pairs in one of the report's lists."""
    with open(path, newline="", encoding="utf-8-sig") as f:
        return [(full_id(r["lead_id"], "Lead"), full_id(r["deal_id"], "Opportunity")) for r in csv.DictReader(f)]


def cmd_plan(args):
    pairs = [pair for path in args.lists for pair in read_list(path)]
    sf = connect()
    me = sf.whoami()
    world = World(sf, pairs)
    rows = [plan_row(world, *pair) for pair in pairs]
    write_csv(args.out, COLUMNS, ([me["org"] if c == "org_id" else r[c] for c in COLUMNS] for r in rows))
    count = Counter(r["status"] for r in rows)
    print(f"Plan for {clean(me['org_name'])}: " + ", ".join(f"{count[s]} {s}" for s in (PROPOSED, ASK, SKIPPED)) + ".")
    print(f"Open {args.out}, type yes in the approve column of the rows you want, save it, then run apply.")
    return 0


# --- command line --------------------------------------------------------------------------------------------

def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="command", required=True)
    c = sub.add_parser("export", help="pull the four CSV files the report reads")
    c.add_argument("--out", required=True, metavar="FOLDER", help="where to put them")
    c.set_defaults(run=cmd_export)
    c = sub.add_parser("plan", help="propose a deal for each person in the report's lists")
    c.add_argument("--from", required=True, nargs="+", dest="lists", metavar="LIST.csv",
                   help="hand_raisers_off_deal.csv, stranded_leads.csv, or both")
    c.add_argument("--out", required=True, metavar="PLAN.csv", help="where to write the plan")
    c.set_defaults(run=cmd_plan)
    args = p.parse_args(argv)
    try:
        return args.run(args)
    except SalesforceError as e:
        print(e, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
