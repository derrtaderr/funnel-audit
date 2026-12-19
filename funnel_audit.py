#!/usr/bin/env python3
"""funnel-audit: see what your lead funnel hides, from your own CRM exports.

Reads CSV exports from Salesforce or HubSpot and reports five things:

  1. People per opportunity: how many contacts sit on each deal.
  2. Deals with no contact attached: revenue marketing can never be credited with.
  3. Lead-based vs opportunity-based conversion, side by side.
  4. Stranded leads: worked by sales, never converted, matching a live deal.
  5. Won revenue marketing can trace back to a lead.

Standard library only. Nothing leaves your machine. No API key.

    python3 funnel_audit.py --leads leads.csv --opps opportunities.csv \
        --roles contact_roles.csv --contacts contacts.csv --out report.md

HubSpot: pass your contacts export as --leads and your deals export as --opps.
If the contacts export has an "Associated Deal IDs" column, the contact-to-deal
links are read from it and --roles is not needed.
"""
import argparse
import csv
import datetime as dt
import re
import sys
from collections import defaultdict

# Canonical field -> header names seen in Salesforce (API names and report
# labels) and HubSpot exports. Matching ignores case, spaces and punctuation.
ALIASES = {
    "leads": {
        "id": ["Id", "Lead ID", "Record ID", "Contact ID"],
        "email": ["Email", "Email Address"],
        "company": ["Company", "Company Name", "Associated Company"],
        "converted": ["IsConverted", "Converted"],
        "converted_opp": ["ConvertedOpportunityId", "Converted Opportunity ID", "Converted Opportunity"],
        "deal_ids": ["Associated Deal IDs", "Associated Deal", "Associated Deals"],
        "source": ["LeadSource", "Lead Source", "Original Source", "Original Traffic Source"],
        "status": ["Status", "Lead Status", "Lifecycle Stage"],
        "created": ["CreatedDate", "Created Date", "Create Date", "Create date"],
        "last_activity": ["LastActivityDate", "Last Activity", "Last Activity Date", "Last activity date"],
    },
    "opps": {
        "id": ["Id", "Opportunity ID", "Record ID", "Deal ID"],
        "account": ["Account Name", "AccountName", "Account", "Associated Company", "Company Name"],
        "created": ["CreatedDate", "Created Date", "Create Date", "Create date"],
        "stage": ["StageName", "Stage", "Deal Stage"],
        "is_closed": ["IsClosed", "Closed"],
        "is_won": ["IsWon", "Won", "Is Closed Won", "Is closed won"],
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

REQUIRED = {"leads": ["id"], "opps": ["id"], "roles": ["opp_id", "contact_id"], "contacts": ["id", "email"]}

FREE_MAIL = {
    "gmail.com", "yahoo.com", "hotmail.com", "outlook.com", "icloud.com", "aol.com",
    "live.com", "msn.com", "proton.me", "protonmail.com", "me.com", "gmx.com",
}
WON_WORDS = ("closed won", "closedwon", "won")
LOST_WORDS = ("closed lost", "closedlost", "lost")
CO_SUFFIX = re.compile(r"\b(inc|llc|ltd|corp|corporation|co|company|gmbh|plc|the)\b\.?")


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


def load(path, kind):
    """Read a CSV and map its headers to canonical fields."""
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


def split_ids(v):
    return [x.strip() for x in re.split(r"[;,|]", v or "") if x.strip()]


def audit(leads, opps, roles=None, contacts=None, today=None, activity_days=90):
    today = today or dt.date.today()
    roles = list(roles or [])
    contacts = contacts or []

    # HubSpot: the contact export carries its own deal links.
    if not roles and any(l.get("deal_ids") for l in leads):
        for l in leads:
            for d in split_ids(l.get("deal_ids")):
                roles.append({"opp_id": d, "contact_id": l["id"]})
        contacts = contacts or [{"id": l["id"], "email": l.get("email", "")} for l in leads]

    opp_by_id = {o["id"]: o for o in opps}
    state = {o["id"]: opp_state(o) for o in opps}
    people = defaultdict(set)
    for r in roles:
        if r["opp_id"] in opp_by_id:
            people[r["opp_id"]].add(r["contact_id"])
    email_of = {c["id"]: c.get("email", "").lower() for c in contacts}

    # A lead counts as converted if the export says so or it links to a deal.
    def converted(l):
        return truthy(l.get("converted")) or bool(l.get("converted_opp")) or bool(split_ids(l.get("deal_ids")))

    n_leads = len(leads)
    n_opps = len(opps)
    won = [o for o in opps if state[o["id"]] == "won"]
    closed = [o for o in opps if state[o["id"]] in ("won", "lost")]
    with_people = [o for o in opps if people[o["id"]]]
    no_people = [o for o in opps if not people[o["id"]]]

    # 1. People per opportunity
    ppo = (sum(len(people[o["id"]]) for o in with_people) / len(with_people)) if with_people else 0.0

    # 2. Deals with no contact attached
    won_total = sum(money(o.get("amount")) for o in won)
    won_no_people = sum(money(o.get("amount")) for o in won if not people[o["id"]])

    # 3. Conversion, two ways
    lead_to_win = len(won) / n_leads if n_leads else 0.0
    accounts = {domain(l.get("email")) or company_key(l.get("company")) for l in leads}
    accounts.discard("")
    accounts.discard(None)
    account_to_win = len(won) / len(accounts) if accounts else 0.0
    opp_win = len(won) / len(closed) if closed else 0.0

    # 4. Stranded leads: not converted, worked recently, matching a live deal
    opp_domains = defaultdict(set)   # domain -> opp ids
    for oid, ids in people.items():
        for cid in ids:
            d = domain(email_of.get(cid, ""))
            if d:
                opp_domains[d].add(oid)
    opp_company = defaultdict(set)
    for o in opps:
        k = company_key(o.get("account"))
        if k:
            opp_company[k].add(o["id"])

    stranded = []
    for l in leads:
        if converted(l):
            continue
        last = parse_date(l.get("last_activity"))
        if not last or (today - last).days > activity_days:
            continue
        created = parse_date(l.get("created"))
        matches = set(opp_domains.get(domain(l.get("email")) or "", set()))
        matches |= opp_company.get(company_key(l.get("company")), set())
        live = []
        for oid in matches:
            if state[oid] == "lost":
                continue
            oc = parse_date(opp_by_id[oid].get("created"))
            if created and oc and oc < created:
                continue
            live.append(opp_by_id[oid])
        if live:
            best = max(live, key=lambda o: money(o.get("amount")))
            stranded.append((l, best))
    stranded_value = sum(money(o.get("amount")) for o in {o["id"]: o for _, o in stranded}.values())

    # 5. Won revenue traceable to a lead (a contact on the deal whose email was a lead)
    lead_emails = {l.get("email", "").lower() for l in leads if l.get("email")}
    traced = 0.0
    for o in won:
        if any(email_of.get(c, "") in lead_emails for c in people[o["id"]]):
            traced += money(o.get("amount"))

    return {
        "today": today, "activity_days": activity_days,
        "n_leads": n_leads, "n_converted": sum(1 for l in leads if converted(l)),
        "n_opps": n_opps, "n_won": len(won), "n_closed": len(closed),
        "people_per_opp": ppo, "n_with_people": len(with_people), "n_no_people": len(no_people),
        "won_total": won_total, "won_no_people": won_no_people,
        "lead_to_win": lead_to_win, "opp_win": opp_win,
        "n_accounts": len(accounts), "account_to_win": account_to_win,
        "stranded": stranded, "stranded_value": stranded_value,
        "won_traced": traced,
        "has_roles": bool(roles),
    }


def pct(x):
    return f"{x * 100:.1f}%"


def usd(x):
    return f"${x:,.0f}"


def report(r, top=20):
    L = []
    w = L.append
    w("# Funnel audit")
    w("")
    w(f"Run {r['today']} on {r['n_leads']:,} leads and {r['n_opps']:,} opportunities "
      f"({r['n_won']:,} won, {r['n_closed'] - r['n_won']:,} lost, {r['n_opps'] - r['n_closed']:,} open).")
    w("")
    if not r["has_roles"]:
        w("**No contact-to-deal links were provided**, so sections 1, 2, 4 (by email) and 5 cannot be read. "
          "Export Opportunity Contact Roles (Salesforce) or include Associated Deal IDs in the contacts export (HubSpot).")
        w("")

    w("## 1. People per deal")
    w(f"Deals with at least one contact attached carry **{r['people_per_opp']:.1f} people on average** "
      f"({r['n_with_people']:,} of {r['n_opps']:,} deals). A lead funnel counts each of those people as a "
      "separate lead, then credits the deal to one of them. The more people per deal, the worse lead conversion "
      "looks, even when nothing is wrong.")
    w("")

    w("## 2. Deals with no contact attached")
    share = r["n_no_people"] / r["n_opps"] if r["n_opps"] else 0
    won_share = r["won_no_people"] / r["won_total"] if r["won_total"] else 0
    w(f"**{r['n_no_people']:,} deals ({pct(share)}) have no contact attached.** "
      f"They hold **{usd(r['won_no_people'])} of {usd(r['won_total'])} in won revenue ({pct(won_share)})**. "
      "In both Salesforce and HubSpot, marketing gets credit for a deal only through a contact attached to it, "
      "so this revenue can never show up in a marketing report, whatever produced it.")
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
      "lives on. Accounts are matched by email domain, or company name for free email addresses.")
    w("")

    w("## 4. Stranded leads")
    w(f"**{len(r['stranded']):,} leads were never converted but had activity in the last "
      f"{r['activity_days']} days and match a deal created after them** (same email domain as a contact on the "
      f"deal, or the same company name). Those deals hold **{usd(r['stranded_value'])}** in open and won value "
      "that marketing cannot see. This is the gap a rep leaves when the meeting happens and the lead is never converted.")
    w("")
    if r["stranded"]:
        w("| Lead | Company | Last activity | Matching deal | Deal stage | Amount |")
        w("|---|---|---|---|---|---|")
        for l, o in sorted(r["stranded"], key=lambda x: -money(x[1].get("amount")))[:top]:
            w(f"| {l.get('email') or l['id']} | {l.get('company', '')} | {l.get('last_activity', '')} | "
              f"{o.get('account') or o['id']} | {o.get('stage', '')} | {usd(money(o.get('amount')))} |")
        w("")
        w("Matching is by email domain and company name, so check the list by hand before acting on it. "
          "Free email domains are ignored.")
        w("")

    w("## 5. Won revenue marketing can trace")
    traced_share = r["won_traced"] / r["won_total"] if r["won_total"] else 0
    w(f"**{usd(r['won_traced'])} of {usd(r['won_total'])} ({pct(traced_share)})** of won revenue has a contact "
      "on the deal whose email was a lead. The rest may still have come from marketing; the CRM just cannot say.")
    w("")

    w("## What to do with this")
    w("- If section 2 or 4 is large, fix the data before arguing about MQLs: create the opportunity and attach the "
      "person automatically when the first meeting is booked, so the rep only ever disqualifies and never converts.")
    w("- Report section 3's opportunity rate next to the lead rate, so nobody budgets off the denominator.")
    w("- Rerun monthly. Section 4 should shrink toward zero once the handoff is automatic.")
    w("")
    return "\n".join(L)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--leads", required=True, help="Salesforce Leads export, or HubSpot contacts export")
    p.add_argument("--opps", required=True, help="Salesforce Opportunities export, or HubSpot deals export")
    p.add_argument("--roles", help="Salesforce Opportunity Contact Roles export (OpportunityId, ContactId)")
    p.add_argument("--contacts", help="Salesforce Contacts export (Id, Email)")
    p.add_argument("--activity-days", type=int, default=90, help="How recent counts as worked (default 90)")
    p.add_argument("--today", help="Override today's date, YYYY-MM-DD")
    p.add_argument("--out", help="Write the report here instead of printing it")
    a = p.parse_args(argv)
    r = audit(load(a.leads, "leads"), load(a.opps, "opps"), load(a.roles, "roles"), load(a.contacts, "contacts"),
              today=parse_date(a.today) if a.today else None, activity_days=a.activity_days)
    text = report(r)
    if a.out:
        with open(a.out, "w") as f:
            f.write(text)
        print(f"Report written to {a.out}")
    else:
        print(text)


if __name__ == "__main__":
    main()
