#!/usr/bin/env python3
"""A small stand-in for Salesforce that runs on your own machine, for the demo and the tests.

It speaks the few parts of the real API that fix_deals.py uses. Records live in memory and are gone when it
stops. Every company and person in it is made up.

    python3 fake_salesforce.py

It prints two settings. Paste them into a second terminal and run the fix_deals.py commands there.
"""
import argparse
import datetime as dt
import json
import re
import socket
import threading
import time
import urllib.parse
import xml.etree.ElementTree as ET
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from xml.sax.saxutils import escape

API = "/services/data/v68.0"
SOAP = "/services/Soap/u/68.0"
NS = "urn:partner.soap.sforce.com"
PREFIX = {"Account": "001", "Contact": "003", "User": "005", "Opportunity": "006", "Lead": "00Q",
          "OpportunityContactRole": "00K", "Organization": "00D", "LeadStatus": "01J"}
STAMPS = {"CreatedDate": None, "CreatedById": None}
FIELDS = {
    "Account": {"Name": None, "Website": None, **STAMPS},
    "Contact": {"Name": None, "Email": None, "AccountId": None, **STAMPS},
    "Opportunity": {"Name": None, "AccountId": None, "StageName": "Discovery", "IsClosed": False, "IsWon": False,
                    "Amount": None, "LeadSource": None, "OwnerId": None, **STAMPS},
    "OpportunityContactRole": {"OpportunityId": None, "ContactId": None, "Role": None, "IsPrimary": False, **STAMPS},
    "Lead": {"Name": None, "Email": None, "Company": None, "LeadSource": None, "Status": "Open", "IsConverted": False,
             "ConvertedAccountId": None, "ConvertedContactId": None, "ConvertedOpportunityId": None,
             "LastActivityDate": None, "OwnerId": None, **STAMPS},
    "LeadStatus": {"MasterLabel": None, "IsConverted": False, "SortOrder": 0},
}
PARENTS = {"Opportunity": {"Account": "AccountId"}, "OpportunityContactRole": {"Contact": "ContactId"}}


class ApiError(Exception):
    def __init__(self, status, code, message, fields=()):
        super().__init__(message)
        self.status, self.code, self.message, self.fields = status, code, message, list(fields)


def suffix(id15):
    """The three check characters Salesforce adds to a 15-character id."""
    out = ""
    for i in range(0, 15, 5):
        out += "ABCDEFGHIJKLMNOPQRSTUVWXYZ012345"[sum(1 << k for k, c in enumerate(id15[i:i + 5]) if c.isupper())]
    return out


class Org:
    """The records of one made-up company's Salesforce."""

    def __init__(self, token="demo-token", number=1):
        self.token = token
        self.tables = {t: {} for t in FIELDS}
        self.counter = number * 1000000
        self.id = self.new_id("Organization")
        self.user_id = self.new_id("User")
        self.name = "Demo Org"
        self.hidden = set()  # kinds of record nobody can see, and (user, record) pairs from hide()
        self.add("LeadStatus", MasterLabel="Open", SortOrder=1)
        self.add("LeadStatus", MasterLabel="Qualified", SortOrder=2, IsConverted=True)

    def new_id(self, kind):
        self.counter += 1
        id15 = f"{PREFIX[kind]}{self.counter:012d}"
        return id15 + suffix(id15)

    def add(self, kind, **values):
        unknown = set(values) - set(FIELDS[kind])
        if unknown:
            raise ValueError(f"{kind} has no {unknown}")
        rid = self.new_id(kind)
        row = {"Id": rid, **FIELDS[kind], **values}
        if "CreatedDate" in row:
            row["CreatedDate"] = row["CreatedDate"] or now()
            row["CreatedById"] = row["CreatedById"] or self.user_id
        self.tables[kind][rid] = row
        return rid

    def get(self, kind, rid):
        return self.tables[kind].get(rid)

    def all(self, kind):
        return list(self.tables[kind].values())

    def hide(self, rid, user):
        """Keep one user from seeing one record. Hiding a deal hides its contact roles too."""
        self.hidden.add((user, rid))

    def sees(self, kind, row):
        """Whether the current user can see a record."""
        return kind not in self.hidden and not {(self.user_id, row["Id"]), (self.user_id, row.get("OpportunityId"))} & self.hidden


def now():
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000+0000")


# --- a small reader for the query language -------------------------------------------------------------------

TOKEN = re.compile(r"\s*(?:(?P<str>'(?:\\.|[^'\\])*')|(?P<op>!=|<=|>=|[=<>(),])|(?P<word>[A-Za-z_][\w.]*)|(?P<num>[\d][\w:.+-]*))")
UNESCAPE = {"n": "\n", "r": "\r", "t": "\t", "b": "\b", "f": "\f", "'": "'", '"': '"', "\\": "\\"}


def tokens(q):
    out, pos = [], 0
    q = q.rstrip()
    while pos < len(q):
        m = TOKEN.match(q, pos)
        if not m:
            raise ApiError(400, "MALFORMED_QUERY", f"unexpected token near: {q[pos:pos + 20]}")
        out.append((m.lastgroup, m.group(m.lastgroup)))
        pos = m.end()
    return out


def unescape(raw):
    def one(m):
        if m.group(1) not in UNESCAPE:
            raise ApiError(400, "MALFORMED_QUERY", f"invalid escape \\{m.group(1)}")
        return UNESCAPE[m.group(1)]
    return re.sub(r"\\(.)", one, raw[1:-1], flags=re.S)


def like(raw):
    """Turn a LIKE pattern into a regex: % and _ are wild unless escaped."""
    out = ""
    for esc, ch in re.findall(r"\\(.)|(.)", raw[1:-1], flags=re.S):
        if esc:
            out += re.escape(esc if esc in "%_" else UNESCAPE.get(esc, esc))
        else:
            out += {"%": ".*", "_": "."}.get(ch) or re.escape(ch)
    return re.compile(out, re.I | re.S)


class Query:
    def __init__(self, org, text):
        self.org, self.t, self.i = org, tokens(text), 0
        self.word("SELECT")
        self.fields = [self.next()[1]]
        while self.peek() == ",":
            self.next()
            self.fields.append(self.next()[1])
        self.word("FROM")
        self.kind = self.next()[1]
        if self.kind not in FIELDS:
            raise ApiError(400, "INVALID_TYPE", f"sObject type '{self.kind}' is not supported.")
        for f in self.fields:
            self.check(f)
        self.where = lambda row: True
        if self.peek().upper() == "WHERE":
            self.next()
            self.where = self.either()
        self.order = "Id"
        if self.peek().upper() == "ORDER":
            self.next()
            self.word("BY")
            self.order = self.check(self.next()[1])
        self.limit = None
        if self.peek().upper() == "LIMIT":
            self.next()
            self.limit = int(self.next()[1])
        if self.i != len(self.t):
            raise ApiError(400, "MALFORMED_QUERY", f"unexpected token: {self.peek()}")

    def peek(self):
        return self.t[self.i][1] if self.i < len(self.t) else ""

    def next(self):
        if self.i >= len(self.t):
            raise ApiError(400, "MALFORMED_QUERY", "unexpected end of query")
        self.i += 1
        return self.t[self.i - 1]

    def word(self, w):
        if self.next()[1].upper() != w:
            raise ApiError(400, "MALFORMED_QUERY", f"expecting {w}")

    def check(self, field):
        kind, name = self.kind, field
        if "." in field:
            parent, name = field.split(".", 1)
            if parent not in PARENTS.get(kind, {}):
                raise ApiError(400, "INVALID_FIELD", f"Didn't understand relationship '{parent}'")
            kind = parent
        if name != "Id" and name not in FIELDS[kind]:
            raise ApiError(400, "INVALID_FIELD", f"No such column '{name}' on entity '{kind}'.")
        return field

    def value(self, row, field):
        if "." in field:
            parent, name = field.split(".", 1)
            up = self.up(row, parent)
            return up and up[name]
        return row[field]

    def up(self, row, parent):
        """The record a row points to, or None if there is none or this user can't see it."""
        found = self.org.get(parent, row[PARENTS[self.kind][parent]])
        return found if found and self.org.sees(parent, found) else None

    def either(self):
        parts = [self.both()]
        while self.peek().upper() == "OR":
            self.next()
            parts.append(self.both())
        return lambda row: any(p(row) for p in parts)

    def both(self):
        parts = [self.one()]
        while self.peek().upper() == "AND":
            self.next()
            parts.append(self.one())
        return lambda row: all(p(row) for p in parts)

    def literal(self):
        kind, raw = self.next()
        if kind == "str":
            return unescape(raw)
        if raw.lower() in ("true", "false", "null"):
            return {"true": True, "false": False, "null": None}[raw.lower()]
        if kind == "num":
            return raw
        raise ApiError(400, "MALFORMED_QUERY", f"unexpected token: {raw}")

    def one(self):
        if self.peek() == "(":
            self.next()
            inner = self.either()
            self.word(")")
            return inner
        field = self.check(self.next()[1])
        op = self.next()[1].upper()
        if op == "IN":
            self.word("(")
            values = [fold(self.literal())]
            while self.peek() == ",":
                self.next()
                values.append(fold(self.literal()))
            self.word(")")
            return lambda row: fold(self.value(row, field)) in values
        if op == "LIKE":
            rx = like(self.next()[1])
            return lambda row: bool(rx.fullmatch(self.value(row, field) or ""))
        if op not in ("=", "!="):
            raise ApiError(400, "MALFORMED_QUERY", f"unexpected token: {op}")
        want = fold(self.literal())
        return lambda row: (fold(self.value(row, field)) == want) == (op == "=")

    def run(self):
        rows = sorted((r for r in self.org.all(self.kind) if self.org.sees(self.kind, r) and self.where(r)),
                      key=lambda r: (str(self.value(r, self.order) or ""), r["Id"]))
        return [self.shape(r) for r in rows[:self.limit]]

    def shape(self, row):
        out = {"attributes": {"type": self.kind, "url": f"{API}/sobjects/{self.kind}/{row['Id']}"}}
        for f in self.fields:
            if "." in f:
                parent, name = f.split(".", 1)
                if self.up(row, parent) is None:
                    out[parent] = None
                else:
                    out.setdefault(parent, {"attributes": {"type": parent}})[name] = self.value(row, f)
            else:
                out[f] = row[f]
        return out


def fold(v):
    """Salesforce compares text without regard to case."""
    return v.lower() if isinstance(v, str) else v


def envelope(name, result):
    return ('<?xml version="1.0" encoding="UTF-8"?><soapenv:Envelope xmlns:soapenv="http://schemas.xmlsoap.org/soap/'
            f'envelope/" xmlns="{NS}"><soapenv:Body><{name}><result>{result}</result></{name}></soapenv:Body></soapenv:Envelope>')


# --- the server ----------------------------------------------------------------------------------------------

class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, status, body, kind="application/json", headers=None, cut=False):
        data = body.encode() if isinstance(body, str) else json.dumps(body).encode()
        self.close_connection = self.close_connection or cut
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data) + cut))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        try:
            self.wfile.write(data)
        except OSError:
            pass  # the caller stopped waiting

    def handle_one(self):
        fake = self.server.fake
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length).decode()
        fake.hits += 1
        fake.last_headers = self.headers
        if fake.delay:
            time.sleep(fake.delay)
        kind = self.command if self.path != SOAP else "convertLead" if "<convertLead>" in body else "SOAP"
        for i, (want, status, out, headers) in enumerate(fake.canned):
            if want == kind:
                del fake.canned[i]
                return self.reply(status, out, headers=headers)
        if kind in fake.holds:
            fake.holds.remove(kind)
            fake.held.append((self.command, self.path, body))
            self.close_connection = True
            return None
        with fake.lock:
            status, out = self.work(body)
        if kind in fake.drops:
            fake.drops.remove(kind)
            self.close_connection = True
            return None
        cut = False
        if kind in fake.breaks:
            status, out, cut = fake.breaks.pop(kind)
        return self.reply(status, out, "text/xml; charset=UTF-8" if self.path == SOAP else "application/json", cut=cut)

    def work(self, body):
        fake = self.server.fake
        if self.path == SOAP:
            return fake.soap(body)
        try:
            if self.headers.get("Authorization") != f"Bearer {fake.org.token}":
                raise ApiError(401, "INVALID_SESSION_ID", "Session expired or invalid")
            return fake.rest(self.command, self.path, body)
        except ApiError as e:
            return e.status, [{"message": e.message, "errorCode": e.code, "fields": e.fields}]

    do_GET = do_POST = do_DELETE = do_PATCH = handle_one


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def server_bind(self):  # skip the slow host name lookup in HTTPServer
        self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.socket.bind(self.server_address)
        self.server_address = self.socket.getsockname()
        self.server_name, self.server_port = self.server_address[:2]


class FakeSalesforce:
    """Serve an Org on this machine. `url` is the address to use as SF_INSTANCE_URL."""

    def __init__(self, org, port=0):
        self.org, self.page_size, self.cursors, self.lock = org, 2000, {}, threading.Lock()
        self.writes = []
        self.hits, self.delay, self.canned, self.drops = 0, 0, [], []
        self.holds, self.held, self.breaks = [], [], {}
        self.on_write = lambda: None  # called just before each write
        self.server = Server(("127.0.0.1", port), Handler)
        self.server.fake = self
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        self.thread = threading.Thread(target=self.server.serve_forever, args=(0.01,), daemon=True)
        self.thread.start()

    # `kind` below is GET, POST, DELETE, convertLead, or SOAP for the other SOAP calls.

    def answer_next(self, kind, status, body, headers=None):
        """Give this answer to the next call of this kind instead of doing the work."""
        self.canned.append((kind, status, body, headers))

    def drop_next(self, kind):
        """Do the next call of this kind, then hang up without answering."""
        self.drops.append(kind)

    def hold_next(self, kind):
        """Hang up on the next call of this kind without doing it yet. land() does it."""
        self.holds.append(kind)

    def land(self):
        """Do the writes that were held, the way Salesforce can finish one after the caller gave up."""
        while self.held:
            method, path, body = self.held.pop(0)
            with self.lock:
                self.soap(body) if path == SOAP else self.rest(method, path, body)

    def break_after(self, kind, status, body, cut=False):
        """Do the next call of this kind, then answer with this error as if it had failed, or with only part of it."""
        self.breaks[kind] = (status, body, cut)

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()

    def wrote(self, *what):
        self.on_write()
        self.writes.append(what)

    def rest(self, method, path, body):
        url = urllib.parse.urlsplit(path)
        if method == "GET" and url.path == f"{API}/query":
            rows = Query(self.org, urllib.parse.parse_qs(url.query)["q"][0]).run()
            key = f"01g{len(self.cursors):015d}"
            self.cursors[key] = rows
            return 200, self.page(key, 0)
        m = re.fullmatch(f"{API}/query/(01g\\d+)-(\\d+)", url.path)
        if method == "GET" and m and m.group(1) in self.cursors:
            return 200, self.page(m.group(1), int(m.group(2)))
        m = re.fullmatch(f"{API}/sobjects/OpportunityContactRole(?:/(\\w+))?", url.path)
        if m and method == "POST" and not m.group(1):
            self.wrote(method, url.path, body)
            return 201, {"id": self.add_role(json.loads(body)), "success": True, "errors": []}
        if m and method == "DELETE" and m.group(1):
            self.wrote(method, url.path, body)
            if not self.org.tables["OpportunityContactRole"].pop(m.group(1), None):
                raise ApiError(404, "ENTITY_IS_DELETED", "entity is deleted")
            return 204, ""
        raise ApiError(404, "NOT_FOUND", "The requested resource does not exist")

    def soap(self, body):
        root = ET.fromstring(body)
        try:
            if root.findtext(f".//{{{NS}}}sessionId") != self.org.token:
                raise ApiError(500, "INVALID_SESSION_ID", "INVALID_SESSION_ID: Invalid Session ID found in SessionHeader")
            if root.find(f".//{{{NS}}}getUserInfo") is not None:
                return 200, envelope("getUserInfoResponse", f"<organizationId>{self.org.id}</organizationId>"
                                     f"<organizationName>{escape(self.org.name)}</organizationName>"
                                     f"<userId>{self.org.user_id}</userId>")
            ask = {el.tag.split("}")[1]: (el.text or "") for el in root.find(f".//{{{NS}}}leadConverts")}
        except ApiError as e:
            return e.status, ('<?xml version="1.0" encoding="UTF-8"?><soapenv:Envelope xmlns:soapenv="http://schemas.xmlsoap.org'
                              f'/soap/envelope/" xmlns:sf="urn:fault.partner.soap.sforce.com"><soapenv:Body><soapenv:Fault>'
                              f"<faultcode>sf:{e.code}</faultcode><faultstring>{escape(e.message)}</faultstring>"
                              "</soapenv:Fault></soapenv:Body></soapenv:Envelope>")
        self.wrote("convertLead", SOAP, body)
        try:
            contact, deal = self.convert(ask)
        except ApiError as e:
            fields = "".join(f"<fields>{escape(f)}</fields>" for f in e.fields)
            return 200, envelope("convertLeadResponse", f"<errors>{fields}<message>{escape(e.message)}</message><statusCode>"
                                 f"{e.code}</statusCode></errors><leadId>{escape(ask['leadId'])}</leadId><success>false</success>")
        return 200, envelope("convertLeadResponse", f"<accountId>{ask['accountId']}</accountId><contactId>{contact}</contactId>"
                             f"<leadId>{ask['leadId']}</leadId><opportunityId>{deal}</opportunityId><success>true</success>")

    def convert(self, ask):
        org, lead = self.org, self.org.get("Lead", ask["leadId"])
        if not lead:
            raise ApiError(200, "INVALID_CROSS_REFERENCE_KEY", "invalid cross reference id")
        if lead["IsConverted"]:
            raise ApiError(200, "CANNOT_UPDATE_CONVERTED_LEAD", "cannot reference converted lead")
        if not any(s["MasterLabel"] == ask["convertedStatus"] and s["IsConverted"] for s in org.all("LeadStatus")):
            raise ApiError(200, "INVALID_STATUS", f"invalid convertedStatus: {ask['convertedStatus']}")
        deal = ask.get("opportunityId")
        if deal and (org.get("Opportunity", deal) or {}).get("AccountId") != ask["accountId"]:
            raise ApiError(200, "INVALID_CROSS_REFERENCE_KEY", "opportunity is not on that account")
        if not deal and ask["doNotCreateOpportunity"] == "false":
            deal = org.add("Opportunity", Name=lead["Company"], AccountId=ask["accountId"])
        contact = org.add("Contact", Name=lead["Name"], Email=lead["Email"], AccountId=ask["accountId"])
        if deal:
            org.add("OpportunityContactRole", OpportunityId=deal, ContactId=contact)
            row = org.get("Opportunity", deal)
            row["LeadSource"] = row["LeadSource"] or lead["LeadSource"]
        lead.update(IsConverted=True, Status=ask["convertedStatus"], ConvertedAccountId=ask["accountId"],
                    ConvertedContactId=contact, ConvertedOpportunityId=deal)
        return contact, deal

    def add_role(self, values):
        for field, kind in (("OpportunityId", "Opportunity"), ("ContactId", "Contact")):
            if not values.get(field):
                raise ApiError(400, "REQUIRED_FIELD_MISSING", f"Required fields are missing: [{field}]", [field])
            if not self.org.get(kind, values[field]):
                raise ApiError(400, "INVALID_CROSS_REFERENCE_KEY", "invalid cross reference id")
        return self.org.add("OpportunityContactRole", **values)

    def page(self, key, start):
        rows, end = self.cursors[key], start + self.page_size
        out = {"totalSize": len(rows), "done": end >= len(rows), "records": rows[start:end]}
        if not out["done"]:
            out["nextRecordsUrl"] = f"{API}/query/{key}-{end}"
        return out


# --- a made-up company to practise on ------------------------------------------------------------------------

def demo_org():
    """Seven demo requests. One is on its deal already; the other six show each thing the plan can say."""
    org = Org()

    def account(name, site):
        return org.add("Account", Name=name, Website=site)

    def deal(name, acct, stage, amount, **kw):
        return org.add("Opportunity", Name=name, AccountId=acct, StageName=stage, Amount=float(amount), OwnerId=org.user_id,
                       CreatedDate="2026-10-05T09:00:00.000+0000", **kw)

    def request(name, email, company, **kw):
        return org.add("Lead", Name=name, Email=email, Company=company, LeadSource="Demo Request",
                       CreatedDate="2026-09-14T09:00:00.000+0000", LastActivityDate="2026-12-01", **kw)

    def person(name, email, acct):
        return org.add("Contact", Name=name, Email=email, AccountId=acct)

    # Already a contact at the company: attach.
    harbor = account("Harbor Analytics", "https://harboranalytics.example")
    deal("Harbor rollout", harbor, "Proposal", 48000)
    person("Ana Ortiz", "ana@harboranalytics.example", harbor)
    request("Ana Ortiz", "ana@harboranalytics.example", "Harbor Analytics")
    # Work email on the company's domain, never converted: convert into the won deal.
    copper = account("Copper Logistics", "www.copperlogistics.example")
    deal("Copper routing", copper, "Closed Won", 36000, IsClosed=True, IsWon=True)
    request("Ben Cole", "ben@copperlogistics.example", "Copper Logistics")
    # Two live deals at one company.
    ridge = account("Ridge Health", "ridgehealth.example")
    deal("Ridge clinics", ridge, "Negotiation", 90000)
    deal("Ridge billing", ridge, "Discovery", 18000)
    request("Cleo Hart", "cleo@ridgehealth.example", "Ridge Health")
    # Two companies with one name.
    atlas = account("Atlas Labs", "atlaslabs.example")
    account("Atlas Labs Inc", "atlas-labs.example")
    deal("Atlas pilot", atlas, "Proposal", 24000)
    request("Dev Rao", "dev@atlaslabs.example", "Atlas Labs")
    # A personal address, so only the company name matches.
    ember = account("Ember Software", "embersoftware.example")
    deal("Ember seats", ember, "Proposal", 60000)
    request("Eli Stone", "eli.stone@gmail.com", "Ember Software")
    # Nothing to fix: converted onto its deal.
    falcon = account("Falcon Systems", "falconsystems.example")
    falcon_deal = deal("Falcon renewal", falcon, "Proposal", 30000)
    fay = person("Fay Wu", "fay@falconsystems.example", falcon)
    org.add("OpportunityContactRole", OpportunityId=falcon_deal, ContactId=fay)
    request("Fay Wu", "fay@falconsystems.example", "Falcon Systems", IsConverted=True, ConvertedAccountId=falcon,
            ConvertedContactId=fay, ConvertedOpportunityId=falcon_deal)
    # Converted without the deal.
    tidal = account("Tidal Partners", "tidalpartners.example")
    deal("Tidal expansion", tidal, "Discovery", 15000)
    gus = person("Gus Lind", "gus@tidalpartners.example", tidal)
    request("Gus Lind", "gus@tidalpartners.example", "Tidal Partners", IsConverted=True, ConvertedAccountId=tidal,
            ConvertedContactId=gus)
    return org


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--port", type=int, default=8765)
    fake = FakeSalesforce(demo_org(), p.parse_args().port)
    print(f"export SF_INSTANCE_URL={fake.url}")
    print(f"export SF_ACCESS_TOKEN={fake.org.token}")
    print("Running until you press Ctrl-C.")
    try:
        fake.thread.join()
    except KeyboardInterrupt:
        fake.close()


if __name__ == "__main__":
    main()
