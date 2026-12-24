# Spec: fix_deals.py, attach demo requests to the deal they belong on

## The problem

Someone asks for a demo. A rep takes the meeting and works the deal, but the person who asked is never
attached to it in Salesforce. `funnel_audit.py` finds these people and writes them to
`hand_raisers_off_deal.csv` and `stranded_leads.csv`. Nothing in this repo acts on that list yet.

`fix_deals.py` is the next step. It proposes which deal each person belongs on, waits for a person to
approve each row, writes only the approved rows, and checks each one by reading it back. Then you run the
report again and see the change.

**What it claims.** It recovers which leads became revenue. It does not win deals, and nothing in this repo
may say it brings in more revenue.

## Scope

In:

- `export`: pull the four CSV files the report reads, straight from Salesforce.
- `plan`: turn the report's lists into a plan a person can approve in a spreadsheet.
- `apply`: write the approved rows, one at a time, with an undo record saved before each write.
- `undo`: remove the contact roles this tool created.

Out:

- HubSpot writes. HubSpot workflows can already create a deal when a meeting is booked. The README says so.
- Creating deals. Changing a deal's owner, stage or amount.
- Running on a schedule, a server, or any other service.

`funnel_audit.py` stays read-only and offline. The fix step is a separate script because it does connect to
Salesforce, and the README says that plainly.

## Prior art

A GitHub search found only small demos. The nearest is a dry-run tool that adds call attendees to a deal as
contact roles. None of them starts from a list of leads that were left off a deal, converts leads into an
existing deal, or keeps an undo record.

## What Salesforce does (checked on a developer org, API 68.0)

- SOAP `convertLead`, called with an ordinary access token, converts a lead into an existing account and deal
  when `accountId` and `opportunityId` are given. No extra deal is created.
- It creates the contact and a contact role on the deal, with no role name and not primary.
- If the deal's lead source is blank, it is filled from the lead. This includes deals already won, so it can change past
  reports by lead source.
- A converted lead cannot be un-converted.
- The status given must be a lead status marked as converted in that org.

## Decisions

**1. The list is a pointer, not a source of facts.** `plan` takes only `lead_id` and `deal_id` from the list
and reads everything else live. `apply` reads it all live again, one row at a time, right before each write.
`plan` and `apply` use the same function to work out a row, so they can't drift apart.

**2. How strong a match has to be.**

| Match | Result |
|---|---|
| The lead's email is the email of a contact on the deal's account | proposed |
| The lead's work email domain is the account's website domain | proposed |
| The lead's email domain is that of a contact on that account, and not its website | needs a person |
| Company name only, or nothing | needs a person |

Personal email domains (gmail.com and others) never count as a domain match. The list is the one
`funnel_audit.py` already uses. No list has every email provider, and two strangers at one it misses look like
colleagues, so a colleague's domain without the website is never enough.

These also go to a person, however strong the match is:

- more than one live deal: one row for each deal, and the person picks one
- another account shares the company name or the email domain, or holds a contact with the lead's email
- the contact with the lead's email has another name (compared as below). An address like info@ is shared, so the
  email alone doesn't say who the lead is. The reason names the contact the row would attach
- two contacts on the account have the lead's email. The row uses the one with the lead's name, or else the oldest
- a contact with the lead's email sits on a different account, because converting would make a second one
- a contact on the account, or on any role of the deal, has the lead's name (ignoring case, accents, spacing and
  punctuation) and isn't the contact the row uses. People are matched by email, so someone on the deal under another
  email, or none, would otherwise be converted into a second contact
- a contact on a role of the deal shares the lead's last name ("A. Lee" and "Ann Lee"). On the account alone that is
  no reason, because two people at one company often do
- a role of the deal has a contact this user can't read, neither name nor email

"Live" means open, or won and created on or after the lead. That is the report's meaning, plus older deals
that are still open.

**3. A contact and an unconverted lead with the same email.** The row's action is `attach`: the existing
contact is attached to the deal and the lead is left as it is. Converting would risk a second contact, and it
can't be undone. Attaching can. The report counts the person as on the deal either way, because it matches the
lead's email to the emails on the deal. The plan says the lead stays open.

**4. What is skipped.** Already on one of the candidate deals, already converted, lead or deal deleted (or not
visible to you), deal lost, deal with no account. Each skipped row says why. Skipped rows can't be approved.

An already converted lead is skipped even when its contact is on the right account and missing from the deal.
The reason names the contact so a person can attach it by hand.

Every row, skipped or not, lists the people on its deal by name and email in `on_deal`, up to ten and then a count.
Names can differ in more ways than any rule covers (nicknames, a changed surname, another spelling), so the tool
shows what it saw and a person decides.

**5. Approval.** Only the word `yes` in the `approve` column counts. Conversions also need
`--convert-leads`. Without it they are listed and not run. Two approved deals for one lead: neither is written. Two
approved rows for one person on one deal (the same email or the same contact): only the first is done.
`plan` will not overwrite a plan that already has approvals in it.

**6. What "changed since the plan" means.** `apply` refuses a row when the lead's name, email or company, the
contact or its name, the action, or the deal's name, stage, amount or account is different from the plan; when a new live
deal, a new account with the same name or domain, or a new contact with the lead's email has appeared, on any account
or none; when someone who may be this person (same name, same last name on the deal, or a contact on the deal that
can't be read) has turned up on the deal or the account; when the people on the deal are not the ones the plan
listed, also past the tenth; when the match is weaker than it was; or when
the conversion would now fill a lead source the plan didn't mention. It names what changed. Changes our own
earlier rows cause, such as a colleague's conversion filling the lead source first, don't count. Nor do people that other approved rows
of the same plan put on the deal, in this run or an earlier one with the same undo record: the reader said yes to
them. Otherwise two people from one company could never be approved together. One thing does count: a row that puts
someone with the same name or last name on the deal. The later row is then refused, and a new plan names that contact.

**7. Undo record.** One JSON line is written and forced to disk before each write, and a second one after.
Only ids, no names or emails. If the program dies between the two, the next `apply` or `undo` looks in Salesforce
for a contact role on that deal, for that contact, by the same user. If there is one, the record is finished and
marked `found`: the person is on the deal, so nothing is written again. But the token belongs to a person, who could
have added the role by hand, so `found` is not proof that the tool made it.

A line cut short by a crash is fine as long as the write it belongs to is still known. Any other record that can't
be read is counted and said, the rest is still used, and the exit code is 1, because a write may be missing.

A write is never retried by itself. When a write gets no clear answer, the tool looks for the change in Salesforce.
"No clear answer" is a dropped connection, a timeout, any 5xx, an answer that can't be read, or any SOAP fault
except the few that come before any work is done, such as an expired token. An error message that can be read is not
proof that nothing was written.

If the change isn't there either, the row is `UNKNOWN` and the run stops, because the write can still finish after
the tool has looked. Writing a second row for the same person then could put them on the deal twice. The next run
looks again. It writes nothing until it finds the change or 10 minutes have passed since the write was sent.
Salesforce ends any transaction by then. Only the undo record knows about the wait, so the message gives its full
path and says to keep using it if the plan is moved or made again.

Two people can share an undo record. A run never finishes a record another Salesforce user left open: it looks for
that user's work and can't be sure it sees it. It says whose it is, and `apply` writes nothing.

Not finding a change proves nothing unless this user can read the record it belongs to: the deal for a contact role,
the lead for a conversion. If they can't, or they see no contact roles at all, the record stays open.

**8. Undo.** Deletes a contact role only if Salesforce confirmed creating it by answering with its id, and it is
still the same deal, contact, role and primary flag as when it was made. A role marked `found` is listed with its id
and a link to the deal, and left for a person. If someone has given it a role since, it is in use and is left alone. Conversions are listed as
not undoable.

Not finding the contact role means it's gone only if this user can read the deal it was on, and sees at least one
contact role somewhere. Otherwise the record stays open, the row says so, and the exit code is 1. A deleted deal looks
the same as a hidden one, so the message names both.

**9. Checking the write.** "Verified" means the person was read back on the deal, and the deal's owner, stage
and amount are what they were before. A write that got no clear answer and was found by looking is counted as "found",
not "written", because someone may have done it by hand. If automation in the org changed one of them, the row says
so. If the person
is on the deal more than once, by the same contact or by two contacts with one email, the row says so and a person
removes the extra one. The same goes for a contact with the same name that wasn't there when the row was checked.

If Salesforce confirmed a contact role but it can't be read back, a later run doesn't add it again. It gives the id
to a person.

Two runs with the same undo file can't run at once: the second is refused. Two runs with different undo files aren't
locked against each other, and on Windows no two runs are. They could both add one person at the same moment. The
read-back above is what catches it, if the two contacts share an email or a typed name.

**10. Failures.** One bad row doesn't stop the others. An expired token or a used-up request limit does, because
every later row would fail too. So does a write whose result is unknown. Any refused, failed, unknown or unverified
row makes the exit code 1.

**11. Safety of the text.** CSV cells from the CRM that a spreadsheet would run as a formula get a leading
apostrophe. Everything put into a query or XML is escaped. Ids are checked for shape. Terminal control
characters from the CRM are removed before printing. The token is sent only to the address in
`SF_INSTANCE_URL`, only over https (plain http is allowed for localhost), and redirects are refused.

## Differences from the design

- The design allowed a "linked company ID" as a safe match. A Salesforce lead has no linked account until it is
  converted, so there is no such ID to match on. An exact email match takes its place as the strongest match.
- The design named three limits on ambiguity. This adds two: duplicate contacts on the account, and the same
  email on another account.
- `sf org display` no longer prints the access token in current versions of the Salesforce CLI. The README
  gives `sf org auth show-access-token` for the token and `sf org display` for the address.

- The report's list of personal email domains is longer now (yahoo.co.uk, gmx.at, cox.net and others). The report
  and the plan share it. With the short list, two strangers with yahoo.co.uk addresses looked like colleagues.

## Known limits

- A write that got no answer and finishes more than 10 minutes later could put the person on the deal twice.
- A cell the spreadsheet rewrote, such as a deal named "Mar 2026" turned into a date, is refused as a change. Accepting it
  by an id or a checksum would also accept a sheet where one column was sorted without the others, and then the name the
  person approved is not the deal that gets written.
- Accounts that share a name are found by the longest word in the name, so "DataDog" and "Data Dog" are not
  seen as the same.
- You see only what your Salesforce user can see. A duplicate contact hidden from you can't be warned about.
- The tool only offers deals on the account of the deal in the list. If the right deal is on the other account
  with the same name, attach the person by hand.

## Gates

Run before every commit. No network, no key.

| Area | Command |
|---|---|
| Report (still read-only and offline) | `python3 -m unittest test_funnel_audit` |
| Fake Salesforce | `python3 -m unittest test_fake_salesforce` |
| Connection, errors, export | `python3 -m unittest test_fix_connect` |
| Plan | `python3 -m unittest test_fix_plan` |
| Apply | `python3 -m unittest test_fix_apply` |
| Undo | `python3 -m unittest test_fix_undo` |
| Demo and README examples | `python3 -m unittest test_demo` |
| Everything | `python3 -m unittest` |
