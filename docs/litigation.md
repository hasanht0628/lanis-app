# Litigation, part 1 (piece 8, step 1: the plan)

Suit readiness -> complaint -> filing -> service -> answer period -> default judgment, on branch
`feat/litigation` (from `feat/disputes`). Written 2026-11-26; **built 2026-11-26** (step 0 the
gate, step 2 the stages, step 3 the tests). Every legal value here is a best guess (D52): a firm
rule marked
`needs_attorney_confirmation: true` with its source, listed by `make rules-status`, refused
outside local/test, and added to "For Yale" (new items O33+). Where a source is from my general
knowledge it says so; those need checking against the current rules.

## As built (differences from the plan below)

The owner took the recommendations for Q1-Q10 (D53-D62). Building it added D63-D72
(docs/case_data_decisions.md):

* **The lawsuit row** is created when the attorney approves suit readiness (`open_lawsuit`, the
  first step of 07; D63), so the complaint is built from it; the e-filing marks it `submitted`.
* **`answer_reported` hold**: `answer_filed` / `counterclaim_filed` also open a hold that stops a
  default judgment, even from an unverified report (D65).
* **Sign-off rules** `lifecycle.signoff.file_lawsuit` / `.default_judgment` (D68); **only the named
  attorney** may approve a document they sign (D69).
* **Default-judgment order** (D71): DMDC check -> `scra_reviewed` -> `default_notice_check`
  (`litigation.default.notice_if_appeared`) -> C04/C05/C06 -> `amounts_match` ->
  `default_scra_fresh` right before filing -> file.
* **Background deadlines outlive an ending** (D64); an event resolves one await only (D66).
* `litigation.answer_period` counts from `service_perfected` (the event the playbook records);
  `litigation.service_deadline` counts in `calendar_months` (new unit in the deadline math).
* `service_refused` carries `ordinary_mail_on` (the date C03 prints, D70).
* Rule 18 is the `default_judgment_amounts` check (no rule needed). The `file_document` stub is
  gone (replaced by `file_documents`).

## Step 0 (built): the production gate

* Outside local/test, reading any value of a rule or calendar marked `needs_attorney_confirmation`
  or `placeholder` raises `UnconfirmedRuleError` naming it (`app/rules/repository.py`,
  `RefusedParameters`); the step fails and the case escalates with that name. Rendering refuses a
  flagged settings file (firm / state / client) the same way (`app/documents/render.py`).
  Configuration loaders (workflow validation) read rules unchecked.
* Every flagged rule, calendar and settings file names its For Yale item (`for_yale`) and source;
  `make rules-status` lists them: today 41 of 57 (25 rules and calendars, 16 settings files).
* Tests: refused in a production-like run (the case escalates at `scra_freshness`, naming
  `lifecycle.scrub.scra_max_age_pre_demand@v1`), allowed in test; rules-status output; renderer.

## a) The stages in YAML

The pre-suit wait now leads into the litigation stages instead of ending:
`wait_suit_eligibility: elapsed: stage:suit_readiness`. Disputes keep working at any time (the
returning `dispute_pending` hold); bankruptcy etc. route as today.

```yaml
events:                                   # all dated; court events also write court_activities
  mail_returned:      {title: A letter came back undeliverable, reported_by: [operator, reviewer, attorney]}
  complaint_filed:    {title: Complaint accepted by the clerk, court: true, needs_verification: true, dated: true,
                       details: {court_case_number: {text: true, required: true}, judge: {text: true}}}
  service_perfected:  {title: Service completed, court: true, needs_verification: true, dated: true,
                       details: {method: {one_of: [certified_mail, ordinary_mail, personal, residence], required: true}}}
  certified_mail_unclaimed: {title: Certified mail returned unclaimed, court: true, needs_verification: true, dated: true}
  service_refused:    {title: Service returned refused, court: true, needs_verification: true, dated: true,
                       details: {method: {one_of: [certified_mail, ordinary_mail], required: true}}}
  service_failed:     {title: Service failed (bad address etc.), court: true, needs_verification: true, dated: true}
  answer_filed:       {title: Answer filed, court: true, needs_verification: true, dated: true,
                       details: {answer_type: {one_of: [denial, admits, cant_pay, counterclaim, other], required: true}}}
  counterclaim_filed: {title: Counterclaim filed, court: true, needs_verification: true, dated: true}
  payment_received:   {title: Payment received, needs_verification: true, dated: true,
                       details: {amount: {text: true, required: true}}}
  judgment_entered:   {title: Default judgment entered, court: true, needs_verification: true, dated: true,
                       details: {amount: {text: true, required: true}, interest_rate: {text: true},
                                 court_costs: {text: true}}}
  judgment_denied:    {title: Default judgment denied, court: true, needs_verification: true, dated: true}
  counterclaim_reply_filed: {title: Reply to the counterclaim filed, court: true, needs_verification: true, dated: true}

background:                               # new (c): clocks that run beside the main path
  counterclaim_reply:
    started_by: counterclaim_filed
    deadline_rule: litigation.reply_to_counterclaim
    closed_by: [counterclaim_reply_filed]
    on_elapsed: escalate                  # or hold:<type>

stages:
  - key: suit_readiness
    steps:
      - {id: readiness_check, kind: check, check: suit_readiness,          # every condition a rule
         outcomes: {ready: next, not_ready: escalate}}                     # names the failed ones
      - {id: attorney_suit_review, kind: approval, approval_rule: litigation.approval.suit_readiness,
         choices: suit_readiness,                                          # interest claimed? (P15)
         outcomes: {approved: stage:complaint, rejected: stage:closing_review, changes_requested: escalate}}

  - key: complaint
    steps:
      - {id: choose_complaint, kind: check, check: complaint_template,     # MID01 for Midland, else C01
         outcomes: {chosen: next}}
      - {id: generate_complaint, kind: document, templates: [C01, MID01],
         template_from: [choose_complaint], capabilities: [file_lawsuit], outcomes: {generated: next}}
      - {id: approve_complaint, kind: document_approval, document_step: generate_complaint,
         outcomes: {approved: next, not_required: next, changes_requested: escalate, rejected: escalate}}
      - {id: generate_service_instructions, kind: document, template: C02, outcomes: {generated: next}}
      - {id: approve_service_instructions, kind: document_approval, document_step: generate_service_instructions,
         outcomes: {approved: next, not_required: next, changes_requested: escalate, rejected: escalate}}
      - {id: file_complaint, kind: integration, provider: court_efile, operation: file_documents,
         capabilities: [file_lawsuit],
         params: {document_steps: [generate_complaint, generate_service_instructions]},   # one filing
         outcomes: {filed: next, rejected: escalate}}                      # creates the lawsuits row
      - {id: await_case_number, kind: await, deadline_rule: litigation.filing_confirmation,
         events: [complaint_filed], outcomes: {complaint_filed: stage:service, elapsed: escalate}}

  - key: service
    steps:
      - {id: await_service, kind: await, deadline_rule: litigation.service_deadline,   # from complaint_filed
         events: [service_perfected, certified_mail_unclaimed, service_refused, service_failed],
         outcomes: {service_perfected: stage:answer_period, certified_mail_unclaimed: next,
                    service_refused: step:generate_c03, service_failed: escalate, elapsed: escalate}}
      - {id: generate_reissue, kind: document, template: C02, outcomes: {generated: next}}   # ordinary mail
      - {id: approve_reissue, kind: document_approval, document_step: generate_reissue,
         outcomes: {approved: next, not_required: next, changes_requested: escalate, rejected: escalate}}
      - {id: file_reissue, kind: integration, provider: court_efile, operation: file_documents,
         params: {document_steps: [generate_reissue]}, outcomes: {filed: step:await_service, rejected: escalate}}
      - {id: generate_c03, kind: document, template: C03, outcomes: {generated: next}}
      - {id: approve_c03, kind: document_approval, document_step: generate_c03,
         outcomes: {approved: next, not_required: next, changes_requested: escalate, rejected: escalate}}
      - {id: file_c03, kind: integration, provider: court_efile, operation: file_documents,
         params: {document_steps: [generate_c03]}, outcomes: {filed: step:await_service, rejected: escalate}}

  - key: answer_period
    steps:
      - {id: await_answer, kind: await, deadline_rule: litigation.answer_period,       # from service_perfected
         events: [answer_filed, counterclaim_filed, payment_received],
         outcomes: {answer_filed: step:attorney_contested_review,
                    counterclaim_filed: step:attorney_contested_review,   # + background reply clock
                    payment_received: end:payment_review, elapsed: stage:default_judgment}}
      - {id: attorney_contested_review, kind: approval, approval_rule: litigation.approval.contested,
         choices: contested_case,      # judgment_on_pleadings | discovery | settle | dismiss | other
         outcomes: {approved: end:contested_case_review, rejected: escalate, changes_requested: escalate}}

  - key: default_judgment
    steps:
      - {id: default_scra_scrub, kind: integration, provider: dmdc, operation: scra_check,
         outcomes: {clear: next, active_duty: hold:active_duty then escalate}}
      - {id: default_scra_fresh, kind: check, check: scrub_freshness,
         params: {check_type: scrub.scra, max_age_rule: litigation.scra_freshness}, outcomes: {fresh: next, stale: step:default_scra_scrub, missing: step:default_scra_scrub}}
      - {id: scra_reviewed, kind: approval, approval_rule: litigation.approval.scra_review,  # D22: the
         outcomes: {approved: next, rejected: escalate, changes_requested: escalate}}       # named reviewer
      - {id: generate_c04, kind: document, template: C04, outcomes: {generated: next}}
      - {id: approve_c04, kind: document_approval, document_step: generate_c04, outcomes: {...}}
      - {id: generate_c05, kind: document, template: C05, outcomes: {generated: next}}
      - {id: approve_c05, kind: document_approval, document_step: generate_c05, outcomes: {...}}
      - {id: generate_c06, kind: document, template: C06, outcomes: {generated: next}}
      - {id: approve_c06, kind: document_approval, document_step: generate_c06, outcomes: {...}}
      - {id: amounts_match, kind: check, check: default_judgment_amounts,   # code: C04/C05/C06 agree
         params: {document_steps: [generate_c04, generate_c05, generate_c06]},
         outcomes: {match: next, mismatch: escalate}}
      - {id: file_default_motion, kind: integration, provider: court_efile, operation: file_documents,
         params: {document_steps: [generate_c04, generate_c05, generate_c06]},
         outcomes: {filed: next, rejected: escalate}}
      - {id: await_judgment, kind: await, deadline_rule: litigation.judgment_wait,
         events: [judgment_entered, judgment_denied],
         outcomes: {judgment_entered: next, judgment_denied: escalate, elapsed: escalate}}
      - {id: record_judgment, kind: action, action: record_judgment,   # judgments row from the event
         outcomes: {recorded: end:ready_for_post_judgment}}

endings:
  contested_case_review: {title: Answered - attorney decides the contested path, case_status: active}
  payment_review: {title: Payment received during the answer period, case_status: active}
  ready_for_post_judgment: {title: Judgment entered - ready for post-judgment, case_status: active}
```

Catalog: checks `suit_readiness` (ready / not_ready), `complaint_template` (chosen),
`default_judgment_amounts` (match / mismatch); integration `court_efile/file_documents` (filed /
rejected; the existing single-document `file_document` stub is replaced); action `record_judgment`
(recorded); choice specs `suit_readiness`, `contested_case`; events gain `court: true`; the
definition gains `background:` (c). Holds: `file_lawsuit` / `default_judgment` already restricted
by bankruptcy, dispute, active duty, media missing, etc. - a bankruptcy during the answer period
routes to closing review as today (the await is interrupted, its deadline cancelled).

## b) Every rule (best guesses, D52)

Built in step 0: 1-3; in step 2: the rest (all in `rules/baseline_rules.yaml`). All `needs_attorney_confirmation: true`
unless marked; "GK" = from my general knowledge, needs checking.

| # | rule | value | source | confidence | For Yale |
|---|---|---|---|---|---|
| 1 | `litigation.answer_period` (built) | 28 calendar days from `service_perfected`, first day excluded, roll to the next court day, no mail days | Ohio Civ.R. 12(A)(1); Civ.R. 6(A); R.C. 1.14 (GK) | medium-high | O32 |
| 2 | `litigation.reply_to_counterclaim` (built) | 28 days from `counterclaim_filed` + 3 when served by mail | Civ.R. 12(A)(2); Civ.R. 6 mail days (division GK) | medium | O32 |
| 3 | `calendar.oh_courts` (built) | R.C. 1.14 holidays 2026-2027 (incl. Juneteenth), Saturday -> Friday, Sunday -> Monday | R.C. 1.14 (GK; Juneteenth uncertain) | medium | O16, O32 |
| 4 | `litigation.readiness.notice` | an L01 was mailed, the pre-suit period has run (`lifecycle.suit.earliest_after_notice`), and no `mail_returned` since | C01 use_when (the old firm's practice) | medium (firm policy) | O33 |
| 5 | `intake.sol.OH` / `litigation.readiness.limitations` | 6 years from the later of the last payment and the charge-off; out-of-state accounts: borrowing statute | R.C. 2305.07 / 2305.06 as amended 2021 (6 years); R.C. 2305.03(B) borrowing (GK); `ohio.json` | medium (borrowing: low) | O21 |
| 6 | `litigation.scra_freshness` | the client's `scra_freshness_days` (default 14; Bank of America 7; Discover 5; Barclays **1 business day**) | C01 use_when (old firm / client practice); 50 U.S.C. 3931(b)(1) requires the affidavit, not a freshness period | medium | O23, O33 |
| 7 | `litigation.readiness.media` | an agreement or statements on file (account documents); debt buyers also a bill of sale | C01 use_when / variants; Civ.R. 10(D)(1) (copy of the account attached) | medium | O33 |
| 8 | `litigation.venue` | sue where the consumer resides (or signed the contract); the court directory maps the consumer's county to the court; municipal court limit $15,000 | 15 U.S.C. 1692i(a)(2); Civ.R. 3(C); R.C. 1901.02, 1901.17 (GK) | medium | O33 |
| 9 | `litigation.claim` (P15) | principal = current balance at filing; contract interest only if the attorney chooses it at suit review (default 0%) | firm policy - no source | low | O10, O33 |
| 10 | `litigation.service.method` (P14) | certified mail by the clerk first; ask for ordinary mail if unclaimed or refused (`ordinary_mail_waiver: true`) | Civ.R. 4.1(A)(1)(a); Civ.R. 4.6(C), (D) (GK) | medium | O33 |
| 11 | `litigation.service_deadline` | escalate if not served within 6 months of filing | Civ.R. 4(E) (GK); `ohio.json` service_deadline | medium | O33 |
| 12 | `litigation.default.notice_if_appeared` | if the defendant appeared but did not answer, 7 days' written notice before the default hearing (escalate for now) | Civ.R. 55(A) (GK) | medium | O33 |
| 13 | `litigation.judgment_interest` (P16) | print "the statutory rate under R.C. 1343.03(A)" (no number) | R.C. 1343.03(A); `ohio.json` | medium | O33 |
| 14 | `litigation.filing_confirmation` | escalate if the clerk's case number is not reported within 10 days of e-filing | firm policy - no source | low | O33 |
| 15 | `litigation.judgment_wait` | escalate if no judgment / denial within 60 days of the default motion | firm policy - no source | low | O33 |
| 16 | `courts.directory` | synthetic test courts only (name, county, division, address, venue counties, limit, filing fee) | `placeholder: true` (synthetic) | - | O16, O33 |
| 17 | `litigation.approval.suit_readiness`, `.contested`, `.scra_review` | approval rules: attorney; attorney; the reviewer or attorney who reviewed the DMDC report (D22) | not legal values (no flag) | - | - |
| 18 | `litigation.default.amounts` | C04, C05 and C06 must state the same principal, interest rate and interest start | C06 review text; a code check (not a legal value) | high | - |

## c) Background deadlines (the smallest design)

* **Declared** in the definition (`background:` above): what starts it (an event), its
  `deadline_rule`, what closes it (events), and `on_elapsed` (`escalate` or `hold:<type>`).
* **Opened** when the starting event is recorded (verified only - D40: an unverified report
  never starts or moves anything): a `case_deadlines` row as for an await (rule and calendar
  versions, explanation), tagged `background: <name>`.
* **Runs** as one workflow coroutine per open background deadline (deterministic Temporal timers,
  `workflow.sleep` until `due_at`), alongside the main path - approvals, awaits and waits carry on.
  A closing event cancels it (`deadline.cancelled`).
* **On elapse:** `deadline.elapsed` + a case event `<name>.elapsed`; then `on_elapsed`: open the
  hold (which may route the case, like any hold) or escalate (interrupts the current step like a
  routing hold; the person resumes). An await may also list `<name>.elapsed` among its events.
* **The main path sees:** holds and events only - never the timer itself. `make case-status`
  shows background deadlines with the others.
* **Survives continue-as-new / restarts:** the open background deadlines (ids) are carried and
  their timers re-armed from `due_at`; a deadline already past fires at once.
* **Limit:** one background deadline per name per case at a time.

## d) Field map: C01-C06, C18

| field | used by | source | status |
|---|---|---|---|
| `court.name`, `.county`, `.division`, `.address` | all | `courts.directory` entry for `lawsuits.court_identifier` (chosen by venue at suit review) | placeholder (synthetic courts) |
| `case.number` | all | `lawsuits.court_case_number` (from `complaint_filed`); '' in the complaint itself | built in step 2 |
| `case.judge` | all | `lawsuits.metadata.judge` (from `complaint_filed` details) or '' before it | built in step 2 |
| `case.filed_date` | C02-C04 | `lawsuits.filed_at` | built in step 2 |
| `case.service_date`, `.service_method` | C01, C04 | the `service_perfected` court activity; C01: rule 10's method | built in step 2 |
| `case.ordinary_mail_waiver` | C01, MID01 | rule 10 | rule |
| `case.defendant_contact` | C04 | any `defendant_contact` case event since filing (not reported today -> false) | gap: event not defined - Q9 |
| `plaintiff.name` | all | `accounts.creditor_name` (or client `plaintiff_caption_name`) | available |
| `plaintiff.address` | all | `clients.config.address` (G11) | gap - seed synthetic (Q6) |
| `defendants[]` | all | the consumer (one defendant; co-obligors O6); counsel from the represented hold (refused, O8) | available (one) |
| `attorney.name`, `.email` | all | the approving attorney (`users`) | available |
| `attorney.bar_no`, `.phone` | all | `config/firm.json` `attorneys[<email>]` (D13) | gap - add to firm.example.json (synthetic) |
| `party_represented` | all | "Plaintiff" | available |
| `claim.principal` | all | rule 9: `accounts.current_balance` at filing (frozen on `lawsuits.metadata.claim`) | rule |
| `claim.interest_rate`, `.interest_from` | C01, C04, C06 | the attorney's choice at suit review (rule 9), default 0% / '' | rule + choice |
| `claim.judgment_interest_rate` | MID01 | rule 13 | rule |
| `claim.charge_off_date` | C01 | `accounts.charge_off_date` | available |
| `claim.last_payment_date` | C01 | `accounts.extra_data.itemization` / last payment (G6) | gap - seed synthetic |
| `claim.venue_basis` | C01 | drafted: '' unless the attorney adds one at suit review | drafted |
| `claim.exhibits[]`, `.bill_of_sale_exhibit` | C01 | the case's account documents (D47) in order A, B, C...; the bill of sale's label | available once attached |
| `claim.chain_of_title[]`, `.seller`, `.purchase_date` | C01, C04 | `accounts.extra_data.chain_of_title` / `original_creditor` (G1) | gap for seed debt buyers - seed synthetic |
| `claim.statement_source`, `.post_statement_payments` | MID01 | Midland: attorney choice / payments after the statement date | choice / derived |
| `claim.post_filing_payments` | C06 | `payment_records` settled after `filed_at` ($0.00 when none recorded - Q10) | table exists, nothing writes it |
| `account.type`, `.last4`, `.ownership`, `.creditor_original` | C01, C04 | as L01 (client settings labels, D11) | available |
| `affiant.*` | C04, C05 | the client's records custodian, `clients.config.affiant` (G15) | gap - seed synthetic |
| `military.search_date`, `.status` | C05 | latest `scrub.scra` compliance check | available |
| `military.identifiers_used` | C05 | `compliance_checks.metadata.identifiers_used` written by the DMDC adapter (G14) | gap - the fake writes it |
| `scra_affiant.name`, `.title` | C05 | the person who approved `scra_reviewed` (D22): `users.display_name`; title from `firm.json` staff (G13) | built in step 2 |
| `service.*` | C02, C03 | the latest service court activity + the defendant's address; method from rule 10 | built in step 2 |
| `service_cert.date`, `.method` | C03, C04, C18 | the filing date; method from P18 (`litigation.certificate_of_service`, ordinary U.S. mail) | rule |
| `served_document` | C18 | the title of the document the certificate covers | built in step 2 (C18 not in this flow yet) |

Coverage after step 2 (run, `make case-data-coverage`): C01, MID01, C02, C03, C04, C05, C06 buildable from the builder's
side; C18 buildable but not used by these stages.

## e) The fake e-filing vendor

`court_efile` (fake, refused outside local/test like the others):

| operation | does | outcomes |
|---|---|---|
| `file_documents` | files one or more approved documents together (the release check runs on each); creates / updates the `lawsuits` row and a `court_activities` row per filing (`document_id`, `external_reference` = the fake envelope id) | `filed` (accepted for review), `rejected` (clerk rejected the envelope) |

The court's answer (case number, service results, answers, judgments) does **not** come from the
vendor call: it arrives as dated court events, reported by a person (verified) or later by a
docket feed (unverified - D40: may open a protective hold, never moves the case).

## f) Where each court fact lives (no new columns)

| fact | table . column |
|---|---|
| the suit | `lawsuits`: `court_name`, `court_identifier` (directory key), `jurisdiction` (OH), `court_case_number`, `filed_at`, `status` (preparing / filed / served / answered / default_requested / judgment / contested), `plaintiff_snapshot`, `defendant_snapshot`, `assigned_attorney_id`, `metadata` (`judge`, `claim` {principal, interest_rate, interest_from}, `service` {method, ordinary_mail_waiver}, `venue` {county, rule}) |
| every court event | `court_activities`: `lawsuit_id`, `activity_type` (the event key or `filing`), `event_at` (the real date), `document_id` (filings), `external_reference` (envelope / docket entry), `verification_status` (verified / unverified), `metadata` (the event's details), `actor_type` / `actor_id` |
| the judgment | `judgments`: `lawsuit_id`, `judgment_date`, `amount`, `interest_rate`, `remaining_balance`, `status` (active), `evidence_document_id` (the filed entry), `metadata` {court_costs, prejudgment_interest} |
| deadlines | `case_deadlines` (answer period, service, background reply) as today |
| history | `case_events` (every report, `deadline.*`, filings) as today |

Nothing needs a new column. (Court costs could later want a typed column; `metadata` is enough
now.)

## Questions

1. **Q1 Suit readiness conditions** 4-8 as rules, a failure escalating with the failed conditions
   named, then the attorney review - OK? Add a `mail_returned` event (no hold) for "not returned"?
2. **Q2 Payment received during the answer period:** end at `payment_review` for now (proposed),
   or keep waiting for the answer period?
3. **Q3 Background deadlines** as in c) - OK? For the counterclaim reply: `on_elapsed: escalate`?
4. **Q4 The named DMDC reviewer (D22):** a `scra_reviewed` approval step whose approver (reviewer
   or attorney) becomes C05's signer - OK?
5. **Q5 Courts:** a `courts.directory` rule marked placeholder with **fictional** synthetic courts
   (not real court names) - OK?
6. **Q6 Seed (synthetic):** client addresses, a client affiant, an attorney bar number / phone in
   `firm.example.json`, last payment dates, a chain of title for the Bluebird debt buyers - OK?
7. **Q7 Filings:** the complaint + C02 as one e-filing, and C04 + C05 + C06 as one (proposed), or
   one filing per document?
8. **Q8 Firm-policy timings** with no legal source (rules 14, 15: 10 days for the case number, 60
   days for the judgment) - OK as escalation timers?
9. **Q9 `case.defendant_contact`** (adds a certificate of service to C04): a `defendant_contact`
   event reported by staff - OK?
10. **Q10 `claim.post_filing_payments`** on C06 with no payments recorded: print $0.00 (proposed,
    since `payment_records` is the record), or refuse until a payment record says so?
