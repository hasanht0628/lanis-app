# Case data builder: decisions

Every decision the case data builder depends on: what the owner has decided (with the date),
and what is still open. Companion to [case_data_field_map.md](case_data_field_map.md) (which
field comes from where). Started 2026-11-25. When an open item is decided, move it to
"Decided" with the date and the decider.

## Decided

| # | decision | decided | notes |
|---|---|---|---|
| D1 | Itemization date for the validation notice = **charge-off date** (rule `lifecycle.validation.itemization`) | owner, 2026-11-25 | needs attorney confirmation (rule flag) |
| D2 | Amount on the itemization date and interest / fees / payments since then come from the **client's reported figures** (`accounts.extra_data.itemization`) plus any `account_transactions` after them. If the client reported none, the build **fails**; it never prints `$0.00` by assumption. Amount + interest + fees - payments must equal `accounts.current_balance` | owner, 2026-11-25 | needs attorney confirmation |
| D3 | Validation period end = letter date + 5 business days (no Saturdays, Sundays, legal public holidays) + 30 days; no cushion; no roll-forward when it lands on a weekend (rule `lifecycle.validation.period_end`) | owner, 2026-11-25 | needs attorney confirmation; holiday list is per year in the rule |
| D4 | The notice must be mailed on its letter date. If `mail_notice` runs on a later day (a hold delayed it), it does not mail; the notice is regenerated with a new date | owner, 2026-11-25 | outcome `letter_date_passed` -> `step:generate_notice` |
| D5 | Dates print in the case's jurisdiction time zone (rule `documents.jurisdiction_timezone`, by the consumer's mailing state; OH = America/New_York; unmapped state fails) | owner, 2026-11-25 | needs attorney confirmation |
| D6 | NPF's sample file lacks the account number, original creditor and charge-off figures; real YGC files carry them. **No notes parsing.** Intake will map them when the real layout is supplied (O1). Until then NPF cases fail at `generate_notice`, naming the missing fields | owner, 2026-11-25 | |
| D7 | A template package covers one state. The builder **refuses** a letter for a consumer whose mailing state is not the package's state (L01 is not approved for NY/NJ) | owner, 2026-11-25 | owner answered "disapprove" to using L01 for NY/NJ as is |
| D8 | A template's field list is taken from the **template source** (scan of the template, its layout, partials and block overrides), not from `manifest.json` | owner, 2026-11-25 | manifest fix is O3 |
| D9 | `build_case_data(case_id, template_key, *, as_of)`: the builder never reads the clock; the lifecycle passes the moment the gate let the generate step run (`workflow.now()`, passed as `StepInput.as_of`); a hold that blocks the step does not age the letter date | owner, 2026-11-25 | |
| D10 | Masked account number and how many digits print depend on **client settings** (`account_number_display` in `config/clients/<id>.json`) | owner, 2026-11-25 | values per client are O2 |
| D11 | Account type wording (C01, C19) lives in **client settings** (`account_type_labels`), versioned with the template package | owner, 2026-11-25 | wording is O4 |
| D12 | Names print **exactly as stored** (no title-casing). A consumer name that exactly fills the client's name field (NPF: 43 characters) is treated as cut off: intake FLAGs it (`name_may_be_truncated`) and the builder refuses it | owner, 2026-11-25 | overrides the client's test case 003945353 (CSV says ACCEPT; now FLAG) |
| D13 | Attorney bar number and phone go in the firm settings file (`config/firm.json`, `attorneys` keyed by email). No schema change | owner, 2026-11-25 | not built yet (no court document is buildable) |
| D14 | (built in piece 6 as class `approved_once`, D27) L01 is stored as `approved`, linked to the approved attorney pre-demand review (approval id on the step result and the `document.generated` event). Every other template starts as `draft` according to its review field; court filings always need a per-document attorney approval | owner, 2026-11-25 | |
| D15 | Co-borrowers: **not decided** until a real placement file shows them (one consumer per case today) | owner, 2026-11-25 | see O6 |
| D16 | Garnishments: **deferred**; no stage needs them yet | owner, 2026-11-25 | see O7 |
| D17 | A superseded document version becomes `archived` with a `document.superseded` case event naming its replacement (no schema change) | owner, 2026-11-26 | docs/document_approvals.md |
| D18 | C06 Default Judgment Entry: the attorney signs (`attorney_signs`) | owner, 2026-11-26 | |
| D19 | L11 Recurring Payment Authorization (ACH): must include a schedule of all future payments and be signed by the consumer | owner, 2026-11-26 | template change: O13 |
| D20 | Document approvers are reviewer and attorney only (no operators, no trigger change) | owner, 2026-11-26 | |
| D21 | "Staff may send once the template is approved" letters are approved per document (`staff_send`) until the data has proven reliable | owner, 2026-11-26 | L03, L08, L09, L10, L12, L14, L16 |
| D22 | C05 SCRA affidavit: a second, named sign-off by the person who ran or reviewed that DMDC result (reviewed the vendor report is the standard) - checked in code, not just by role | owner, 2026-11-26 | needs who-reviewed-the-report data: O14 |
| D23 | One approval per document; packets later. A rejected document escalates (bad data, not a closing reason) | owner, 2026-11-26 | |
| D24 | Changes requested escalates: someone fixes the data, then `resume` at the generate step (a rebuild from unchanged data gives the same PDF). Later, documents with attorney-written text go back to their drafting step | owner, 2026-11-26 | |
| D25 | L06, L07, AMX02: `staff_send` plus a deterministic rule that blocks the letter when the amount is outside the client's settlement authority | owner, 2026-11-26 | rule + data: O15 |
| D26 | BOA02 and L15 are approved per document (`attorney_review`) | owner, 2026-11-26 | |
| D27 | Approval classes: approved_once (L01 only, covered by the pre-demand approval), staff_send, attorney_review, attorney_signs, as firm rules `documents.approval.*`; who approves comes from the rules, never the manifest text | owner, 2026-11-26 | table in docs/document_approvals.md |
| D28 | Mail and file steps refuse any document that is not the latest approved version, whose stored bytes do not hash to its sha256, or whose approval is not pinned to that sha256 - in code, whatever the playbook says | owner, 2026-11-26 | |
| D29 | Missing roles map to existing ones: supervisor and compliance manager -> attorney; the SCRA affiant is the named-person check (D22), not a role | owner, 2026-11-26 | |
| D30 | Keep the client-specific templates (AMX01-02, BOA01-02, MID01-02): they carry wording those clients require | owner, 2026-11-26 | was O12 |
| D31 | Deadlines are counted by date and take effect at the start of the due day (earliest-date rules) or run out at the end of it (deadlines), in the case's time zone. The 45-day pre-suit wait keeps its due date and now fires at local midnight of that day | owner, 2026-11-26 | docs/events_and_deadlines.md Q1 |
| D32 | Only the federal legal-public-holiday calendar ships; counting in court days refuses to run until an Ohio court calendar (with its source) is supplied | owner, 2026-11-26 | Q2; open item O16. **Superseded by D52**: a best-guess Ohio court calendar now ships, refused in production until confirmed |
| D33 | A dated event that happened on or before its deadline but is reported after the deadline elapsed escalates (no automatic re-route) | owner, 2026-11-26 | Q3 |
| D34 | One await at a time per case; parallel clocks are piece 8's "background deadlines" | owner, 2026-11-26 | Q4 |
| D35 | Agent / vendor reports of events that need verification are recorded as unverified and resolve nothing until piece 5 verifies them | owner, 2026-11-26 | Q5 |
| D36 | Stored definitions without `reported_by` default to today's reporter roles (operator, reviewer, attorney, firm_admin) | owner, 2026-11-26 | Q6 |
| D37 | A deadline is never left open: an interrupted `wait` / `await` cancels it | owner, 2026-11-26 | Q7 |
| D38 | Events that resolve awaits are `dated`: the report gives `occurred_on`, stored as the case event's `occurred_at` (the report time stays in `recorded_at`) | owner, 2026-11-26 | Q8 |
| D39 | Holiday calendars are versioned in `policy_rules` (`rules/calendars.yaml`, rule keys `calendar.*`), no new table | owner, 2026-11-26 | Q9 |
| D40 | **An unverified report can make a case safer, never move it forward.** An unverified bankruptcy notice, death notice, dispute (any event with a hold) still opens its hold - a hold only stops actions, so a false one costs a delay, while a missed real one could mean contacting someone in bankruptcy. An unverified report never resolves an `await`, releases a hold or triggers a document | owner, 2026-11-26 | refines D35; the hold part is built now, verification itself is piece 5 |
| D41 | Two dispute holds: `dispute` (unchanged: intake's unverified prior dispute; late or oral disputes - suit and judgment only) and `dispute_pending` (a reported dispute or original-creditor request: all collection stopped until the response is mailed). A late or oral dispute is swapped from `dispute_pending` to `dispute` by rule | owner, 2026-11-26 | docs/disputes.md Q1 |
| D42 | Dispute rules ship with their sources marked for confirmation; the items with no known source are listed for Yale and nothing is built for them until answered | owner, 2026-11-26 | Q2 |
| D43 | A returning side stage re-runs the interrupted step. The 45-day pre-suit clock RESTARTS: it counts from the later of the notice mailing and the dispute-response mailing, until Yale decides | owner, 2026-11-26 | Q3; rule `lifecycle.suit.earliest_after_notice` |
| D44 | An unverified dispute report still opens `dispute_pending` (D40), but only a verified one routes the case into the response stage | owner, 2026-11-26 | Q4 |
| D45 | An approval may carry structured choices (`DecisionInput.choices`), checked against the step and stored on the approval task's `result_refs` (no new column) | owner, 2026-11-26 | Q5 |
| D46 | A document step may choose its template at run time (`templates` + `template_from`); the approval class follows the chosen template and the release check still pins the exact PDF | owner, 2026-11-26 | Q6 |
| D47 | Enclosures are `account_media` documents attached by a person (`make doc-attach`, PDFs only; who and when recorded), recorded on the letter's build (id, version, sha256) and re-hashed before sending | owner, 2026-11-26 | Q7 |
| D48 | A dispute on a case whose L01 has no stored validation end date (built before this change) is treated as timely | owner, 2026-11-26 | Q8 |
| D49 | Test fixtures: only the PDFs the tests need, copied from the owner's synthetic account document set into `tests/fixtures/` | owner, 2026-11-26 | Q9 |
| D50 | Letters are signed by the firm with no title (P7) and carry the short debt-collector statement (P8), marked for confirmation; the statement's wording needs Yale before production use | owner, 2026-11-26 | Q10 |
| D51 | Sending is a `deliver` step whose channel comes from firm rules. Mail is built; email is designed only (recorded consent + a rule allowing email for that letter type; a bounce = not sent, fall back to mail) | owner, 2026-11-26 | docs/disputes.md "Delivery" |
| D52 | **Best guesses with a production gate.** Where Yale has not answered, the rules use best-guess legal values (answer period, day counting, mail days, the Ohio court calendar from R.C. 1.14), each marked `needs_attorney_confirmation: true` with the source it is based on. Outside local/test the engine refuses ANY rule or calendar marked `needs_attorney_confirmation` or `placeholder` (reading its values raises `UnconfirmedRuleError`), the same way fake vendors are refused; `make rules-status` lists them. Confirming a rule = removing the flag (an attorney's decision) + `make load-rules` | owner, 2026-11-26 | `app/rules/repository.py`; O32 |
| D53 | Suit readiness is a deterministic check of C01's use_when (notice mailed and the pre-suit period run, not returned; no hold blocking suit; within limitations; SCRA fresh by the client's rule; account documents and, for debt buyers, a bill of sale; venue known), each condition a firm rule; failures escalate naming the conditions; then an attorney suit-readiness approval. A `mail_returned` event (no hold) records returned mail | owner, 2026-11-26 | docs/litigation.md Q1 |
| D54 | A payment received during the answer period ends the case at `payment_review` for now | owner, 2026-11-26 | Q2 |
| D55 | Background deadlines: declared in the definition (started by a verified event, closed by events), each a timer beside the main path; on elapse they escalate or open a hold. The counterclaim reply escalates | owner, 2026-11-26 | Q3; refines D34 |
| D56 | C05's signer is the person who approves the `scra_reviewed` step (reviewer or attorney) - the named DMDC reviewer (D22) | owner, 2026-11-26 | Q4 |
| D57 | A court directory rule (`courts.directory`, placeholder) with fictional synthetic courts only | owner, 2026-11-26 | Q5 |
| D58 | Synthetic seed data for the litigation gaps: client addresses, a client affiant, an attorney bar number / phone in `firm.example.json`, last payment dates, a chain of title for the debt buyers | owner, 2026-11-26 | Q6 |
| D59 | One e-filing for the complaint + C02, one for C04 + C05 + C06 (`court_efile/file_documents`) | owner, 2026-11-26 | Q7 |
| D60 | Firm-policy escalation timers with no legal source: 10 days for the clerk's case number, 60 days for a default judgment decision | owner, 2026-11-26 | Q8 |
| D61 | `case.defendant_contact` comes from a `defendant_contact` event reported by staff | owner, 2026-11-26 | Q9 |
| D62 | C06 prints $0.00 post-filing payments when no payment records exist (`payment_records` is the record) | owner, 2026-11-26 | Q10 |
| D63 | The lawsuits row is created when the attorney approves suit readiness (`open_lawsuit`, status `preparing`), not at e-filing: the complaint is built from it. The claim is frozen there (principal = current balance, rule `litigation.claim`, plus the attorney's choices); re-preparing is allowed only while it is still `preparing` | build, 2026-11-26 (within D53/D59) | `app/services/litigation.py` |
| D64 | Background deadlines outlive an ending: a lifecycle that ends while one is open keeps running until it is closed; one that runs out after the ending leaves an escalation task for a person (nothing to interrupt). After the ending only an event that closes an open background deadline is accepted | build, 2026-11-26 (within D55) | `app/workflows/case_lifecycle.py` |
| D65 | `answer_filed` and `counterclaim_filed` open an `answer_reported` hold (restricts `default_judgment`), even from an unverified report: an agent's report of an answer can stop a default but never moves the case (D40) | build, 2026-11-26 (applies D40) | playbook |
| D66 | An event resolves at most one await: an await that runs again (after a re-service) does not pick up the report an earlier run already took | build, 2026-11-26 | `app/services/deadlines.py` `open_await` |
| D67 | A `mail_returned` or `defendant_contact` report counts whether verified or not (the safer side, D40): returned mail fails suit readiness; contact sends a default to a person and adds the certificate of service to C04 | build, 2026-11-26 (applies D40) | |
| D68 | Sign-off rules (whatever the playbook says): no `file_lawsuit` step without an approved suit-readiness review in the plan; no `default_judgment` step without the named DMDC reviewer's approval (D22, D56) | build, 2026-11-26 | `lifecycle.signoff.file_lawsuit`, `.default_judgment` |
| D69 | `attorney_signs` (`signer: approver`): a court document names the lawsuit's assigned attorney, and only that attorney may approve it (the document records `signer_user_id`) | build, 2026-11-26 (applies D18) | `app/services/document_approvals.py` |
| D70 | C03 after a refusal prints the clerk's ordinary-mail date from the `service_refused` report's `ordinary_mail_on` detail (refused without it); the C02 re-issue says, factually, when certified mail came back unclaimed; before the clerk's filing date, documents filed with the complaint print the filing day (D59) | build, 2026-11-26 | field map, docs/litigation.md d |
| D71 | Default judgment order: fresh DMDC check -> the reviewer's approval -> the defendant-contact check -> C04, C05, C06 (each approved) -> the amount check -> SCRA still fresh right before filing (stale: re-check, re-review, rebuild) -> file | build, 2026-11-26 | playbook |
| D72 | `judgments.interest_rate` stores the rate as a fraction (5% -> 0.05); the text reported stays in `metadata` | build, 2026-11-26 | |
| D73 | Inbound documents: hardship is protective too - its hold opens before verification, like dispute, original-creditor request, cease, attorney representation, bankruptcy, death, fraud, complaint, answer and counterclaim | owner, 2026-11-26 | docs/inbound_documents.md Q1 |
| D74 | **An agent's report is never verified**, whatever the event's `needs_verification` says (that flag keeps its meaning for vendor feeds). Refines D35 | owner, 2026-11-26 | Q2 |
| D75 | **Only a verified report routes a case**, for every hold (bankruptcy -> closing review only after verification); an unverified report still opens its hold at once (D40). Generalises D44 | owner, 2026-11-26 | Q3 |
| D76 | The received date is recorded at ingest (`ingestion_items.physical_received_at`), never at verification. Consumer mail counts from that date (D38); court notices from the date the document shows; both are kept | owner, 2026-11-26 | Q4 |
| D77 | Extra inbound types: `returned_mail` -> `mail_returned`, `court_filing_notice` -> `complaint_filed`; an answer with a counterclaim proposes both events. A verified returned mail fails the suit-readiness "not returned" check and flags the consumer's address (the notice pre-print check then fails) | owner, 2026-11-26 | Q5 |
| D78 | Matching rules in order: court case number, our reference, full account number, last 4 digits + name, name + address. Several candidates or disagreeing identifiers: the protective hold opens on **every** candidate case; no match: top of the queue with a same-day escalation | owner, 2026-11-26 | Q6 |
| D79 | Verification wait (`inbound.verification_wait`, firm policy, marked for confirmation): protective and court documents 1 business day, others 3, unmatched protective items the same day; on elapse escalate, the hold stays | owner, 2026-11-26 | Q7 |
| D80 | Rejecting a proposal (or confirming it on another candidate case) releases the holds it opened only as the hold's `release_roles` allow; otherwise the rejection is recorded and an attorney task releases them | owner, 2026-11-26 | Q8 |
| D81 | Synthetic inbound set: letters and court notices rendered by Gotenberg, plus about 10 PDFs copied from the synthetic account-document dataset; low confidence only marks an item in the queue and never suppresses a protective hold (signals win); one Temporal workflow per item | owner, 2026-11-26 | Q9-Q11 |
| D82 | `make eval-inbound` (live, synthetic only) runs before each merge and on any prompt or model change; any safety miss fails it | owner, 2026-11-26 | Q12 |

## Open

| # | decision needed | who | blocks |
|---|---|---|---|
| O1 | The real YGC layout for each client: positions of the account number (client's and original creditor's), original creditor name and address, charge-off date and balance, interest / fees / payments since charge-off, purchase / bill-of-sale date and seller | owner / client | L01 for every YGC client; chain of title for C01 |
| O2 | `account_number_display` per client: how many digits (Amex 5, others 4?) and the mask (proposed `xxxx` + digits). All 15 client files carry the proposed default now | attorney | correct masking per client |
| O3 | Fix `manifest.json` `fields` to match the templates (`served_document` is listed for 55 templates but only C18 reads it; `defendants` / `party_represented` are listed on every letter but no letter reads them; `claim.principal`, `consumer.name`, `recipient.firm`, `defendants[].attorney_address`, `plaintiff.address`, `cease.remedy`, `claim.interest_from` are read but not listed). A package change: every template gets a new version on the next `make load-templates by=<attorney>` | attorney | nothing (the builder uses the scan) |
| O4 | Account type wording for court filings (`account_type_labels`): proposed credit card, retail credit card, personal loan, auto loan deficiency | attorney | C01, C19 |
| O5 | Attorney confirmation of rules D1-D5 (`needs_attorney_confirmation: true` until then), including the yearly legal-public-holiday list | attorney | production use of L01 |
| O6 | Co-borrowers / second defendant: `accounts.extra_data` list of consumer ids, or a link table (schema change) | owner, when a real file has them | second-borrower notices, C01 with two defendants |
| O7 | Garnishment storage: `court_activities` rows with metadata, or a `garnishments` table (schema change) | owner, when stages 09-10 start | C22-C25, C28, L21, L22 |
| O8 | Where counsel details live (consumer represented by an attorney): proposed `payload.counsel` on the `attorney_representation` event | owner | every letter to a represented consumer (the builder refuses those today) |
| O9 | Received dates for disputes / cease / hardship / complaints: proposed `payload.received_on` on those events (today only the time it was reported) | owner | L02, L04, L05, L14, L15, L17, L18 |
| O10 | Firm rules P7-P20 in the field map (letter signer, mini-Miranda, settlement windows, hardship list, litigation defaults, judgment interest, garnishment defaults) | attorney | the letters and court documents that use them |
| O11 | Gap homes G3-G5, G9-G11, G14, G15, G17 in the field map (all existing columns / package settings) | owner | the templates listed there |
| O13 | L11 template change: schedule of all future ACH payments (`plan.payments[]` in the case schema) + consumer signature block, and a "signed authorization received" wait before the first debit | attorney (wording) / owner | L11 |
| O14 | Record who reviewed each DMDC report (e.g. a `scrub.reviewed` case event by user), so C05's named sign-off can be checked | owner | C05 |
| O15 | Client settlement authority (per client: max discount / min percent, by balance band?) as firm rules, and where the offered amount is stored | owner / clients | L06, L07, AMX02 |
| O16 | Ohio court calendar: start from R.C. 1.14 (Ohio legal holidays), then the closure lists of the courts the firm actually files in - only those courts, not all of Ohio. Yale to name the courts; each court's calendar is its own versioned `calendar.*` rule with its source | owner / Yale | counting in court days (litigation, piece 8) |
| O17 | Confirm the approval class of all 56 templates (docs/document_approvals.md, D27), including the rows marked ⚑, the per-document choices in D21, D25 and D26, and the role mapping in D29 (supervisor and compliance manager -> attorney). The ⚑ pre-conditions (fresh SCRA before C04; amounts matching across C04, C05 and C06; the C13 confirmations; the second-dismissal warning on C11; client written authorization before a capias on C20) should become code checks | attorney | production use of any document other than L01 |
| O18 | Confirm D12: a name that fills the client's whole name field is FLAGged as possibly cut off. This overrides the client's test case 003945353 (CSV says ACCEPT); decide whether to tell NPF | attorney / owner | NPF intake expectations |
| O19 | C05 affiant standard (D22): is "reviewed the vendor's DMDC report" enough for the person who signs the affidavit, or must they run the search themselves? | attorney | C05 |
| O20 | Intake footprint: `intake.footprint` only excludes FL, so NY / NJ consumers pass intake and are then refused at the notice (D7). Should the footprint be an allow list (Ohio only)? | attorney / owner | real placements outside Ohio |
| O21 | Statute of limitations: the only state rule is `intake.sol.NY` (3 years) plus the client-calculation fallback; there is no Ohio rule. The Ohio periods by debt type and which date starts them | attorney | intake of real Ohio accounts |
| O22 | Suit minimum: `intake.suit_minimum` is a placeholder ($250.00) | attorney / owner | intake of real accounts |
| O23 | Timings from the 2023 lifecycle map: SCRA result no older than 30 days at the pre-demand review (`lifecycle.scrub.scra_max_age_pre_demand`) and 45 days from the mailed notice to the earliest suit date (`lifecycle.suit.earliest_after_notice`) | attorney | production use of the lifecycle |
| O24 | Holds where the client's test file overrode the 2023 map: dispute blocks suit only (map: all collection), cease and desist blocks calls / texts / emails only, SCRA active duty blocks default judgment only, deceased goes to a person (map: close). Also: should a dispute received after the notice be a separate hold type that stops all collection? | attorney | production use of the lifecycle |
| O25 | Litigation counting rules for piece 8 (docs/events_and_deadlines.md): the answer period (Civ.R. 12(A), 28 days after service), how days are counted (Civ.R. 6(A): day of the event excluded, a last day on a weekend or legal holiday rolls forward, short periods skip weekends and holidays), extra days for mail service (Civ.R. 6(D)). These sources were named from general knowledge and need checking against the current rules. Also confirm D31 (earliest dates take effect at the start of the day, deadlines run out at its end) and D33 (an event reported after its deadline escalates) | attorney | every litigation deadline |
| O26 | Represented consumers: what the firm sends to the consumer's attorney instead of the consumer (an attorney copy of L01? which other letters?). Where counsel's details are stored is O8 | attorney | letters to represented consumers |
| O27 | Disputes: is answering late or oral disputes (and blocking suit until answered) right; may a verification be sent after a cease-and-desist (L04); what a dispute received before the validation notice is mailed does to the notice and its timeliness | Yale | the dispute rules (`disputes.late_or_oral`, `disputes.cease_on_file`, `disputes.timely`) |
| O28 | The pre-suit clock after a dispute: restart (built, D43), continue, or pause | Yale | `lifecycle.suit.earliest_after_notice` |
| O29 | Letter signer (P7) and the debt-collector statement wording (P8, 15 U.S.C. 1692e(11)) | Yale | every letter but L01 |
| O30 | Email delivery: the 12 CFR 1006.42 conditions (and 1006.6(d)(4) for email addresses) before any letter is emailed | Yale | email delivery (designed, not built) |
| O31 | Every hold that stops contacting the consumer (bankruptcy, deceased, litigious, represented, client recall, complaint, fraud, hardship) also stops a dispute response (`send_dispute_response`) - conservative default, built; confirm, especially bankruptcy (automatic stay) and represented consumers (answer their attorney instead, O26) | Yale | dispute responses on held cases |
| O32 | Confirm the best guesses: `litigation.answer_period` (28 days, Civ.R. 12(A)(1)), `litigation.reply_to_counterclaim` (28 days + 3 for mail, Civ.R. 12(A)(2), Civ.R. 6), the counting method (Civ.R. 6(A), R.C. 1.14: exclude the first day, roll past weekends and legal holidays), and `calendar.oh_courts` (R.C. 1.14 holidays incl. Juneteenth; observed dates); then add each filing court's own closures (O16) | Yale | litigation deadlines; nothing in production until confirmed (D52) |
| O33 | Confirm the litigation best guesses in docs/litigation.md b): suit readiness (notice, limitations incl. the borrowing statute, SCRA freshness incl. Barclays' 1 business day, account documents, venue under 15 U.S.C. 1692i), the claim (principal, contract interest), service (certified then ordinary mail, 6 months), default (Civ.R. 55(A) notice if the defendant appeared), judgment interest wording, the firm timers (D60), and the synthetic court directory. Also: filing must happen BEFORE the limitations anniversary (the check fails on the day itself); venue by the consumer's ZIP (the real test is the court's territory); C03 after a refusal (is the motion right, and which date: D70); the C02 re-issue wording; whether a payment during the answer period should keep the suit going (D54) | Yale | litigation in production (refused until confirmed, D52) |
| O34 | Confirm the inbound verification wait (`inbound.verification_wait`, D79: 1 business day for protective and court documents, 3 for others, the same day for unmatched protective items) and whether a dispute received by mail should count from the day it was received or the day it was scanned (D76) | Yale | inbound documents in production (refused until confirmed, D52) |

## For Yale (attorney decisions, by when they are needed)

Items marked attorney in the open table, plus the rules carrying `needs_attorney_confirmation:
true` (`make rules-status` lists every one in force). Outside local/test the engine refuses
all of those rules until they are confirmed (D52). Added 2026-11-26.

**Before any real notice is mailed**
- O5: confirm D1-D5 (itemization on the charge-off date, the client's reported figures, the
  validation end date with no roll-forward, mailing on the letter date, Ohio time zone) and the
  legal-public-holiday calendar (`calendar.us_federal_holidays`).
- O2: how each client's account number is masked.
- O23: the 30-day SCRA freshness and the 45-day wait before suit.
- O24: the hold rules where the client's test file differs from the 2023 map.
- O18: the cut-off-name rule that overrides NPF test case 003945353.

**Before real accounts are taken in**
- O20: footprint as an Ohio-only allow list.
- O21: Ohio statute-of-limitations periods.
- O22: the real suit minimum.

**Before any other document is used**
- O17: the approval class of every template (docs/document_approvals.md) and the ⚑ checks.
- O19: the C05 affiant standard.
- O26: what goes to a represented consumer's attorney.

**Before litigation (piece 8)**
- O25 / O32: answer period, day counting and mail days - best guesses now ship in
  `rules/baseline_rules.yaml` (`litigation.*`), refused in production until confirmed.
- O16 / O32: the Ohio court holiday calendar - a best guess from R.C. 1.14 ships as
  `calendar.oh_courts` (confirm the list, especially Juneteenth, and add each filing court's
  closures).
- O4: account-type wording in court filings.

**When those templates are built**
- O10: firm rules P7-P20 (letter signer, mini-Miranda, settlement windows, hardship list,
  litigation defaults, judgment interest, garnishment defaults).
- O13: L11 wording (ACH schedule and consumer signature).
- O3: fixing the manifest field lists (re-versions every template; no urgency).

**Disputes (piece 8, part 1) - before any dispute response is mailed**
- O27: answering late or oral disputes and blocking suit until answered; verifying after a
  cease-and-desist (L04); a dispute received before the validation notice is mailed (stop the
  notice? timely?).
- O28: the pre-suit clock after a dispute (restart is built for now).
- O29: P7 signer and the P8 debt-collector statement wording.
- O31: which holds should also stop a dispute response (all contact-stopping holds do now).
- The dispute rules' sources (12 CFR 1006.38 paragraphs, 15 U.S.C. 1692g(b), 1692c(c),
  1692e(8), 1692e(11)), marked `needs_attorney_confirmation` in `rules/baseline_rules.yaml`.

**Before any letter is emailed**
- O30: the 12 CFR 1006.42 conditions for delivering required disclosures electronically
  (the consumer's consent / E-SIGN, or the 1006.42(c)/(d) alternatives for validation notices),
  the 1006.6(d)(4) safe harbor for the email address used, opt-out notices, and that a bounce
  means not delivered.

**Litigation, part 1 (piece 8) - before any suit is filed**
- O33: every litigation best guess in `docs/litigation.md` b) (`litigation.*`, `intake.sol.OH`,
  `courts.directory`), each marked in `rules/baseline_rules.yaml`; `make rules-status` lists them.
- O32: the answer period, counterclaim reply and mail days, and the Ohio court calendar.

**Inbound documents (pieces 4 and 5) - before real mail is read by the agent**
- O34: the verification wait (D79) and the received-date rule for mail (D76).
- Whether an attorney-representation letter's counsel details should be stored (still O8).
