#!/usr/bin/env python3
"""fix_deals: attach the people the leak report found to the Salesforce deal they belong on.

Standard library only. Unlike funnel_audit.py, this script connects to Salesforce. It reads the address from
SF_INSTANCE_URL and an access token from SF_ACCESS_TOKEN. Nothing is written until a person types yes in the plan.

    python3 fix_deals.py export --out export/
    python3 fix_deals.py plan --from fixes/hand_raisers_off_deal.csv fixes/stranded_leads.csv --out plan.csv
    python3 fix_deals.py apply plan.csv
    python3 fix_deals.py undo undo.jsonl
"""
import argparse
import contextlib
import csv
import datetime as dt
import http.client
import json
import os
import re
import socket
import sys
import unicodedata
import uuid
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from collections import Counter
from xml.sax.saxutils import escape

import funnel_audit as fa

try:
    import fcntl  # keeps two runs from writing at once
except ImportError:  # Windows
    fcntl = None

API = "68.0"
TIMEOUT = 60  # seconds to wait for one answer
WAIT = 600  # seconds a write with no clear answer may still take. Salesforce ends any transaction by 10 minutes.
# SOAP faults that come before any work is done. After any other fault, the write may have happened.
CLEAN_FAULTS = ("INVALID_SESSION_ID", "REQUEST_LIMIT_EXCEEDED", "API_DISABLED_FOR_ORG", "API_CURRENTLY_DISABLED",
                "INSUFFICIENT_ACCESS", "INSUFFICIENT_ACCESS_OR_READONLY", "UNSUPPORTED_API_VERSION")
LOCAL = ("127.0.0.1", "localhost", "::1")


PREFIX = {"Account": "001", "Contact": "003", "Opportunity": "006", "Lead": "00Q",
          "OpportunityContactRole": "00K", "Organization": "00D", "User": "005"}


class Problem(Exception):
    """Something a person has to know about or fix. The text is one plain line, ready to show.

    stop:   every later call would fail the same way, so end the run.
    unsure: no answer came back, so a write may or may not have happened.
    """

    def __init__(self, text, stop=False, unsure=False):
        super().__init__(clean(text))
        self.stop, self.unsure = stop, unsure


class Unknown(Problem):
    """A write that may or may not have happened, or may still happen. Nothing more is written until that is settled."""

    def __init__(self, text):
        super().__init__(text, stop=True, unsure=True)


def clean(text):
    """One line, without control or invisible characters, so CRM text can't touch the terminal."""
    text = re.sub(r"\s+", " ", str(text))
    return "".join(c for c in text if unicodedata.category(c)[0] != "C").strip()


def explain(code, message, fields=()):
    """Turn a Salesforce error into one plain line."""
    named = ", ".join(fields)
    if code in ("INVALID_SESSION_ID", "INVALID_AUTH_HEADER"):
        return Problem("Your Salesforce access token has expired or isn't valid. Get a new one and set "
                               "SF_ACCESS_TOKEN again.", stop=True)
    if code == "REQUEST_LIMIT_EXCEEDED":
        return Problem("Salesforce's request limit for your org is used up for now. Try again later.", stop=True)
    if code == "REQUIRED_FIELD_MISSING":
        return Problem(f"Your org has a required field this tool doesn't fill: {named or message}. "
                               "Do this one by hand in Salesforce.")
    if code == "FIELD_CUSTOM_VALIDATION_EXCEPTION":
        return Problem(f"A validation rule in your org blocked this: {message}")
    if code in ("INVALID_FIELD", "INVALID_TYPE") or code.startswith(("INSUFFICIENT_ACCESS", "API_DISABLED")):
        return Problem(f"Your Salesforce user is missing a permission this needs. Salesforce said: {message}")
    return Problem(f"Salesforce refused this ({code}): {message}")


def full_id(value, kind):
    """The 18-character form of a Salesforce id, or None if it isn't an id of that kind.

    Reports export 15-character ids. The last three characters are a check on the first 15.
    """
    v = str(value or "").strip()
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
        local = urllib.parse.urlsplit(url).hostname in LOCAL
        self._open = urllib.request.build_opener(NoRedirect, *[urllib.request.ProxyHandler({})] * local).open

    def _send(self, method, path, body=None, headers=None):
        req = urllib.request.Request(self.url + path, data=body, method=method, headers=headers or {})
        if not path.startswith("/services/Soap/"):  # SOAP carries the token in its body
            req.add_header("Authorization", f"Bearer {self._token}")
        try:
            with self._open(req, timeout=TIMEOUT) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            try:
                with e:
                    body = e.read()
            except (OSError, http.client.HTTPException):
                raise Problem(f"Salesforce's answer was cut off (HTTP {e.code}).", unsure=True) from None
            raise self._refusal(e.code, body) from None
        except socket.timeout:  # its own class before Python 3.10
            raise Problem("Salesforce didn't answer in time.", unsure=True) from None
        except (OSError, http.client.HTTPException) as e:
            if isinstance(getattr(e, "reason", None), socket.timeout):
                raise Problem("Salesforce didn't answer in time.", unsure=True) from None
            raise Problem(f"Couldn't reach Salesforce at {self.url}: {str(getattr(e, 'reason', None) or e).rstrip('.')}.",
                          unsure=True) from None

    @staticmethod
    def _refusal(status, body):
        """The plain line for an error answer, marked unsure unless it proves nothing was written."""
        if 300 <= status < 400:
            return Problem("Salesforce sent this request to another address. Check SF_INSTANCE_URL.", stop=True)
        fault = tree(body)
        if fault is not None and fault.findtext(".//faultcode"):
            code = fault.findtext(".//faultcode").split(":")[-1]
            problem = explain(code, (fault.findtext(".//faultstring") or "").replace(f"{code}: ", "", 1))
            problem.unsure = code not in CLEAN_FAULTS  # every SOAP fault comes as HTTP 500
            return problem
        try:
            first = json.loads(body)[0]
            problem = explain(first["errorCode"], first.get("message") or "", first.get("fields") or ())
            problem.unsure = status >= 500 or status == 408
            return problem
        except (ValueError, LookupError, TypeError, AttributeError):
            return Problem(f"Salesforce couldn't answer (HTTP {status}). Try again later.", unsure=True)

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
        return {"org": new_id(r.findtext("organizationId"), "Organization"), "org_name": r.findtext("organizationName") or "",
                "user": new_id(r.findtext("userId"), "User")}

    def attach(self, deal, contact):
        """Put a contact on a deal. Returns the new contact role's id."""
        body = json.dumps({"OpportunityId": deal, "ContactId": contact}).encode()
        made = parsed(self._send("POST", f"/services/data/v{API}/sobjects/OpportunityContactRole", body,
                                 {"Content-Type": "application/json"}))
        return new_id(made.get("id"), "OpportunityContactRole")

    def detach(self, role):
        """Delete a contact role. The contact, the deal and the lead stay."""
        self._send("DELETE", f"/services/data/v{API}/sobjects/OpportunityContactRole/{role}")

    def convert(self, lead, account, deal, status):
        """Convert a lead into an account and deal that already exist. Returns the new contact's id.

        With opportunityId given, no deal is created. No owner is sent, so none is changed.
        """
        fields = {"accountId": account, "convertedStatus": status, "doNotCreateOpportunity": "false", "leadId": lead,
                  "opportunityId": deal, "overwriteLeadSource": "false", "sendNotificationEmail": "false"}
        inner = "".join(f"<{k}>{escape(v)}</{k}>" for k, v in fields.items())
        r = self.soap("convertLead", f"<leadConverts>{inner}</leadConverts>")
        if r.findtext("success") != "true":
            code = r.findtext("errors/statusCode")
            problem = explain(code or "UNKNOWN", r.findtext("errors/message") or "",
                              [f.text or "" for f in r.findall("errors/fields")])
            problem.unsure = r.findtext("success") != "false" or code in (None, "UNKNOWN_EXCEPTION", "SERVER_UNAVAILABLE")
            raise problem
        return new_id(r.findtext("contactId"), "Contact")

    def query(self, soql):
        """Every row of a query, across all its pages."""
        path = f"/services/data/v{API}/query?" + urllib.parse.urlencode({"q": soql})
        while path:
            page = parsed(self._send("GET", path))
            rows = page.get("records")
            if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
                raise not_an_answer()
            yield from rows
            path = page.get("nextRecordsUrl")

    def find(self, kind, fields, field, values, like=False):
        """Rows where a field is one of the values, or contains one of them. Long lists take several queries."""
        values, size, rows = sorted(set(values)), 50 if like else 100, {}
        for i in range(0, len(values), size):
            part = values[i:i + size]
            where = (" OR ".join(f"{field} LIKE {quote_like(v)}" for v in part) if like
                     else f"{field} IN ({', '.join(map(quote, part))})")
            for r in self.query(f"SELECT Id, {', '.join(fields)} FROM {kind} WHERE {where}"):
                if "Id" not in r:
                    raise not_an_answer()
                rows[r["Id"]] = r
        return list(rows.values())


def parsed(body):
    """The JSON object in an answer."""
    try:
        answer = json.loads(body)
    except ValueError:
        answer = None
    if not isinstance(answer, dict):
        raise not_an_answer()
    return answer


def new_id(value, kind):
    """An id Salesforce just gave us. Anything else is no answer, so after a write we have to look."""
    found = full_id(value, kind)
    if not found:
        raise not_an_answer()
    return found


def not_an_answer():
    return Problem("Salesforce sent something that isn't an answer. Check SF_INSTANCE_URL.", unsure=True)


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
        raise Problem("Set SF_INSTANCE_URL to your Salesforce address, like https://yourcompany.my.salesforce.com")
    if not token:
        raise Problem("Set SF_ACCESS_TOKEN to a Salesforce access token.")
    if re.search(r"[^\x21-\x7e]", token):
        raise Problem("SF_ACCESS_TOKEN has a space or line break inside it. Copy it again.")
    scheme, _, rest = url.partition("://")
    host = re.sub(r":\d+$", "", rest).strip("[]").lower()
    if scheme.lower() != "https" and not (scheme.lower() == "http" and host in LOCAL):
        raise Problem("SF_INSTANCE_URL has to start with https://, so your token is never sent in the clear.")
    port = re.search(r"(?<=:)\d+$", rest)
    label = r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?"
    if not re.fullmatch(rf"({label}\.)*{label}(:\d+)?|\[::1\](:\d+)?", rest, re.I | re.A) or port and int(port[0]) > 65535:
        raise Problem("SF_INSTANCE_URL should be only the address, like https://yourcompany.my.salesforce.com")
    if host.endswith(".lightning.force.com"):
        raise Problem("SF_INSTANCE_URL is the browser address. Use the one that ends in my.salesforce.com")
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


def columns_of(path):
    """The columns of a file that is there already, to tell whether this tool made it and may replace it."""
    with open(path, "rb") as f:
        header = f.readline().decode("utf-8-sig", "replace")
    return [c.strip().strip('"') for c in re.split("[,;\t]", header)]


def write_csv(path, header, rows):
    """Write next to the target, then swap it in, so a failure never leaves half a file.

    The mark utf-8-sig adds at the start is what makes Excel read accented names correctly.
    """
    tmp = path + ".part"
    try:
        with open(tmp, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f)
            w.writerow(header)
            w.writerows([safe_cell(v) for v in row] for row in rows)
        os.replace(tmp, path)
    except OSError as e:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise not_saved(path, e) from None


def not_saved(path, e):
    return Problem(f"Couldn't save {path}: {e.strerror or e}.", stop=True)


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
    for name, _, fields in EXPORTS:
        path = os.path.join(args.out, f"{name}.csv")
        if os.path.exists(path) and columns_of(path) != [f.replace(".", " ") for f in fields]:
            raise Problem(f"{path} is there already and isn't an export made by this tool. Use another folder.")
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
           "deal_amount", "account_id", "account_name", "contact_id", "contact_name", "matched_by", "why", "on_deal", "side_effects",
           "other_deals", "other_accounts",
           "same_email", "same_name", "on_deal_ids", "fills_lead_source", "org_id"]
STRENGTH = ("email", "email domain", "colleague's domain", "company name", "nothing")  # strongest first
STRONG = STRENGTH[:2]  # good enough to propose
PROPOSED, ASK, SKIPPED = "proposed", "needs a person", "skipped"


class World:
    """Everything Salesforce holds now about some leads and the deals they may belong on."""

    def __init__(self, sf, pairs):
        lead_ids, deal_ids = {a for a, _ in pairs}, {b for _, b in pairs}
        self.leads = by_id(sf.find("Lead", ["Name", "Email", "Company", "LeadSource", "CreatedDate", "IsConverted",
                                              "ConvertedContactId", "ConvertedOpportunityId"], "Id", lead_ids))
        fields = ["Name", "AccountId", "Account.Name", "Account.Website", "StageName", "Amount", "IsClosed", "IsWon",
                  "LeadSource", "OwnerId", "CreatedDate"]
        self.deals = by_id(sf.find("Opportunity", fields, "Id", deal_ids))
        account_ids = {d["AccountId"] for d in self.deals.values()} - {None}
        self.deals.update(by_id(sf.find("Opportunity", fields, "AccountId", account_ids)))
        roles = sf.find("OpportunityContactRole", ["OpportunityId", "ContactId", "Contact.Name", "Contact.Email"],
                        "OpportunityId", set(self.deals))
        emails = {lower(r["Email"]) for r in self.leads.values()} - {""}
        domains = {fa.domain(e) for e in emails} - {None}
        fields = ["Name", "Email", "AccountId", "CreatedDate"]
        contacts = by_id(sf.find("Contact", fields, "AccountId", {d["AccountId"] for d in self.deals.values()} - {None})
                         + sf.find("Contact", fields, "Email", emails)
                         + sf.find("Contact", fields, "Email", {"@" + d for d in domains}, like=True)).values()
        # Accounts that could be mistaken for the right one: same name, or same website.
        names = {r["Company"] for r in self.leads.values()} | {cell(d, "Account.Name") for d in self.deals.values()}
        sites = {site(cell(d, "Account.Website")) for d in self.deals.values()} | domains
        accounts = by_id(sf.find("Account", ["Name", "Website"], "Name", set(map(longest_word, names)) - {""}, like=True)
                         + sf.find("Account", ["Name", "Website"], "Website", sites - {""} - fa.FREE_MAIL, like=True)).values()

        self.deals_at = grouped(self.deals.values(), lambda d: d["AccountId"])
        self.roles_on = grouped(roles, lambda r: r["OpportunityId"])
        self.contacts_named = grouped(contacts, lambda c: (c["AccountId"], name_key(c["Name"])))
        self.deals_of_email = grouped(roles, lambda r: lower(cell(r, "Contact.Email")))
        self.deals_of_contact = grouped(roles, lambda r: r["ContactId"])
        self.contacts_with = grouped(contacts, lambda c: lower(c["Email"]))
        self.contacts_from = grouped(contacts, lambda c: fa.domain(c["Email"]))
        self.accounts_named = grouped(accounts, lambda a: fa.company_key(a["Name"]))
        self.accounts_at = grouped(accounts, lambda a: site(a["Website"]))

    def lookalikes(self, lead, deal):
        """Other accounts with the same company name or email domain as this lead or this deal's account."""
        dom = fa.domain(lead["Email"])
        names = {fa.company_key(lead["Company"]), fa.company_key(cell(deal, "Account.Name"))}
        sites = {dom, site(cell(deal, "Account.Website"))} - fa.FREE_MAIL
        found = {a["Id"] for n in names for a in self.accounts_named.get(n, ())}
        found |= {a["Id"] for s in sites for a in self.accounts_at.get(s, ())}
        found |= {c["AccountId"] for c in self.contacts_from.get(dom, []) + self.contacts_with.get(lower(lead["Email"]), [])}
        return sorted(found - {deal["AccountId"], None})

    def candidates(self, lead, listed):
        """The live deals this lead could go on: the listed ones, and others on the same accounts.

        A deal won before the lead came in can't have come from the lead, so it doesn't count.
        """
        accounts = {self.deals[d]["AccountId"] for d in listed if not self.dead(d)}
        found = [d["Id"] for a in accounts for d in self.deals_at[a] if d["Id"] not in listed
                 and (not d["IsClosed"] or d["IsWon"] and d["CreatedDate"][:10] >= lead["CreatedDate"][:10])]
        return list(listed) + sorted(found)

    def dead(self, deal_id):
        """Why nobody should be put on this deal, or None."""
        deal = self.deals.get(deal_id)
        if not deal:
            return "The deal was deleted, or you can't see it."
        if deal["IsClosed"] and not deal["IsWon"]:
            return "The deal was lost."
        if not deal["AccountId"]:
            return "The deal has no account, so there is nothing to match on."
        return None

    def already_on(self, lead, deal_ids):
        """The first of these deals this lead is on, by its email, its contact or its conversion."""
        roles = self.deals_of_email.get(lower(lead["Email"]), []) + self.deals_of_contact.get(lead["ConvertedContactId"], [])
        on = {r["OpportunityId"] for r in roles} | {lead["ConvertedOpportunityId"]}
        return next((d for d in deal_ids if d in on), None)

    def people_on(self, deal_id):
        """Everyone on a deal, by contact id, as name and email."""
        out = {}
        for r in self.roles_on.get(deal_id, ()):
            name, email = cell(r, "Contact.Name"), cell(r, "Contact.Email")
            out[r["ContactId"]] = clean(f"{name or 'no name'} ({email or 'no email'})" if name or email
                                        else f"can't be read ({r['ContactId']})")
        return out

    def namesakes(self, lead, deal, own):
        """Contacts who may be this person under another email: what to say, and the ids of them and their roles here.

        `own` is the contact the row uses.
        """
        on_deal = grouped(self.roles_on.get(deal["Id"], ()), lambda r: r["ContactId"])
        named = self.contacts_named.get((deal["AccountId"], name_key(lead["Name"])), ())
        people = {c["Id"]: (c["Name"], c["Email"]) for c in named}
        people.update({r["ContactId"]: (cell(r, "Contact.Name"), cell(r, "Contact.Email")) for r in self.roles_on.get(deal["Id"], ())})
        twice = "they would be on the deal twice" if own else "converting would make a second contact"
        said, ids = [], []
        for contact, (name, email) in people.items():
            on = on_deal.get(contact, [])
            same = same_name(name, lead["Name"])
            if contact == own:
                continue
            if on and not name and not email:
                said.append(f"The deal has a contact you can't read ({contact}), who may be this person. Ask someone who can see "
                            f"that contact. If it is, leave this row blank: {twice}.")
            elif same or on and share_last_name(name, lead["Name"]):
                if on:
                    then = f"leave this row blank: {twice}"
                elif own:
                    then = f"they have two contacts, and this row puts {own} on the deal"
                else:
                    then = f"leave this row blank and add that contact to the deal by hand: {twice}"
                said.append(f"{name} ({contact}, {email or 'no email'}) has the same {'name' if same else 'last name'} and is "
                            f"{'already on this deal' if on else 'on this account, but not on this deal'}. "
                            f"If that's the same person, {then}.")
            else:
                continue
            ids += [contact] + [r["Id"] for r in on]
        return said, ids

    def match(self, lead, deal):
        """How this lead ties to the deal's account: (matched by, why, contacts there with its email)."""
        dom, account = fa.domain(lead["Email"]), deal["AccountId"]
        same = [c for c in self.contacts_with.get(lower(lead["Email"]), ()) if c["AccountId"] == account]
        if same:
            return ("email", "The lead's email is the email of a contact on this account.",
                    sorted(same, key=lambda c: (not same_name(c["Name"], lead["Name"]), c["CreatedDate"])))
        if dom and site(cell(deal, "Account.Website")) == dom:
            return "email domain", "The lead's work email matches the account's website.", []
        if any(c["AccountId"] == account for c in self.contacts_from.get(dom, ())):
            return "colleague's domain", ("The lead's email domain is also that of a contact on this account, but not the account's "
                                          "website. Check that it's a company's domain, not an email provider's."), []
        name = fa.company_key(lead["Company"])
        if name and name == fa.company_key(cell(deal, "Account.Name")):
            return "company name", "Only the company name matches.", []
        return "nothing", "Nothing in Salesforce ties this person to this account.", []


def grouped(rows, key):
    """Rows by a key, leaving out rows where the key is blank."""
    out = {}
    for r in rows:
        k = key(r)
        if k:
            out.setdefault(k, []).append(r)
    return out


def by_id(rows):
    return {r["Id"]: r for r in rows}


def lower(text):
    return (text or "").strip().lower()


def plain(name):
    """A person's name without case or accents."""
    text = unicodedata.normalize("NFKD", (name or "").casefold().translate(NO_ACCENT))
    return "".join(c for c in text if not unicodedata.combining(c))


NO_ACCENT = str.maketrans({"\u00f8": "o", "\u0142": "l", "\u0111": "d", "\u0131": "i"})  # letters that don't split into a letter and an accent


def name_key(name):
    """A person's name to compare, however it was typed."""
    return re.sub(r"[\W_]+", "", plain(name))


def same_name(a, b):
    """Whether two people have the same name, however it was typed. A name with nothing in it to compare is nobody's."""
    return bool(name_key(a)) and name_key(a) == name_key(b)


def share_last_name(a, b):
    """Whether the last name of one is among the names after the first of the other. Two-part names may be typed as one."""
    def after_first(name):
        words = re.findall(r"[^\W_]+", re.sub("['\u2018\u2019`]", "", plain(name)))
        while len(words) > 1 and words[-1] in ("jr", "sr", "ii", "iii", "iv"):
            words.pop()
        words = words[1:] or words
        return words[-1:], words + [x + y for x, y in zip(words, words[1:])]
    (last_a, all_a), (last_b, all_b) = after_first(a), after_first(b)
    return bool(set(last_a) & set(all_b) or set(last_b) & set(all_a))


def longest_word(name):
    """The word of a company name to search on, leaving out Inc, LLC and the like."""
    return max(re.findall(r"[^\W_]+", fa.CO_SUFFIX.sub(" ", lower(name))), key=len, default="")


def site(url):
    """The domain of a website address, however it was typed. Blank if it can't be read as one."""
    url = lower(url)
    try:
        host = urllib.parse.urlsplit(url if "//" in url else "//" + url).hostname or ""
    except ValueError:
        return ""
    return host[4:] if host.startswith("www.") else host


def amount(value):
    return "" if value is None else f"{value:.2f}".removesuffix(".00")


def listed_people(people):
    """The people on a deal as one cell of the plan, the first ten by name."""
    names = sorted(people.values(), key=lambda p: (p.startswith("can't be read ("), p.lower()))
    return "; ".join(names[:10] + ([f"and {len(names) - 10} more"] if len(names) > 10 else [])) or "nobody you can see"


def plan_lead(world, lead_id, listed):
    """The plan rows for one lead: one for each live deal it could go on, or a skipped row saying why not."""
    lead = world.leads.get(lead_id)
    if not lead:
        return [skipped_row(world, lead_id, d, "The lead was deleted, or you can't see it.") for d in listed]
    deals = world.candidates(lead, listed)
    on = world.already_on(lead, deals)
    if on:
        why = f"Already on the deal {world.deals[on]['Name']} ({on})."
        return [skipped_row(world, lead_id, d, why, on) for d in listed]
    if lead["IsConverted"]:
        why = (f"Already converted, and its contact ({lead['ConvertedContactId'] or 'none'}) is not on this deal. "
               "Add that contact to the deal by hand.")
        return [skipped_row(world, lead_id, d, why) for d in listed]
    live = [d for d in deals if not world.dead(d)]
    return ([plan_row(world, lead_id, d, [o for o in live if o != d]) for d in live]
            + [skipped_row(world, lead_id, d, world.dead(d)) for d in deals if d not in live])


def base_row(world, lead_id, deal_id):
    """What the plan shows about a lead and a deal, as far as they still exist."""
    lead, deal = world.leads.get(lead_id) or {}, world.deals.get(deal_id) or {}
    people = world.people_on(deal_id)
    return {"approve": "", "lead_id": lead_id, "lead_name": lead.get("Name"), "email": lead.get("Email"),
            "company": lead.get("Company"), "deal_id": deal_id, "deal_name": deal.get("Name"),
            "deal_stage": deal.get("StageName"), "deal_amount": amount(deal.get("Amount")),
            "account_id": deal.get("AccountId"), "account_name": cell(deal, "Account.Name"),
            "on_deal": listed_people(people) if deal else None, "on_deal_ids": " ".join(sorted(people)), "people": people}


def skipped_row(world, lead_id, deal_id, why, on=None):
    """`on` is the deal this person is already on, if that is the reason."""
    return {**base_row(world, lead_id, deal_id), "status": SKIPPED, "why": why, "on": on}


def plan_row(world, lead_id, deal_id, others):
    lead, deal = world.leads[lead_id], world.deals[deal_id]
    how, why, same = world.match(lead, deal)
    contact = same[0] if same else None
    ask = []  # what a person has to settle
    if others:
        ask.append(f"There are {len(others) + 1} live deals this person could go on. Approve one at most.")
    lookalikes = world.lookalikes(lead, deal)
    if lookalikes:
        ask.append(f"Another account shares this company name or email ({', '.join(lookalikes)}). "
                   "Check this is the right one.")
    if contact and not same_name(contact["Name"], lead["Name"]):
        ask.append(f"That contact is {contact['Name']} ({contact['Id']}), not {lead['Name']}. Approving puts {contact['Name']} "
                   "on the deal. If they are two people sharing an address, leave this row blank.")
    if len(same) > 1:
        alike = sum(same_name(c["Name"], lead["Name"]) for c in same)
        ask.append(f"{len(same)} contacts on this account have this email. This row uses {contact['Name']} ({contact['Id']}), "
                   + ("the one with the lead's name." if alike == 1 else "the oldest with the lead's name." if alike else "the oldest."))
    elsewhere = [c["Id"] for c in world.contacts_with.get(lower(lead["Email"]), ()) if c["AccountId"] != deal["AccountId"]]
    if elsewhere and not contact:
        ask.append(f"This person is already a contact somewhere else ({', '.join(elsewhere)}). "
                   "Converting would make a second contact.")
    said, namesakes = world.namesakes(lead, deal, contact and contact["Id"])
    ask += said
    on = len(world.people_on(deal_id))
    check = [f"The deal already has {on} {'person' if on == 1 else 'people'} on it. Check the on_deal column first: if this lead is "
             "there under another name or email, leave this row blank."] if on and not contact else []
    fills = lead["LeadSource"] if not contact and not deal["LeadSource"] else None
    if contact:
        effects = "Can be undone. The lead itself stays open."
    else:
        effects = "Converts the lead, which can't be undone, and makes a new contact on this account."
        if fills:
            effects += f" The deal's lead source is blank and will be filled with '{fills}'."
    return {**base_row(world, lead_id, deal_id), "status": PROPOSED if how in STRONG and not ask else ASK,
            "action": "attach" if contact else "convert", "contact_id": contact and contact["Id"],
            "contact_name": contact and contact["Name"], "matched_by": how,
            "why": " ".join([why] + check + ask), "side_effects": effects, "other_deals": " ".join(others),
            "other_accounts": " ".join(lookalikes), "fills_lead_source": fills,
            "same_name": " ".join(sorted(namesakes)),
            "same_email": " ".join(sorted(c["Id"] for c in world.contacts_with.get(lower(lead["Email"]), ())))}


def read_csv(path, needs, hint):
    """The rows of a CSV file as (line number, row), checked for the columns we need."""
    with open(path, newline="", encoding="utf-8-sig") as f:
        try:
            header = f.readline()
            f.seek(0)
            reader = csv.DictReader(f, delimiter=max(",;\t", key=header.count))  # Excel uses ; in much of Europe
            missing = [c for c in needs if c not in (reader.fieldnames or [])]
            if missing:
                raise Problem(f"{path} has no {missing[0]} column. {hint}")
            return [(reader.line_num, row) for row in reader
                    if any((v if isinstance(v, str) else "".join(v or ())).strip() for v in row.values())]
        except UnicodeDecodeError:
            raise Problem(f"{path} was saved in an older text format. Save it again as CSV UTF-8.") from None


def read_list(path):
    """The (lead id, deal id) pairs in one of the report's lists."""
    pairs = []
    for line, row in read_csv(path, ["lead_id", "deal_id"], "Use hand_raisers_off_deal.csv or stranded_leads.csv."):
        pair = full_id(row["lead_id"], "Lead"), full_id(row["deal_id"], "Opportunity")
        if None in pair:
            raise Problem(f"{path} line {line}: these aren't Salesforce lead and deal ids. "
                                  "Lists made from a HubSpot export can't be used here.")
        pairs.append(pair)
    return pairs


def has_approvals(path):
    return os.path.exists(path) and any((row.get("approve") or "").strip() for _, row in read_csv(path, [], ""))


def cmd_plan(args):
    pairs = list(dict.fromkeys(pair for path in args.lists for pair in read_list(path)))
    if os.path.exists(args.out) and not {"approve", "lead_id", "deal_id", "org_id"} <= set(columns_of(args.out)):
        raise Problem(f"{args.out} is there already and isn't a plan made by this tool. Use another name.")
    if has_approvals(args.out):
        raise Problem(f"{args.out} already has approvals in it. Use another name, or delete it first.")
    sf = connect()
    me = sf.whoami()
    world = World(sf, pairs)
    listed = {}
    for lead_id, deal_id in pairs:
        listed.setdefault(lead_id, []).append(deal_id)
    rows = [row for lead_id, deals in listed.items() for row in plan_lead(world, lead_id, deals)]
    leads_of = {}  # apply writes only one of the rows for one person on one deal, so say so on each of them
    for r in rows:
        if r["status"] != SKIPPED and r["email"]:
            leads_of.setdefault((r["deal_id"], lower(r["email"])), []).append(r)
    for same in leads_of.values():
        for r in same:
            twins = [o["lead_id"] for o in same if o is not r]
            if twins:
                r["why"] += f" This person has another lead for this deal ({', '.join(twins)}). Approve one of them."
    write_csv(args.out, COLUMNS, ([me["org"] if c == "org_id" else r.get(c) for c in COLUMNS] for r in rows))
    count = Counter(r["status"] for r in rows)
    print(f"Plan for {clean(me['org_name'])}: " + ", ".join(f"{count[s]} {s}" for s in (PROPOSED, ASK, SKIPPED)) + ".")
    if not rows:
        print("Nobody in these lists, so there is nothing to approve.")
        return 0
    print(f"Open {args.out}, type yes in the approve column of the rows you want, save it, then run apply.")
    return 0


# --- the undo record -----------------------------------------------------------------------------------------

class UndoLog:
    """One JSON line before each write and more after it, each forced to disk. Ids only, no names or emails.

    Lines with the same id describe the same write, and later ones add to earlier ones. `state` goes from
    writing to done or not written, and from done to undone.
    """

    def __init__(self, path, org):
        self.path, self.org, self.entries, self.damaged = path, org, {}, 0
        new = not os.path.exists(path)
        self.f = os.fdopen(os.open(path, os.O_RDWR | os.O_APPEND | os.O_CREAT, 0o600), "a+", encoding="utf-8", errors="replace")
        try:
            self._lock()
            self.f.seek(0)
            line, cut, junk = "\n", [], 0
            for line in self.f:
                text = line.strip("\ufeff\r\n")  # a text editor may have added these
                try:
                    e = json.loads(text)
                    self.entries.setdefault(e["id"], {}).update(e)
                except (ValueError, KeyError, TypeError):
                    start = '{"id": "'
                    if text.startswith(start) or text and start.startswith(text):
                        cut.append(text[len(start):].split('"')[0])
                    else:
                        junk += bool(text)
            if junk and not self.entries:
                raise Problem(f"{path} isn't an undo record made by this tool.")
            if not line.endswith("\n"):
                self.f.write("\n")
            if any(e.get("org", org) != org for e in self.entries.values()):
                raise Problem(f"{path} belongs to another Salesforce org. Use --undo-file with a new name.")
            # A crash can cut a line short. If the write it belongs to is still known, the rest is worked out by looking.
            self.damaged = junk + sum(not c or not any(str(i).startswith(c) for i in self.entries) for c in cut)
            for eid in [i for i, e in self.entries.items() if not sound(e)]:
                del self.entries[eid]
                self.damaged += 1
            if self.damaged:
                print(f"{self.damaged} {'record' if self.damaged == 1 else 'records'} in {path} can't be read, so a write may be "
                      "missing from it. Check the deals you approved by hand.")
            if new:
                sync_folder(path)
        except BaseException:
            self.close()
            raise

    def _lock(self):
        if fcntl:
            try:
                fcntl.flock(self.f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise Problem(f"Another run is already running with {self.path}. Wait for it to finish.") from None

    def write(self, eid, **fields):
        fields = {"id": eid, **fields, "at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")}
        try:
            self.f.write(json.dumps(fields) + "\n")
            self.f.flush()
            os.fsync(self.f.fileno())
        except OSError as e:
            raise not_saved(self.path, e) from None
        self.entries.setdefault(eid, {}).update(fields)

    def start(self, **fields):
        eid = uuid.uuid4().hex
        self.write(eid, state="writing", org=self.org, **fields)
        return eid

    def settle(self, sf, user):
        """Finish the records an earlier run left open, by looking at what Salesforce has now.

        Returns how many are still unknown. Each of those is printed with what to do about it.
        """
        open_ones = [i for i, e in self.entries.items() if e["state"] == "writing"]
        count = Counter()
        for eid in open_ones:
            e, found, why = self.entries[eid], None, None
            over = dt.datetime.fromisoformat(e["at"]) + dt.timedelta(seconds=WAIT)
            early = dt.datetime.now(dt.timezone.utc) < over
            by_hand = (f"Or {f'wait until {over.astimezone():%H:%M} and then ' if early else ''}look at {sf.url}/{e['deal']} "
                       "yourself. If you know how it ended, run apply with --undo-file and a new name.")
            if e["user"] != user:
                why = f"An unfinished run by another Salesforce user ({e['user']}) left this. Run it again as that user. {by_hand}"
            else:
                found = landed(sf, e)
                if not found and early:
                    why = ("An earlier run got no clear answer, and the write may still finish. "
                           f"Wait a few minutes, until {over.astimezone():%H:%M}, and run this again. {self.keep()}")
                elif not found:
                    why = no_telling(sf, e)
                    why = why and f"An earlier run got no clear answer. {why} Run it again as a user who can. {by_hand}"
            if why:
                count["unknown"] += 1
                print(f"UNKNOWN: lead {e['lead']} on deal {e['deal']}. {why}")
            else:
                count["found" if found else "not written"] += 1
                self.write(eid, **(found or {"state": "not written"}))
        if open_ones:
            print(f"An earlier run left {len(open_ones)} unfinished: {count['found']} found in Salesforce, "
                  f"{count['not written']} not written, {count['unknown']} unknown.")
        return count["unknown"]

    def keep(self):
        """What to say while a write is unknown. Another undo record knows nothing of it, so it would not wait."""
        return ("Keep using this undo record until it's settled, also if you move the plan or make it again: "
                f'apply ... --undo-file "{os.path.abspath(self.path)}"')

    def close(self):
        with contextlib.suppress(OSError):  # each line was already saved, or its failure was already said
            self.f.close()


def sound(e):
    """Whether everything the tool needs from an undo record is there and makes sense."""
    ids = {"org": "Organization", "user": "User", "lead": "Lead", "deal": "Opportunity"}
    ended = e.get("state") in ("done", "undone")
    if e.get("action") == "attach" or ended:
        ids["contact"] = "Contact"
    if e.get("action") == "attach" and ended:
        ids["role"] = "OpportunityContactRole"
    try:
        return (e["state"] in ("writing", "done", "not written", "undone") and e["action"] in ("attach", "convert")
                and all(e[k] and e[k] == full_id(e[k], kind) for k, kind in ids.items())
                and dt.datetime.fromisoformat(e["at"]).tzinfo is not None)
    except (KeyError, TypeError, ValueError):
        return False


def landed(sf, entry):
    """Whether what a write asked for is there now. Returns what to record, or None.

    `found` marks a record finished by looking. The same user may have done it by hand, so undo won't delete it.
    """
    if entry["action"] == "attach":
        for r in sf.query("SELECT Id, Role, IsPrimary FROM OpportunityContactRole WHERE OpportunityId = " + quote(entry["deal"])
                          + f" AND ContactId = {quote(entry['contact'])} AND CreatedById = {quote(entry['user'])}"):
            return {"state": "done", "found": True, "role": r["Id"], "role_name": r["Role"], "primary": r["IsPrimary"]}
    else:
        for r in sf.query(f"SELECT ConvertedContactId FROM Lead WHERE Id = {quote(entry['lead'])}"
                          f" AND ConvertedOpportunityId = {quote(entry['deal'])}"):
            return {"state": "done", "found": True, "contact": r["ConvertedContactId"]}
    return None


HIDDEN = "The {} was deleted, or you can't see it, so there is no telling."


def unreadable(sf, kind, rid):
    """Why finding nothing under a deal or a lead proves nothing, or None if this user can read that record."""
    if sf.find(kind, ["Name"], "Id", [rid]):
        return None
    return HIDDEN.format("deal" if kind == "Opportunity" else "lead")


def no_telling(sf, entry):
    """Why not finding what a write made doesn't prove it isn't there, or None if it does."""
    if entry["action"] == "convert":
        return unreadable(sf, "Lead", entry["lead"])
    why = unreadable(sf, "Opportunity", entry["deal"])
    if not why and not any(sf.query("SELECT Id FROM OpportunityContactRole LIMIT 1")):
        why = "You can't see any contact roles, or your org has none yet, so there is no telling."
    return why


def sync_folder(path):
    """Make a new file's name survive a power cut, where the system allows it."""
    if os.name == "posix":
        folder = os.open(os.path.dirname(os.path.abspath(path)), os.O_RDONLY)
        try:
            os.fsync(folder)
        finally:
            os.close(folder)


# --- apply ---------------------------------------------------------------------------------------------------

def read_plan(path, org):
    """The approved rows of a plan, after checking the whole plan was made for this org."""
    rows = [row for _, row in check_plan(path, org)]
    approved = [r for r in rows if (r["approve"] or "").strip().lower() == "yes"]
    odd = sum(1 for r in rows if (r["approve"] or "").strip() and r not in approved)
    if odd:
        print(f"{odd} rows have something else in approve and were left out: only the word yes counts.")
    return approved


def check_plan(path, org):
    lines = read_csv(path, COLUMNS, "Use the file that plan wrote. If it came from an older version, run plan again.")
    for line, row in lines:
        if not row["org_id"]:
            raise Problem(f"{path} line {line} is missing its org_id. It may have been cut short. Run plan again.")
        if row["org_id"] != org:
            raise Problem(f"{path} line {line} was planned for another Salesforce org. Run plan again on this one.")
        for column, kind in (("lead_id", "Lead"), ("deal_id", "Opportunity")):
            if full_id(row[column], kind) != row[column]:
                raise Problem(f"{path} line {line}: {column} is damaged. Run plan again.")
    return lines


def converted_status(sf, wanted):
    """The lead status this org uses for converted leads: the first one, or the one asked for."""
    names = [r["MasterLabel"] for r in sf.query("SELECT MasterLabel FROM LeadStatus WHERE IsConverted = true ORDER BY SortOrder")]
    if not names:
        raise Problem("Your org has no lead status marked as converted, so leads can't be converted.")
    if wanted and wanted not in names:
        raise Problem(f"'{wanted}' isn't a converted lead status in your org. Choose from: {', '.join(names)}")
    return wanted or names[0]


SHOWN = ["lead_name", "email", "company", "action", "contact_id", "contact_name", "deal_name", "deal_stage", "deal_amount", "account_id",
         "account_name"]


LEFT_ALONE = {"OwnerId": "owner", "StageName": "stage", "Amount": "amount"}


def changes(row, live, ours):
    """What is different now from what the person approved. Only things that matter to the approval count.

    `ours` are the contacts that other approved rows of this plan put on the deal. They are no surprise to the reader.
    """
    out = []
    for c in SHOWN:
        was, now = (row[c] or "").strip(), safe_cell(live[c]).strip()
        same = fa.money(was) == fa.money(now) and bool(was) == bool(now) if c == "deal_amount" else was == now
        if not same:
            out.append(f"{c.replace('_', ' ')} was '{was}', now '{now}'")
    if row["matched_by"] not in STRENGTH or STRENGTH.index(live["matched_by"]) > STRENGTH.index(row["matched_by"]):
        out.append(f"matched by was '{row['matched_by']}', now '{live['matched_by']}'")
    for c, what in (("other_deals", "there is a new live deal"), ("other_accounts", "another account now looks the same"),
                    ("same_email", "there is another contact with this email"),
                    ("same_name", "someone who may be this person is now on the deal or the account")):
        new = set(live[c].split()) - set((row[c] or "").split())
        if new:
            out.append(f"{what} ({', '.join(sorted(new))})")
    seen = set((row["on_deal_ids"] or "").split())
    people = {c: text for c, text in live["people"].items() if c in seen or c not in ours}
    new, gone = sorted(people[c] for c in set(people) - seen), sorted(seen - set(people))
    was, now = (row["on_deal"] or "").strip(), safe_cell(listed_people(people)).strip()
    if new:
        out.append(f"now on the deal: {'; '.join(new)}")
    if gone:
        out.append(f"no longer on the deal: {', '.join(gone)}")
    if not new and not gone and was != now:
        out.append(f"the people on the deal were '{was}', now '{now}'")
    if live["fills_lead_source"] and safe_cell(live["fills_lead_source"]) != row["fills_lead_source"]:
        out.append(f"it would now fill the deal's lead source with '{live['fills_lead_source']}'")
    return out


def apply_row(sf, log, user, row, status, yes):
    """Do one approved row. Returns what happened, as a kind to count and words to print.

    `yes` is every approved (lead, deal) of this plan.
    """
    world = World(sf, [(row["lead_id"], row["deal_id"])])
    live = next(r for r in plan_lead(world, row["lead_id"], [row["deal_id"]]) if r["deal_id"] == row["deal_id"])
    if live.get("on") == row["deal_id"]:
        return "already done", "already done"
    if live["status"] == SKIPPED:
        raise Problem(live["why"])
    if row["status"] == SKIPPED:
        raise Problem("The plan skipped this row. Run plan again.")
    ours = {e["contact"] for e in log.entries.values()
            if e["state"] == "done" and e["deal"] == live["deal_id"] and (e["lead"], e["deal"]) in yes}
    changed = changes(row, live, ours)
    if changed:
        raise Problem(f"Changed since the plan: {'; '.join(changed)}. Run plan again.")
    for e in log.entries.values():  # role_name is recorded the first time a role is seen
        if e["state"] == "done" and e.get("role") and "role_name" not in e and (e["deal"], e["contact"]) == (
                live["deal_id"], live["contact_id"]):
            raise Problem(f"An earlier run added this person (contact role {e['role']}), but it has never shown. Your user may "
                          f"not be allowed to see it. Check it by hand at {sf.url}/{e['deal']}")
    if live["action"] == "convert" and not status:
        return "waiting", "waiting. This one converts a lead, which can't be undone. Add --convert-leads to run it."
    entry = log.start(action=live["action"], user=user, lead=live["lead_id"], deal=live["deal_id"],
                      account=live["account_id"], contact=live["contact_id"])
    try:
        if live["action"] == "convert":
            done = {"state": "done", "contact": sf.convert(live["lead_id"], live["account_id"], live["deal_id"], status)}
        else:
            done = {"state": "done", "role": sf.attach(live["deal_id"], live["contact_id"])}
    except Problem as e:
        if not e.unsure:
            log.write(entry, state="not written")
            raise
        try:
            done = landed(sf, log.entries[entry])
        except Problem:
            done = None
        if not done:
            raise Unknown(f"{str(e).rstrip('.')}. The write may or may not have happened, and may still finish. "
                          "Wait a few minutes and run apply again. It looks before it writes. "
                          "If the same row fails again, clear its yes and carry on with the others.") from None
    try:
        log.write(entry, **done)
    except Problem as e:
        raise Unknown(f"Salesforce made the change, but it isn't in the undo record. {e} "
                      "Run the same command again once that is fixed. It looks before it writes.") from None
    try:
        roles, twins = roles_of(sf, log.entries[entry], live)
        for r in roles:
            if r["Id"] == log.entries[entry].get("role"):  # as it was made, so undo can tell if someone changes it later
                log.write(entry, role_name=r["Role"], primary=r["IsPrimary"])
        wrong = read_back(sf, roles, twins, world.deals[live["deal_id"]])
        if not wrong and not done.get("found"):
            log.write(entry, verified=True)
    except Problem as e:
        wrong = [str(e).rstrip(".")]
    if wrong:
        return "not verified", f"WRITTEN BUT NOT VERIFIED: {'; '.join(wrong)}."
    if done.get("found"):
        return "found", (f"{live['action']}ed, found by looking because Salesforce gave no clear answer"
                         + ("" if live["action"] == "convert" else ". Someone may have added it by hand, so undo will leave it to you"))
    return "written", f"{live['action']}ed and verified"


def roles_of(sf, entry, live):
    """This person's contact roles on the deal, also under a second contact with the same email, and the roles of people
    with the same name who weren't on it when the row was checked."""
    rows = sf.find("OpportunityContactRole", ["ContactId", "Contact.Name", "Contact.Email", "Role", "IsPrimary"], "OpportunityId",
                   [entry["deal"]])
    email = lower(live["email"])
    mine = [r for r in rows if r["ContactId"] == entry["contact"] or email and lower(cell(r, "Contact.Email")) == email]
    twins = [r for r in rows if r not in mine and r["ContactId"] not in live["people"]
             and any(same_name(cell(r, "Contact.Name"), n) for n in (live["lead_name"], live["contact_name"]))]
    return mine, twins


def read_back(sf, roles, twins, before):
    """What is wrong after a write. Empty means the person is on the deal and nothing else on it moved."""
    now = sf.find("Opportunity", list(LEFT_ALONE), "Id", [before["Id"]])
    if not now:
        return [HIDDEN.format("deal").rstrip(".")]
    wrong = [] if roles else ["the person does not show on the deal (if you can't see its contact roles, they may already have been on it)"]
    if len(roles) > 1:
        wrong.append(f"the person is on the deal {len(roles)} times (contact roles {', '.join(r['Id'] for r in roles)}). Someone "
                     f"or another run added them at the same moment. Remove the extra one by hand at {sf.url}/{before['Id']}")
    wrong += [f"{cell(r, 'Contact.Name')} ({r['ContactId']}, {cell(r, 'Contact.Email') or 'no email'}) was added to the deal at the "
              f"same moment and has the same name. If that's the same person, take one of them off by hand at {sf.url}/{before['Id']}"
              for r in twins]
    wrong += [f"the deal's {name} changed, probably by automation in your org" for field, name in LEFT_ALONE.items()
              if now[0].get(field) != before[field]]
    return wrong


def cmd_apply(args):
    sf = connect()
    me = sf.whoami()
    approved = read_plan(args.plan, me["org"])
    if not approved:
        print("No rows are approved, so nothing was written.")
        return 0
    status = converted_status(sf, args.converted_status) if args.convert_leads else None
    log = UndoLog(args.undo_file or os.path.join(os.path.dirname(args.plan), "undo.jsonl"), me["org"])
    try:
        if log.settle(sf, me["user"]):
            print("Nothing was written.")
            return 1
        return apply_rows(sf, log, me["user"], approved, status) or int(log.damaged > 0)
    finally:
        log.close()


KINDS = ("written", "found", "not verified", "unknown", "already done", "waiting", "not done")


def apply_rows(sf, log, user, approved, status):
    deals = {}
    for row in approved:
        deals.setdefault(row["lead_id"], set()).add(row["deal_id"])
    count, seen, yes = Counter(), set(), {(row["lead_id"], row["deal_id"]) for row in approved}
    for i, row in enumerate(approved):
        stop = False
        try:
            if len(deals[row["lead_id"]]) > 1:
                raise Problem(f"This person has {len(deals[row['lead_id']])} deals approved. Keep the yes on one of them.")
            person = {(row["deal_id"], who) for who in (lower(row["email"]), row["contact_id"], row["lead_id"]) if who}
            if person & seen:
                raise Problem("This is the same person as a row above, on the same deal. Clear the yes on one of them.")
            seen |= person
            kind, words = apply_row(sf, log, user, row, status, yes)
        except Unknown as e:
            kind, words, stop = "unknown", f"UNKNOWN. {e} {log.keep()}", e.stop
        except Problem as e:
            kind, words, stop = "not done", f"NOT DONE. {e}", e.stop
        count[kind] += 1
        who = f", as contact {row['contact_name']} ({row['contact_id']})" if row["contact_id"] else ""
        print(clean(f"{row['lead_name']}{who} -> {row['deal_name']}: {words}"))
        if stop:
            left = len(approved) - i - 1
            print(f"Stopped here. {left} {'row was' if left == 1 else 'rows were'} not tried.")
            break
    print(", ".join(f"{count[k]} {k}" for k in KINDS) + ".")
    if sum(count[k] for k in KINDS[:4]):
        print(f"Undo record: {log.path}")
    if sum(count[k] for k in KINDS[:3]):
        print("Run export and the report again to see the change.")
    return 1 if count["not done"] or count["not verified"] or count["unknown"] else 0


# --- undo ----------------------------------------------------------------------------------------------------

def find_role(sf, role):
    rows = sf.find("OpportunityContactRole", ["OpportunityId", "ContactId", "Role", "IsPrimary"], "Id", [role])
    return rows[0] if rows else None


def undo_one(sf, e):
    """Take one person off a deal again. Returns what happened, as a kind to count and words to print."""
    how = (f"Run undo again as someone who can, or look at {sf.url}/{e['deal']} yourself. If the deal was deleted, or the "
           "contact isn't on it, there is nothing left to undo.")
    now = find_role(sf, e["role"])
    if not now:
        blind = no_telling(sf, e)
        if blind:
            raise Problem(f"{blind} {how}")
        return "already gone", "already gone"
    if e.get("found"):
        return "left for you", (f"LEFT FOR YOU. Salesforce never confirmed that this tool added contact role {e['role']}, so "
                                f"someone may have added it by hand. Check it at {sf.url}/{e['deal']}")
    if (now["OpportunityId"], now["ContactId"], now["Role"], now["IsPrimary"]) != (
            e["deal"], e["contact"], e.get("role_name"), e.get("primary", False)):
        raise Problem("The contact role was changed since, so someone may be using it. Left alone.")
    try:
        sf.detach(e["role"])
    except Problem as p:
        blind = p.unsure and unreadable(sf, "Opportunity", e["deal"])
        if blind:
            raise Problem(f"{p} {blind} {how}") from None
        if not p.unsure:
            raise
    if find_role(sf, e["role"]):
        raise Problem("Salesforce still shows the contact on the deal. Run undo again.")
    return "removed", "removed"


def cmd_undo(args):
    if not os.path.exists(args.file):
        raise Problem(f"There is no file {args.file}")
    sf = connect()
    me = sf.whoami()
    log = UndoLog(args.file, me["org"])
    try:
        unknown = log.settle(sf, me["user"])
        made = [(i, e) for i, e in log.entries.items() if e["state"] == "done"]
        count, unsaved, names = Counter(), False, {}
        with contextlib.suppress(Problem):  # the record holds only ids, and undo works without the names
            names = by_id(sf.find("Contact", ["Name"], "Id", {e["contact"] for _, e in made}))
        for eid, e in made:
            who = f"contact {names[e['contact']]['Name']} ({e['contact']})" if e["contact"] in names else f"contact {e['contact']}"
            if e["action"] == "convert":
                print(clean(f"lead {e['lead']}: converted to {who} on deal {e['deal']}. This can't be undone."))
                continue
            stop = False
            try:
                kind, words = undo_one(sf, e)
            except Problem as p:
                kind, words, stop = "not done", f"NOT DONE. {p}", p.stop
            if kind in ("removed", "already gone"):
                try:
                    log.write(eid, state="undone")
                except Problem as p:
                    words, stop = f"{words.capitalize()}, but that couldn't be saved. Run undo again. {p}", True
                    unsaved = True
            count[kind] += 1
            print(clean(f"{who} on deal {e['deal']}: {words}"))
            if stop:
                break
    finally:
        log.close()
    if count:
        print(", ".join(f"{count[k]} {k}" for k in ("removed", "already gone", "left for you", "not done")) + ".")
    elif not log.entries and not log.damaged:
        print(f"{args.file} has no writes in it, so there is nothing to undo.")
    elif not unknown and not log.damaged:
        print("Nothing left to undo.")
    return 1 if count["not done"] or count["left for you"] or unsaved or unknown or log.damaged else 0


# --- command line --------------------------------------------------------------------------------------------

def parser():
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
    c = sub.add_parser("apply", help="write the rows you approved")
    c.add_argument("plan", metavar="PLAN.csv")
    c.add_argument("--convert-leads", action="store_true", help="also run approved conversions, which can't be undone")
    c.add_argument("--converted-status", metavar="NAME", help="lead status to convert to (default: your org's first one)")
    c.add_argument("--undo-file", metavar="FILE", help="where to keep the undo record (default: undo.jsonl next to the plan)")
    c.set_defaults(run=cmd_apply)
    c = sub.add_parser("undo", help="take the people apply attached off their deals again")
    c.add_argument("file", metavar="UNDO.jsonl")
    c.set_defaults(run=cmd_undo)
    return p


def main(argv=None):
    fa.any_name_prints()
    args = parser().parse_args(argv)
    try:
        return args.run(args)
    except Problem as e:
        print(e, file=sys.stderr)
    except KeyboardInterrupt:
        print("Stopped. Run the same command again to pick up where it left off.", file=sys.stderr)
        return 130
    except (OSError, csv.Error, UnicodeDecodeError) as e:
        name = getattr(e, "filename", None)
        print(clean(f"Couldn't use {name}: {e.strerror}" if name else f"Couldn't read or save a file: {e}"), file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
