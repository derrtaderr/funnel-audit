#!/usr/bin/env python3
"""funnel-leak-report: see what your lead funnel hides, from your own CRM exports.

Reads CSV exports from Salesforce or HubSpot and reports:

  1. People per deal: how many contacts sit on each opportunity.
  2. Deals with no contact attached: revenue contact-based attribution can't credit.
  3. Conversion counted three ways: by leads, by accounts, by opportunities.
  4. Stranded leads: worked recently, never converted, matching a live deal.
  5. Won revenue marketing can trace to a lead.
  6. Hand-raisers: demo and contact-sales requests, how many reached a deal, and how fast.

Standard library only. Nothing leaves your machine. No API key.

    python3 funnel_audit.py --leads leads.csv --opps opportunities.csv \\
        --roles contact_roles.csv --contacts contacts.csv --out report.md --fix-lists fixes/

HubSpot: pass your contacts export as --leads and your deals export as --opps.
Contact-to-deal links are read from an "Associated Deal" column on contacts or an
"Associated Contact" column on deals, so --roles is not needed.
"""
import argparse
import csv
import datetime as dt
import os
import re
import statistics
import sys
from collections import Counter, defaultdict

# Canonical field -> header names seen in Salesforce (API names and report labels)
# and HubSpot exports. Matching ignores case, spaces and punctuation.
ALIASES = {
    "leads": {
        "id": ["Id", "Lead ID", "Record ID", "Contact ID"],
        "email": ["Email", "Email Address"],
        "company": ["Company", "Company Name"],
        "company_ids": ["Associated Company IDs", "Associated Company ID", "Company IDs"],
        "company_assoc": ["Associated Company", "Associated Companies"],
        "converted": ["IsConverted", "Converted"],
        "converted_opp": ["ConvertedOpportunityId", "Converted Opportunity ID", "Converted Opportunity"],
        "deal_ids": ["Associated Deal IDs", "Associated Deal ID", "Associated Deal", "Associated Deals"],
        "source": ["LeadSource", "Lead Source", "Original Source", "Original Traffic Source"],
        "conversion": ["First Conversion", "Recent Conversion", "First Conversion Event Name",
                       "Recent Conversion Event Name", "Form Name"],
        "status": ["Status", "Lead Status", "Lifecycle Stage"],
        "created": ["CreatedDate", "Created Date", "Create Date"],
        "last_activity": ["LastActivityDate", "Last Activity", "Last Activity Date", "Last Contacted",
                          "Last Engagement Date"],
    },
    "opps": {
        "id": ["Id", "Opportunity ID", "Record ID", "Deal ID"],
        "name": ["Name", "Opportunity Name", "Deal Name"],
        "account": ["Account Name", "AccountName", "Account", "Associated Company", "Associated Companies",
                    "Company Name"],
        "company_ids": ["AccountId", "Account ID", "Associated Company IDs", "Associated Company ID"],
        "contact_ids": ["Associated Contact IDs", "Associated Contact ID", "Associated Contact",
                        "Associated Contacts"],
        "created": ["CreatedDate", "Created Date", "Create Date"],
        "stage": ["StageName", "Stage", "Deal Stage"],
        "is_closed": ["IsClosed", "Closed", "Is closed"],
        "is_won": ["IsWon", "Won", "Is Closed Won"],
        "amount": ["Amount", "Deal Amount", "Amount in company currency"],
    },
    "roles": {
        "opp_id": ["OpportunityId", "Opportunity ID", "Deal ID"],
        "contact_id": ["ContactId", "Contact ID", "Record ID"],
    },
    "contacts": {
        "id": ["Id", "Contact ID", "Record ID"],
        "email": ["Email", "Email Address"],
    },
}
# HubSpot names association columns several ways; these prefixes catch the rest.
PREFIXES = {
    "leads": {"deal_ids": ("associateddeal", True), "company_ids": ("associatedcompanyid", True),
              "company_assoc": ("associatedcompan", False)},
    "opps": {"contact_ids": ("associatedcontact", True), "company_ids": ("associatedcompanyid", True),
             "account": ("associatedcompan", False)},
}
REQUIRED = {"leads": ["id"], "opps": ["id"], "roles": ["opp_id", "contact_id"], "contacts": ["id", "email"]}

FREE_MAIL = {
    "gmail.com", "yahoo.com", "hotmail.com", "outlook.com", "icloud.com", "aol.com",
    "live.com", "msn.com", "proton.me", "protonmail.com", "pm.me", "me.com", "mac.com", "gmx.com",
    "googlemail.com", "ymail.com", "rocketmail.com", "mail.com", "comcast.net", "verizon.net", "att.net", "sbcglobal.net",
    "yahoo.co.uk", "yahoo.co.in", "yahoo.ca", "yahoo.fr", "yahoo.de", "yahoo.com.br", "yahoo.com.au", "yahoo.co.jp",
    "hotmail.co.uk", "hotmail.fr", "hotmail.de", "hotmail.it", "live.co.uk", "outlook.fr", "outlook.de", "btinternet.com",
    "web.de", "gmx.de", "gmx.net", "t-online.de", "orange.fr", "wanadoo.fr", "free.fr", "laposte.net", "libero.it",
    "mail.ru", "yandex.ru", "qq.com", "163.com", "126.com", "naver.com", "rediffmail.com",
    # The same large providers in other countries
    "yahoo.es", "yahoo.it", "yahoo.ie", "yahoo.gr", "yahoo.pl", "yahoo.ro", "yahoo.se", "yahoo.no", "yahoo.dk", "yahoo.co.id",
    "yahoo.co.nz", "yahoo.co.za", "yahoo.co.kr", "yahoo.com.mx", "yahoo.com.ar", "yahoo.com.co", "yahoo.com.sg", "yahoo.com.hk",
    "yahoo.com.tw", "yahoo.com.ph", "yahoo.com.vn", "yahoo.com.my", "yahoo.com.tr", "hotmail.es", "hotmail.nl", "hotmail.be",
    "hotmail.ca", "hotmail.ch", "hotmail.se", "hotmail.no", "hotmail.dk", "hotmail.gr", "hotmail.com.br", "hotmail.com.ar",
    "hotmail.com.mx", "hotmail.com.au", "hotmail.co.jp", "live.nl", "live.fr", "live.de", "live.it", "live.be", "live.ca",
    "live.se", "live.no", "live.dk", "live.ie", "live.com.au", "live.com.mx", "live.com.pt", "outlook.es", "outlook.it",
    "outlook.pt", "outlook.be", "outlook.ie", "outlook.jp", "outlook.com.br", "outlook.com.au", "gmx.at", "gmx.ch", "gmx.fr",
    "gmx.co.uk", "yandex.com", "ya.ru",
    # Private and paid personal mail
    "fastmail.com", "fastmail.fm", "hey.com", "zoho.com", "zohomail.com", "tutanota.com", "tutanota.de", "tuta.com", "tuta.io",
    "tutamail.com", "hushmail.com", "inbox.com", "duck.com", "mozmail.com", "privaterelay.appleid.com",
    # Addresses that come with a home internet line, and national providers
    "cox.net", "bellsouth.net", "charter.net", "earthlink.net", "juno.com", "optonline.net", "windstream.net", "frontiernet.net",
    "shaw.ca", "sympatico.ca", "telus.net", "sky.com", "virginmedia.com", "ntlworld.com", "talktalk.net", "blueyonder.co.uk",
    "bigpond.com", "bigpond.net.au", "optusnet.com.au", "xtra.co.nz", "uol.com.br", "bol.com.br", "terra.com.br", "ig.com.br",
    "sina.com", "sina.cn", "sohu.com", "foxmail.com", "yeah.net", "139.com", "hanmail.net", "daum.net", "nate.com",
    "bk.ru", "list.ru", "inbox.ru", "rambler.ru", "ukr.net", "seznam.cz", "wp.pl", "onet.pl", "o2.pl", "interia.pl", "abv.bg",
    "virgilio.it", "alice.it", "tin.it", "tiscali.it", "freenet.de", "arcor.de", "sfr.fr", "neuf.fr", "bbox.fr", "skynet.be",
    "telenet.be", "ziggo.nl", "planet.nl", "home.nl", "bluewin.ch", "hispeed.ch",
}
WON_WORDS = ("closed won", "closedwon", "won")
LOST_WORDS = ("closed lost", "closedlost", "lost")
CO_SUFFIX = re.compile(r"\b(inc|llc|ltd|corp|corporation|co|company|gmbh|plc|the)\b\.?")
HAND_RAISER = r"demo|contact (us|sales)|talk to (sales|an? expert)|hand.?rais|meeting request|request.*(call|meeting)|pricing request|get started"


def norm(s):
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


def truthy(v):
    return norm(v) in ("true", "yes", "1", "y", "t")


def parse_date(v):
    v = (v or "").strip()
    if not v:
        return None
    for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%d/%m/%Y", "%Y/%m/%d"):
        try:
            return dt.datetime.strptime(v[:10], fmt).date()
        except ValueError:
            pass
    try:
        return dt.datetime.fromisoformat(v.replace("Z", "+00:00")).date()
    except ValueError:
        return None


def money(v):
    v = re.sub(r"[^0-9.\-]", "", v or "")
    try:
        return float(v) if v else 0.0
    except ValueError:
        return 0.0


def domain(email):
    email = (email or "").strip().lower()
    if "@" not in email:
        return None
    d = email.split("@", 1)[1]
    return None if d in FREE_MAIL else d


def company_key(name):
    return norm(CO_SUFFIX.sub("", (name or "").lower()))


def split_ids(v):
    return [x.strip() for x in re.split(r"[;,|]", v or "") if x.strip()]


def load(path, kind):
    """Read a CSV and map its headers to canonical fields. A mapped column is present as a
    key on every row, even when blank, so callers can tell 'column missing' from 'empty'."""
    if not path:
        return []
    with open(path, newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        headers = reader.fieldnames or []
        by_norm = {norm(h): h for h in headers}
        mapping = {}
        for field, names in ALIASES[kind].items():
            for n in names:
                if norm(n) in by_norm:
                    mapping[field] = by_norm[norm(n)]
                    break
        for field, (prefix, wants_ids) in PREFIXES.get(kind, {}).items():
            if field in mapping:
                continue
            for n, h in by_norm.items():
                if n.startswith(prefix) and (("id" in n[len(prefix) - 2:]) == wants_ids) and h not in mapping.values():
                    mapping[field] = h
                    break
        missing = [f for f in REQUIRED[kind] if f not in mapping]
        if missing:
            sys.exit(f"{path}: could not find column(s) for {', '.join(missing)}. "
                     f"Headers seen: {', '.join(headers)}")
        return [{f: (row.get(h) or "").strip() for f, h in mapping.items()} for row in reader]


def opp_state(o):
    """Return 'won', 'lost' or 'open' from whatever the export provides."""
    if o.get("is_won"):
        if truthy(o["is_won"]):
            return "won"
        if o.get("is_closed") and truthy(o["is_closed"]):
            return "lost"
    stage = (o.get("stage") or "").lower()
    if any(w in stage for w in WON_WORDS) and "lost" not in stage:
        return "won"
    if any(w in stage for w in LOST_WORDS):
        return "lost"
    if o.get("is_closed") and truthy(o["is_closed"]):
        return "lost"
    return "open"


def lead_keys(l):
    """Every key that can tie a lead to an account: linked company IDs, email domain, company names."""
    keys = {("id", i) for i in split_ids(l.get("company_ids"))}
    d = domain(l.get("email"))
    if d:
        keys.add(("dom", d))
    for name in [l.get("company")] + split_ids(l.get("company_assoc")):
        k = company_key(name)
        if k:
            keys.add(("name", k))
    return keys


def account_of(l):
    """One key per lead for counting accounts: linked company, then domain, then name."""
    keys = lead_keys(l)
    for kind in ("id", "dom", "name"):
        hit = sorted(k for k in keys if k[0] == kind)
        if hit:
            return hit[0]
    return None


def in_window(row, since):
    if not since:
        return True
    d = parse_date(row.get("created"))
    return d is None or d >= since


def audit(leads, opps, roles=None, contacts=None, today=None, activity_days=90, since=None,
          hand_raiser=HAND_RAISER):
    today = today or dt.date.today()
    leads = [l for l in leads if in_window(l, since)]
    opps = [o for o in opps if in_window(o, since)]
    roles = list(roles or [])
    contacts = list(contacts or [])
    links_supplied = bool(roles) or any("deal_ids" in l for l in leads[:1]) or any("contact_ids" in o for o in opps[:1])

    # HubSpot: links come from association columns on either export.
    if not roles:
        for l in leads:
            for d in split_ids(l.get("deal_ids")):
                roles.append({"opp_id": d, "contact_id": l["id"]})
        for o in opps:
            for c in split_ids(o.get("contact_ids")):
                roles.append({"opp_id": o["id"], "contact_id": c})
        if roles and not contacts:
            contacts = [{"id": l["id"], "email": l.get("email", "")} for l in leads]

    opp_by_id = {o["id"]: o for o in opps}
    state = {o["id"]: opp_state(o) for o in opps}
    people = defaultdict(set)
    for r in roles:
        if r["opp_id"] in opp_by_id:
            people[r["opp_id"]].add(r["contact_id"])
    email_of = {c["id"]: c.get("email", "").lower() for c in contacts}
    opps_of_email = defaultdict(set)
    for oid, ids in people.items():
        for cid in ids:
            if email_of.get(cid):
                opps_of_email[email_of[cid]].add(oid)

    def lead_opps(l):
        """Deals this lead is on: by conversion, by association, or by its email on the deal."""
        found = set()
        if l.get("converted_opp") in opp_by_id:
            found.add(l["converted_opp"])
        found |= {d for d in split_ids(l.get("deal_ids")) if d in opp_by_id}
        found |= opps_of_email.get((l.get("email") or "").lower(), set())
        return found

    def converted(l):
        return truthy(l.get("converted")) or bool(l.get("converted_opp")) or bool(lead_opps(l))

    # Index deals by every account key.
    opps_by_key = defaultdict(set)
    for o in opps:
        for i in split_ids(o.get("company_ids")):
            opps_by_key[("id", i)].add(o["id"])
        for name in split_ids(o.get("account")) or [o.get("account")]:
            k = company_key(name)
            if k:
                opps_by_key[("name", k)].add(o["id"])
        for cid in people[o["id"]]:
            d = domain(email_of.get(cid, ""))
            if d:
                opps_by_key[("dom", d)].add(o["id"])
    # A lead converted onto a deal tells us that deal's email domain too.
    for l in leads:
        d = domain(l.get("email"))
        if d:
            for oid in lead_opps(l):
                opps_by_key[("dom", d)].add(oid)

    def later_live_opps(l):
        """Open or won deals at the lead's account, created on or after the lead."""
        created = parse_date(l.get("created"))
        out = {}
        for key in lead_keys(l):
            for oid in opps_by_key.get(key, ()):
                if state[oid] == "lost":
                    continue
                oc = parse_date(opp_by_id[oid].get("created"))
                if created and oc and oc < created:
                    continue
                out.setdefault(oid, key[0])
        return out

    won = [o for o in opps if state[o["id"]] == "won"]
    closed = [o for o in opps if state[o["id"]] in ("won", "lost")]
    with_people = [o for o in opps if people[o["id"]]]
    no_people = [o for o in opps if not people[o["id"]]]
    won_total = sum(money(o.get("amount")) for o in won)

    accounts = {account_of(l) for l in leads} - {None}

    # Stranded: not converted, worked recently, a live deal at the account created after the lead.
    stranded, no_activity = [], 0
    for l in leads:
        if converted(l):
            continue
        last = parse_date(l.get("last_activity"))
        if not last:
            no_activity += 1
            continue
        if (today - last).days > activity_days:
            continue
        live = later_live_opps(l)
        if live:
            best = max(live, key=lambda oid: money(opp_by_id[oid].get("amount")))
            stranded.append((l, opp_by_id[best], live[best]))
    stranded_value = sum(money(o.get("amount")) for o in {o["id"]: o for _, o, _ in stranded}.values())

    # Won revenue with a lead's email among the deal's contacts.
    lead_emails = {l.get("email", "").lower() for l in leads if l.get("email")}
    traced = sum(money(o.get("amount")) for o in won
                 if any(email_of.get(c, "") in lead_emails for c in people[o["id"]]))

    # Hand-raisers: demo and contact-sales requests.
    hr_re = re.compile(hand_raiser, re.I)
    hr = [l for l in leads if hr_re.search(" ".join([l.get("source", ""), l.get("conversion", "")]))]
    hr_on_deal, hr_off_deal, days = [], [], []
    for l in hr:
        mine = lead_opps(l)
        if mine:
            hr_on_deal.append(l)
            lc = parse_date(l.get("created"))
            gaps = [(parse_date(opp_by_id[o].get("created")) - lc).days for o in mine
                    if lc and parse_date(opp_by_id[o].get("created"))]
            gaps = [g for g in gaps if g >= 0]
            if gaps:
                days.append(min(gaps))
        elif later_live_opps(l):
            hr_off_deal.append((l, opp_by_id[max(later_live_opps(l), key=lambda oid: money(opp_by_id[oid].get("amount")))]))
    hr_accounts = {account_of(l) for l in hr} - {None}
    hr_accounts_on = {account_of(l) for l in hr_on_deal} - {None}

    return {
        "today": today, "since": since, "activity_days": activity_days, "hand_raiser": hand_raiser,
        "n_leads": len(leads), "n_converted": sum(1 for l in leads if converted(l)),
        "n_opps": len(opps), "n_won": len(won), "n_closed": len(closed),
        "people_per_opp": (sum(len(people[o["id"]]) for o in with_people) / len(with_people)) if with_people else 0.0,
        "n_with_people": len(with_people), "n_no_people": len(no_people), "no_people": no_people,
        "won_total": won_total,
        "won_no_people": sum(money(o.get("amount")) for o in won if not people[o["id"]]),
        "lead_to_win": len(won) / len(leads) if leads else 0.0,
        "n_accounts": len(accounts), "account_to_win": len(won) / len(accounts) if accounts else 0.0,
        "opp_win": len(won) / len(closed) if closed else 0.0,
        "stranded": stranded, "stranded_value": stranded_value, "no_activity": no_activity,
        "won_traced": traced,
        "has_roles": bool(roles), "links_supplied": links_supplied,
        "n_hr": len(hr), "hr_on_deal": hr_on_deal, "hr_off_deal": hr_off_deal, "hr_days": days,
        "n_hr_accounts": len(hr_accounts), "n_hr_accounts_on": len(hr_accounts_on),
        "top_sources": Counter(l.get("source") or l.get("conversion") or "(blank)" for l in leads).most_common(8),
        "state": state,
    }


def pct(x):
    return f"{x * 100:.1f}%"


def usd(x):
    return f"${x:,.0f}"


def report(r, top=20):
    L = []
    w = L.append
    window = f", leads and deals created since {r['since']}" if r["since"] else ""
    w("# Funnel audit")
    w("")
    w(f"Run {r['today']} on {r['n_leads']:,} leads and {r['n_opps']:,} opportunities "
      f"({r['n_won']:,} won, {r['n_closed'] - r['n_won']:,} lost, {r['n_opps'] - r['n_closed']:,} open){window}.")
    w("")
    links = r["links_supplied"]
    if not links:
        w("**No contact-to-deal links were found in these files**, so sections 1, 2 and 5 can't be read. For "
          "Salesforce, add the Opportunity Contact Roles export (--roles) and Contacts (--contacts). For HubSpot, "
          "include the deal association column in the contacts export, or the contact association column in the "
          "deals export.")
        w("")

    w("## 1. People per deal")
    if links and r["n_with_people"]:
        w(f"Deals with at least one contact attached carry **{r['people_per_opp']:.1f} people on average** "
          f"({r['n_with_people']:,} of {r['n_opps']:,} deals). A lead funnel counts each of those people as a "
          "separate lead, then credits the deal to one of them. The more people per deal, the worse lead conversion "
          "looks, even when nothing is wrong.")
    elif links:
        w("No deal has a contact attached, so there's nothing to average. See section 2.")
    else:
        w("Can't be read without contact-to-deal links.")
    w("")

    w("## 2. Deals with no contact attached")
    if links:
        share = r["n_no_people"] / r["n_opps"] if r["n_opps"] else 0
        won_share = r["won_no_people"] / r["won_total"] if r["won_total"] else 0
        w(f"**{r['n_no_people']:,} deals ({pct(share)}) have no contact attached.** "
          f"They hold **{usd(r['won_no_people'])} of {usd(r['won_total'])} in won revenue ({pct(won_share)})**. "
          "In Salesforce and HubSpot, contact-level attribution reaches a deal only through a contact attached to "
          "it, so contact-based marketing reports can't credit this revenue, whatever produced it.")
    else:
        w("Can't be read without contact-to-deal links.")
    w("")

    w("## 3. Conversion, counted three ways")
    w("| Counted by | Rate | What it divides |")
    w("|---|---|---|")
    w(f"| Leads | {pct(r['lead_to_win'])} | {r['n_won']:,} won deals / {r['n_leads']:,} leads |")
    w(f"| Accounts (buying groups) | {pct(r['account_to_win'])} | {r['n_won']:,} won deals / {r['n_accounts']:,} accounts with leads |")
    w(f"| Opportunities | {pct(r['opp_win'])} | {r['n_won']:,} won / {r['n_closed']:,} closed deals |")
    w("")
    w("Same won deals, three denominators. The lead rate is what an MQL funnel reports. The account rate counts "
      "each buying group once, which is how Forrester's model counts demand. The opportunity rate is what sales "
      "lives on. Accounts are matched by linked company, then email domain, then company name."
      + ("" if r["since"] else " Use --since to compare leads and deals from the same period."))
    w("")

    w("## 4. Stranded leads")
    w(f"**{len(r['stranded']):,} leads were never converted but had activity in the last {r['activity_days']} days "
      "and match an open or won deal at their account created after them.** Those deals hold "
      f"**{usd(r['stranded_value'])}** that marketing can't see. This is the gap a rep leaves when the meeting "
      "happens and the lead is never converted.")
    if r["no_activity"]:
        w("")
        w(f"{r['no_activity']:,} unconverted leads have no activity date in the export, so they couldn't be checked. "
          "If that's most of them, add a last-activity column (Salesforce: LastActivityDate; HubSpot: Last Activity "
          "Date or Last Contacted).")
    w("")
    if r["stranded"]:
        w("| Lead | Company | Last activity | Matching deal | Stage | Amount | Matched by |")
        w("|---|---|---|---|---|---|---|")
        for l, o, how in sorted(r["stranded"], key=lambda x: -money(x[1].get("amount")))[:top]:
            w(f"| {l.get('email') or l['id']} | {l.get('company', '')} | {l.get('last_activity', '')} | "
              f"{o.get('name') or o.get('account') or o['id']} | {o.get('stage', '')} | "
              f"{usd(money(o.get('amount')))} | {MATCH[how]} |")
        w("")
        w("Matches by company name can pair two different companies with the same name. Check those by hand.")
        w("")

    w("## 5. Won revenue marketing can trace")
    if links:
        traced_share = r["won_traced"] / r["won_total"] if r["won_total"] else 0
        w(f"**{usd(r['won_traced'])} of {usd(r['won_total'])} ({pct(traced_share)})** of won revenue has a contact "
          "on the deal whose email was a lead. The rest may still have come from marketing; the CRM just can't say.")
    else:
        w("Can't be read without contact-to-deal links.")
    w("")

    w("## 6. Hand-raisers: the numbers to watch instead of MQLs")
    if r["n_hr"]:
        on = len(r["hr_on_deal"])
        acct_rate = r["n_hr_accounts_on"] / r["n_hr_accounts"] if r["n_hr_accounts"] else 0
        w(f"**{r['n_hr']:,} hand-raisers** (demo and contact-sales requests) from {r['n_hr_accounts']:,} accounts.")
        w("")
        w("| Measure | Value |")
        w("|---|---|")
        w(f"| Hand-raisers on a deal | {on:,} of {r['n_hr']:,} ({pct(on / r['n_hr'])}) |")
        w(f"| Hand-raising accounts with a deal they're on | {r['n_hr_accounts_on']:,} of {r['n_hr_accounts']:,} ({pct(acct_rate)}) |")
        if r["hr_days"]:
            w(f"| Median days from hand-raise to deal | {statistics.median(r['hr_days']):.0f} (from {len(r['hr_days']):,} with dates) |")
        w(f"| Hand-raisers left off a live deal at their account | {len(r['hr_off_deal']):,} |")
        w("")
        w("These are the numbers that should move once the booked meeting creates the deal: more hand-raisers on a "
          "deal, fewer left off, and fewer days in between.")
    else:
        w("No hand-raisers found. The script looks for demo or contact-sales requests in the lead source and "
          "conversion columns. Point it at yours with --hand-raiser, for example "
          "--hand-raiser \"Demo Request|Contact Sales\". Most common values in your lead source column:")
        w("")
        for v, n in r["top_sources"]:
            w(f"- {v}: {n:,}")
    w("")

    w("## What to do with this")
    w("- If section 2 or 4 is large, fix the data before arguing about MQLs: when the first meeting is booked, "
      "convert the lead and create the deal with that person attached, in a stage that doesn't count as pipeline "
      "until the rep qualifies it.")
    w("- Report the opportunity rate from section 3 next to the lead rate, so budgets aren't argued off the denominator.")
    w("- Track section 6 monthly. It's the before and after for the fix.")
    w("")
    return "\n".join(L)


MATCH = {"id": "linked company", "dom": "email domain", "name": "company name"}


def write_fix_lists(r, folder):
    """The mark utf-8-sig adds at the start of each file is what makes Excel read accented names correctly."""
    os.makedirs(folder, exist_ok=True)
    files = {}
    p = os.path.join(folder, "stranded_leads.csv")
    with open(p, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["lead_id", "email", "company", "last_activity", "deal_id", "deal", "stage", "amount", "matched_by"])
        for l, o, how in sorted(r["stranded"], key=lambda x: -money(x[1].get("amount"))):
            w.writerow([l["id"], l.get("email", ""), l.get("company", ""), l.get("last_activity", ""), o["id"],
                        o.get("name") or o.get("account", ""), o.get("stage", ""), o.get("amount", ""), MATCH[how]])
    files["stranded_leads"] = p
    if r["links_supplied"]:
        p = os.path.join(folder, "deals_no_contact.csv")
        with open(p, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f)
            w.writerow(["deal_id", "deal", "account", "stage", "state", "amount", "created"])
            for o in sorted(r["no_people"], key=lambda o: (r["state"][o["id"]] != "won", -money(o.get("amount")))):
                w.writerow([o["id"], o.get("name", ""), o.get("account", ""), o.get("stage", ""), r["state"][o["id"]],
                            o.get("amount", ""), o.get("created", "")])
        files["deals_no_contact"] = p
    p = os.path.join(folder, "hand_raisers_off_deal.csv")
    with open(p, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["lead_id", "email", "company", "created", "deal_id", "deal", "stage", "amount"])
        for l, o in r["hr_off_deal"]:
            w.writerow([l["id"], l.get("email", ""), l.get("company", ""), l.get("created", ""), o["id"],
                        o.get("name") or o.get("account", ""), o.get("stage", ""), o.get("amount", "")])
    files["hand_raisers_off_deal"] = p
    return files


def any_name_prints():
    """Print a character this terminal doesn't have as an escape, so an odd name never stops a run."""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="backslashreplace")


def main(argv=None):
    any_name_prints()
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--leads", required=True, help="Salesforce Leads export, or HubSpot contacts export")
    p.add_argument("--opps", required=True, help="Salesforce Opportunities export, or HubSpot deals export")
    p.add_argument("--roles", help="Salesforce Opportunity Contact Roles export (OpportunityId, ContactId)")
    p.add_argument("--contacts", help="Salesforce Contacts export (Id, Email)")
    p.add_argument("--since", help="Only count leads and deals created on or after this date, YYYY-MM-DD")
    p.add_argument("--activity-days", type=int, default=90, help="How recent counts as worked (default 90)")
    p.add_argument("--hand-raiser", default=HAND_RAISER,
                   help="Regex matched against lead source and conversion to find demo and contact-sales requests")
    p.add_argument("--today", help="Override today's date, YYYY-MM-DD")
    p.add_argument("--out", help="Write the report here instead of printing it")
    p.add_argument("--fix-lists", metavar="FOLDER", help="Also write CSV fix lists to this folder")
    a = p.parse_args(argv)
    r = audit(load(a.leads, "leads"), load(a.opps, "opps"), load(a.roles, "roles"), load(a.contacts, "contacts"),
              today=parse_date(a.today) if a.today else None, activity_days=a.activity_days,
              since=parse_date(a.since) if a.since else None, hand_raiser=a.hand_raiser)
    text = report(r)
    if a.out:
        with open(a.out, "w", encoding="utf-8") as f:
            f.write(text)
        print(f"Report written to {a.out}")
    else:
        print(text)
    if a.fix_lists:
        for name, path in write_fix_lists(r, a.fix_lists).items():
            print(f"Fix list written: {path}")


if __name__ == "__main__":
    main()
