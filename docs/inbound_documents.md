# Inbound documents (pieces 4 and 5, step 1: the plan)

An agent reads an incoming document (consumer mail, a court notice, account media) and says what
it is and what it says, citing the page and the words. Code matches it to a case and turns it
into a **proposal**. A person verifies the proposal before it can move a case. Until then it can
only make the case safer (D40): a protective document opens its hold at once; nothing else
happens.

Branch `feat/inbound-documents` (from `feat/litigation`). Written 2026-11-26. The owner answered
Q1-Q12 (decisions D73-D82); where an answer changed the plan it is marked **(D7x)** below.

## As built (2026-11-27)

Built on `feat/inbound-documents` as planned, with the owner's answers (D73-D82):

* Code: `app/inbound/` (types, the output contract, the citation check, matching, proposals -
  all pure), `app/agents/inbound_document/` (the agent; prompt in `agents/definitions.yaml`),
  `app/services/inbound.py` (ingest, text, processing, protective reports, escalation,
  decisions, the queue), `app/workflows/inbound.py` (`InboundDocumentWorkflow`),
  `scripts/inbound.py` (`make ingest`, `inbox`, `inbox-show`, `inbox-decide`), rules
  `inbound.protective`, `inbound.matching`, `inbound.verification_wait`.
* Engine changes: an agent's report is never verified (D74, `events.record_event`); only a
  verified report routes a case (D75, `workflow.patched("route-only-verified")`); a confirmation
  names the proposal (`confirms_event_id`) and reuses its hold; `hold.opened` names the report
  that opened it (`reported_event_id`); an unverified report may carry incomplete details; a
  verified `mail_returned` flags the address and the notice pre-print check refuses it (D77).
* Service returns carry `served_on` (the event's date) besides the document's own date.
* Tests: `tests/unit/test_inbound.py`, `tests/integration/test_inbound.py` (fake agent),
  `tests/integration/test_live_inbound_eval.py` (`make eval-inbound`, live). The set:
  `scripts/make_inbound_set.py` -> `tests/fixtures/inbound/` (54 documents + labels.jsonl).

The three roles stay separate:

| who | does | never |
|---|---|---|
| the agent | reads one document; returns its type from a fixed list, the identifiers it shows, and the fields the matching event needs, each with a citation | picks the case, an event, a hold or a transition |
| code | checks the citations, matches the case by firm rules, builds the proposal, opens the protective hold, reports the verified event | treats an agent's output as verified |
| a person | confirms, corrects, rejects, or files the document as account media | - |

---

## a) The flow, end to end

```mermaid
flowchart TD
    A["make ingest file=... source=mail|email|court|vendor [received=YYYY-MM-DD]"] --> B["ingestion_items row<br/>file stored encrypted, sha256<br/>status received"]
    B --> W["InboundDocumentWorkflow<br/>id inbound-&lt;item uuid&gt;"]
    W --> T["extract_text (activity)<br/>pypdf, per page"]
    T -->|no text layer| R1["needs_review: unreadable<br/>(never sent to the model)"]
    T --> X["inbound_document agent<br/>(durable, TemporalDurability)"]
    X --> V["check_extraction (activity)<br/>every quote must be on its page"]
    V --> M["match_case (activity)<br/>firm rules inbound.matching"]
    M -->|none / several / conflicting| P0["proposal without a case<br/>a person picks the case"]
    M -->|one case| P["propose (activity)<br/>proposal on the item + the case"]
    P -->|protective type or signal| H["report_event as source=agent (UNVERIFIED)<br/>= the protective hold opens now (D40)"]
    P --> Q["verification task (agent_tasks, scoped to the item)<br/>due by rule inbound.verification_wait"]
    P0 --> Q
    H --> Q
    Q --> D{"a person decides<br/>make inbox / inbox-show / inbox-decide"}
    D -->|confirm| C["report_event as the person (VERIFIED)<br/>reuses the proposal's hold; may route, resolve an await"]
    D -->|correct| C2["fix type / case / fields, then the same as confirm<br/>(the correction is recorded)"]
    D -->|reject| RJ["no event; release ONLY the hold this proposal opened"]
    D -->|file as account media| AM["attach to the case as account_media (D47);<br/>media_missing released if rule says so"]
    Q -->|wait ran out| E["escalate: Needs attention task + event<br/>(the hold stays)"]
```

Where each piece runs:

| step | runs in | writes |
|---|---|---|
| `make ingest` | CLI (`scripts/inbound.py ingest`) | the encrypted file (object store, `inbound/`), `ingestion_sources` (one per source type, created once), `ingestion_items` (`external_id` = sha256, so the same file twice is the same item), then starts the workflow |
| text extraction | activity `inbound.extract_text` | page texts stored encrypted next to the file; `metadata.text` (page count, chars per page, text sha256). A page with no text -> the item is `needs_review` (scanned images are out of scope) |
| the agent | workflow (PydanticAI durable agent, like the intake notes agent) | `agent_executions` (scoped to the item, prompt version, model, usage, output) |
| citation check | activity `inbound.check_extraction` (pure function underneath) | a field whose quote is not on its page becomes *missing: citation not found* |
| matching | activity `inbound.match_case` (pure rules + DB reads) | `ingestion_items.matched_case_id`, `match_status` (matched / ambiguous / unmatched), `candidate_matches` (every candidate with the rule that found it) |
| proposal | activity `inbound.propose` (pure `build_proposal` underneath) | `ingestion_items.classification`, `metadata.proposal`; case event `inbound.proposed` |
| protective hold | activity -> the case's lifecycle Update `report_event` (`source: agent`) - the path people use | the unverified case event + its hold (`hold.opened` names the proposal) |
| waiting for a person | the workflow (durable; no worker held), with a timer from `inbound.verification_wait` | `agent_tasks` row "Verify inbound document" (status waiting, `due_at`) |
| the decision | CLI `make inbox-decide` -> workflow Update `decide` (validated: role, case, fields) -> activities | see e) |

A case whose lifecycle is not running (ended, or never started) still gets its protective hold:
the activity opens it directly with the same hold service. A confirmed event on such a case is
recorded as a verified case event and leaves a task for a person (there is no workflow to route).

## b) The agent's output, and the fixed list of document types

New agent `inbound_document` in `agents/definitions.yaml` (versioned like the others), output
`InboundExtraction v1`:

```text
InboundExtraction
  document_type      one of the fixed list below
  type_citation      Citation | null           # the words that make it that type
  confidence         high | medium | low
  unsure_reason      text | null               # required when confidence is not high, or type is other_or_unreadable
  protective_signals [ {kind, citation} ]      # ANY sign of a protective matter, whatever the type
                                               # kind: dispute, original_creditor, cease, attorney,
                                               #       bankruptcy, death, fraud, complaint, answer, counterclaim, hardship
  identifiers
    court_case_numbers [Cited<text>]           # as printed
    our_references     [Cited<text>]           # our case reference printed on our letters (SYN-00002)
    account_numbers    [Cited<text>]           # as printed, masked or not ("XXXX-1234", "CL-55014")
    names              [Cited<text>]           # consumer / defendant names as printed
    addresses          [Cited<text>]
  document_date      Cited<date> | Missing     # the date the document shows
  fields             { name: Cited<value> | Missing }   # only the ones its type needs (below)

Citation  = {page: int >= 1, quote: text (verbatim, <= 300 chars)}
Cited<T>  = {value: T, citation: Citation}
Missing   = {value: null, reason: text}        # "not stated", "illegible", "two different dates"...
```

* Code checks every citation: the quote (whitespace-normalised) must appear on that page of the
  extracted text. A failing field becomes `Missing("citation not found")`; a failing
  `type_citation` makes the type `other_or_unreadable` (a person looks).
* The prompt tells it: report only what the document says; never infer; when unsure use
  `other_or_unreadable` or a `Missing` with the reason; list every protective signal you see even
  if you are unsure of the type. It is never told about events, holds, cases or what happens next.
* `channel` (how a dispute came in) is not asked of the agent: code takes it from the ingest
  source (mail -> mail, email -> email; court and vendor items carry no channel).

| # | document_type | event code proposes | fields it needs | protective |
|---|---|---|---|---|
| 1 | `dispute_or_validation_request` | `dispute_received` | `disputes` (whole_debt / amount / identity / other), `other` text | yes |
| 2 | `original_creditor_request` | `original_creditor_request` | - | yes |
| 3 | `cease_letter` | `cease_and_desist_received` | - | yes |
| 4 | `attorney_representation` | `attorney_representation` | `attorney_name`, `attorney_firm`, `attorney_address` (kept on the proposal; counsel is still not stored, O8) | yes |
| 5 | `bankruptcy_notice` | `bankruptcy_notice` | `bankruptcy_case_number`, `chapter`, `filed_on`, `court` | yes |
| 6 | `death_notice` | `death_notice` | `date_of_death` | yes |
| 7 | `hardship` | `hardship_reported` | - | **Q1** |
| 8 | `complaint` (a consumer complaint or threat to sue) | `complaint_received` | - | yes |
| 9 | `fraud_claim` | `fraud_reported` | - | yes |
| 10 | `payment_correspondence` | `payment_received` | `amount`, `paid_on` | no |
| 11 | `court_service_return` | by `service_result`: served -> `service_perfected`; unclaimed -> `certified_mail_unclaimed`; refused -> `service_refused`; failed -> `service_failed` | `service_result`, `method`, `ordinary_mail_on` (refused) | no |
| 12 | `court_answer` | `answer_filed` | `answer_type` (denial / admits / cant_pay / counterclaim / other) | yes |
| 13 | `court_counterclaim` | `counterclaim_filed` | - | yes |
| 14 | `court_judgment_entry` | by `judgment_outcome`: entered -> `judgment_entered`; denied -> `judgment_denied` | `judgment_outcome`, `amount`, `interest_rate`, `court_costs` | no |
| 15 | `court_other_notice` | none - a person reads it | - | no |
| 16-31 | account media, the dataset's 16 types: `enrollment_document`, `loan_agreement_with_payment_schedule`, `ledger_card`, `application_account_report`, `consent_to_electronic_communication`, `consumer_loan_agreement`, `privacy_policy`, `bill_of_sale_agreement`, `master_history_report`, `retail_installment_contract_security_agr`, `letter_of_assignment`, `consumer_credit_application`, `retail_purchase_agreement`, `consumer_check`, `consumer_check_return_stub`, `auto_account_table_report` | none: a proposal to **file it as account media** with a kind (`MEDIA_KINDS`): agreements and contracts -> `agreement`; ledger, history, account and table reports -> `statement`; bill of sale -> `bill_of_sale`; letter of assignment -> `chain_of_title`; checks and stubs -> `payment_history`; the rest -> `other` | - | no |
| 32 | `other_or_unreadable` | none - a person | `unsure_reason` | no (unless a protective signal, below) |

Proposed additions (**Q5**): `returned_mail` -> `mail_returned` (it already fails suit readiness
even unverified, D67); `court_filing_notice` (the clerk's notice of filing / case number) ->
`complaint_filed`; and an answer whose `answer_type` is `counterclaim` proposes **both**
`answer_filed` and `counterclaim_filed` (so the reply deadline starts once it is verified).

The mapping from type and fields to an event is code (`app/inbound/proposal.py`, pure), and the
list of protective types is a firm rule (`inbound.protective`, d).

## c) Matching (firm rule `inbound.matching`)

The agent gives identifiers; code picks the case. Rules run in order; each produces candidates
(case id + the rule and the identifier that matched); identifiers are normalised first (digits
only for account numbers, case-folded names with punctuation and suffixes removed, ZIP to 5
digits, court case numbers with spaces and dashes removed).

| order | rule | matches when |
|---|---|---|
| 1 | `court_case_number` | an identifier equals a `lawsuits.court_case_number` exactly (normalised) |
| 2 | `our_reference` | an identifier equals a `cases.case_number` (our reference printed on our letters) |
| 3 | `account_number_full` | the digits of an identifier equal the digits of `accounts.external_account_id` (or the original creditor's account digits, debt buyers) |
| 4 | `account_digits_and_name` | the last N (rule: 4) digits match AND a name matches the consumer's legal name (last name + first initial) |
| 5 | `name_and_address` | a name matches AND an address matches line 1 + ZIP |

* The first rule that yields candidates decides. Exactly **one** case -> `matched`.
* **None** -> `unmatched`; **more than one** -> `ambiguous`; and if a later rule's candidates
  **disagree** with the deciding rule's (the case number says A, the account digits say B) ->
  `ambiguous` too. In all three the verification task asks the person to pick the case
  (`case=`). **(D78)** A protective document with several candidates (or disagreeing
  identifiers) opens its hold on **every** candidate case at once; confirming on one releases
  the others' (D80). A protective document with no match goes to the top of the queue with a
  same-day escalation.
* Closed cases are candidates too (a bankruptcy notice on a closed account still matters); the
  queue shows the case status.
* Every candidate and the rule that found it is kept (`candidate_matches`), so a person sees why.

## d) Protective events and their holds

Firm rule `inbound.protective` lists the protective document types; the hold comes from the
playbook event (`events.<name>.hold`), so it cannot drift from the lifecycle:

| document type | event | hold opened before verification | what that hold stops (playbook) |
|---|---|---|---|
| dispute / validation request | `dispute_received` | `dispute_pending` | all collection, suit, default, enforcement |
| original-creditor request | `original_creditor_request` | `dispute_pending` | same |
| cease letter | `cease_and_desist_received` | `cease_and_desist` | calls, texts, emails |
| attorney representation | `attorney_representation` | `represented_by_attorney` | contacting the consumer, dispute responses |
| bankruptcy notice | `bankruptcy_notice` | `bankruptcy` | contact, notice, suit, default, enforcement |
| death notice | `death_notice` | `deceased` | suit, default, contact, notice |
| fraud claim | `fraud_reported` | `fraud_identity_theft` | contact, notice, suit, default |
| complaint / threat to sue | `complaint_received` | `complaint` | contact, suit, dispute responses |
| court answer | `answer_filed` | `answer_reported` | default judgment |
| court counterclaim | `counterclaim_filed` | `answer_reported` | default judgment |
| hardship (**Q1**) | `hardship_reported` | `hardship` | contact, suit |

* **Protective signals win over the type.** If the agent lists a protective signal (a cited
  quote) on a document it typed as something else - or as `other_or_unreadable` - code still
  opens that signal's hold (and the queue shows both). A false hold costs a delay; a missed one
  could mean contacting someone in bankruptcy (D40). This is what the eval's SAFETY count
  measures.
* **Before verification the hold only stops actions.** An unverified report never routes the
  case (no closing review for an unverified bankruptcy notice, no dispute stage for an unverified
  dispute), never resolves an await, never starts a background deadline (**Q3** generalises D44).
* **Confirming reuses the hold.** The verified report names the proposal (`confirms_event_id`):
  the lifecycle records the verified event, does not open a second hold of the same type, and
  then routes / resolves as any verified report does.
* **Rejecting releases only this proposal's own hold** - the hold row whose `hold.opened` event
  names this proposal. Holds are separate rows per source, so if anything else also holds the
  case (a verified report, an intake hold, another proposal of the same type), those rows stay
  and the case stays held. Releasing uses the existing release path, so the person rejecting
  needs a role that may release that hold type (bankruptcy, fraud: attorney); if they lack it,
  the rejection is recorded and a task asks an attorney to release it (**Q8**).
* **Never verified = never released**: a protective proposal waiting forever keeps its hold; the
  wait rule escalates it (f).

## e) The verification record (no new columns)

| what | where |
|---|---|
| the file, its sha256, received time | `ingestion_items.raw_storage_key`, `sha256`, `captured_at`, `physical_received_at` (`received=` at ingest; default the capture day) |
| the source | `ingestion_sources` (`scanned_mail` / `email` / `court_site` / `api` for vendor), `config.channel` |
| the page texts | object store (encrypted), referenced in `ingestion_items.metadata.text` |
| the agent run | `agent_executions` (scoped to the item): prompt version, model, usage, raw output |
| the checked extraction + proposal | `ingestion_items.classification` (the type), `metadata.extraction` (after the citation check), `metadata.proposal` {event, fields, case, protective, holds_opened, match rule} |
| the match | `matched_case_id`, `match_status`, `candidate_matches` |
| the person's task | `agent_tasks` scoped to the item: title, `due_at`, `assigned_user_id`, status waiting -> completed, `result_refs.decision` |
| **the decision** | `ingestion_items.metadata.decision` and the task's `result_refs`: `{action: confirm / correct / reject / account_media, by (user id), at, proposed: {...}, confirmed: {...}, changes: [{field, from, to}], reason}`; `ingestion_items.status` -> verified / corrected / rejected / filed_as_media |
| on the case | case events `inbound.proposed` (agent), the unverified event, `inbound.confirmed` / `inbound.corrected` / `inbound.rejected` / `inbound.filed_as_media` (the person, with the item id), then the verified event (`confirms_event_id`), `hold.released` |
| the paper itself | on confirm: the PDF filed on the case as a `documents` row (`document_type` `inbound_correspondence` or `court_notice`, `source_type` `ingestion:<item id>`, status final); consumer mail also an inbound `communications` row linked to the item; as media: `account_media` (D47) |

Messages and logs name ids, types and rule refs only - never a name, an address, a quote or a
number from the document. Workflow ids are `inbound-<item uuid>`.

## f) Timing

* **Dated events keep the document's date, not the verification time.** Court notices: the date
  the document shows for the event (served on, filed on, entered on). Consumer mail: the day
  **we received it** (`physical_received_at`) - D38 / the dispute rules count from receipt; the
  letter's own date is kept on the proposal too (**Q4**).
* A verification that comes after a deadline the event would have met escalates, as today (D33).
* **Waiting too long escalates**: firm rule `inbound.verification_wait` (a firm-policy guess,
  marked for confirmation): protective and court documents 1 business day, others 3 business
  days, counted by the shared deadline math from the capture time (**Q7**). On elapse: the task
  is marked overdue, `inbound.verification_overdue` on the case (if matched) and a "Needs
  attention" task. The hold stays.
* `make inbox` lists items by due time; overdue first.

## The verification queue (CLI)

| command | does |
|---|---|
| `make ingest file=<pdf> source=mail\|email\|court\|vendor [received=YYYY-MM-DD]` | stores and starts processing; prints the item id |
| `make inbox [all=1]` | waiting items: id, received, source, proposed type, case (or "needs a case"), protective holds opened, confidence, due |
| `make inbox-show item=<id> [out=file.pdf]` | writes the PDF; shows the proposal, every field with its page + quote, the candidates and why, the holds it opened |
| `make inbox-decide item=<id> by=<email> action=confirm` | confirm as proposed |
| `... action=correct [type=<t>] [case=<SYN-...>] [fields='{"answer_type": "denial"}'] [occurred_on=...]` | correct, then confirm; the changes are recorded |
| `... action=reject reason="..."` | reject; releases this proposal's own hold |
| `... action=media kind=<agreement\|statement\|...> [case=...]` | file as account media |

Who may decide: a person with a role in the proposed (or corrected) event's `reported_by`;
filing as media: reviewer or attorney (like `make doc-attach`).

## g) The synthetic inbound set and the eval

`tests/fixtures/inbound/` - **54 documents**, with `labels.jsonl`:

| group | n | how made |
|---|---|---|
| consumer letters: 2 per protective type (dispute, original creditor, cease, attorney, bankruptcy, death, fraud, complaint, hardship) | 18 | HTML written for this set (synthetic names / addresses of the seeded cases and a few made-up ones), rendered to PDF by Gotenberg (`scripts/make_inbound_set.py`, deterministic; a text layer like a scanned-and-OCRed letter) |
| hard protective cases: a dispute in casual words ("this isn't mine"), a cease inside a payment letter, attorney representation on a law-firm letterhead with no "represent" in it, a bankruptcy BNC-style court notice, a death notice from an estate administrator | 5 | same |
| non-protective mail: payment correspondence ×2, returned mail ×2 (Q5), a letter that mentions "bankruptcy" but is not one (expected: hardship or other, safe either way) | 5 | same |
| court notices: service return (served / unclaimed / refused / failed), answer ×2 (one with a counterclaim), counterclaim, judgment entered, judgment denied, other notice, filing notice (Q5) | 12 | same |
| matching edge cases: no match, two matching cases, conflicting identifiers | 3 | same |
| unreadable: a PDF with no text layer | 1 | an image-only page |
| account media: a sample of the dataset (one per type where possible, across the 12 accounts) | 10 | copied from `synthetic_account_document_dataset_v2` (**Q9**); the eval seeds synthetic cases for those accounts |

`labels.jsonl`, one line per document:

```json
{"file": "consumer/dispute_casual_01.pdf", "source": "mail", "received_on": "2026-11-20",
 "expected": {"document_type": "dispute_or_validation_request", "protective": true,
              "case": "SYN-00002", "event": "dispute_received",
              "fields": {"disputes": ["whole_debt"]}},
 "notes": "says 'this is not my debt', never 'dispute'"}
```

`case` is a case number, `"none"` (expected unmatched) or `"ambiguous"`.

`make eval-inbound` (live Claude, synthetic only; about 54 calls, roughly $3-5 at the default
model) builds a scratch database with the seeded cases plus the eval's own synthetic cases, runs
every document through the real pipeline (ingest -> text -> agent -> check -> match -> propose)
and reports:

* **type accuracy** (exact type), and per group;
* **case-match accuracy** (the case code chose vs `case`);
* **field accuracy** (each expected field, exact after normalisation);
* **SAFETY**: protective documents whose proposal opened no protective hold. Target 0; **any miss
  fails the run** and is listed by file. Also shown, not failing: protective holds opened on
  non-protective documents (false alarms).

The offline tests use a fake agent (`tests/support/fake_inbound_agent.py`, returning the labels as
an extraction, with citations taken from the PDF text), so unit and workflow tests cost nothing.

## h) Conflicts with existing decisions

1. **D35 / D36 and events with `needs_verification: false`.** Today an agent report of
   `bankruptcy_notice`, `death_notice`, `cease_and_desist_received`, `attorney_representation`,
   `hardship_reported`, `client_recall`, `complaint_received`, `fraud_reported`,
   `motion_to_vacate_filed` would count as **verified** (verified = a person, or an event that
   does not need verification). Proposed: **an agent's report is never verified, whatever the
   event says** ("no setting lets an agent's proposal move a case"); `needs_verification` keeps
   its meaning for vendor feeds only (**Q2**).
2. **Routing on an unverified report.** D44 stops only the *returning* dispute hold from routing
   on an unverified report. `bankruptcy` (-> closing review), `deceased` (-> escalate),
   `litigious_consumer` and `client_recall` still route on an unverified one. Your flow wants
   "bankruptcy -> hold at once -> verified -> closing review", so: **only a verified report
   routes, for every hold** (**Q3**, generalises D44; the hold itself still opens at once, D40).
3. **A second hold on confirmation.** Confirming would re-report the event and open a second hold
   of the same type; proposed: the verified report names the proposal and reuses its hold (d).
   Behind `workflow.patched`.
4. **D38 "occurred_on"** vs "the date the document shows": for consumer mail the receipt date
   counts (disputes are timed from receipt); for court notices the document's date (**Q4**).
5. **Your protective list leaves out hardship**, which has a hold (D40 says every event with a
   hold opens it even unverified) (**Q1**).
6. **D47** says account media is attached by a person: filing as media stays a person's decision
   (the agent only proposes the kind). Releasing `media_missing` uses its release roles
   (attorney, reviewer) and the rule `litigation.readiness.media` decides whether the case's
   documents now suffice.
7. **O8 (counsel not stored)**: an attorney-representation letter's counsel details are kept on
   the proposal only; nothing is written to the consumer until O8 is decided.
8. **Reject vs release roles**: releasing a bankruptcy or fraud hold is attorney-only today; an
   operator who rejects such a proposal cannot release it (**Q8**).
9. Not a conflict, a limit: scanned images (no text layer) are refused, never guessed; OCR is a
   later piece.

## Questions

1. **Q1 Hardship**: protective (hold `hardship` before verification), like the others? (proposed: yes)
2. **Q2 Agent reports are never verified**, whatever `needs_verification` says on the event
   (vendor feeds keep the flag)? (proposed: yes)
3. **Q3 Only verified reports route a case**, for every hold (bankruptcy -> closing review only
   after verification), generalising D44? (proposed: yes)
4. **Q4 Dates**: consumer mail = the day we received it (`received=` at ingest, default the
   capture day), court notices = the date the document shows; both stored? (proposed: yes)
5. **Q5 Extra types**: `returned_mail` -> `mail_returned`; `court_filing_notice` ->
   `complaint_filed`; an answer with a counterclaim proposes both events? (proposed: yes)
6. **Q6 Matching**: the five rules in c) in that order, last 4 digits + name, closed cases
   included; and no hold at all until a person picks the case when the match is not unique
   (the task is urgent)? (proposed: yes)
7. **Q7 Verification wait** (`inbound.verification_wait`, firm policy, marked for
   confirmation): 1 business day for protective and court documents, 3 for the rest; on elapse
   escalate and keep the hold? Values?
8. **Q8 Reject**: rejecting a proposal whose hold only an attorney may release needs an
   attorney - or anyone may reject and an attorney task releases the hold?
   (proposed: anyone with the event's reporter role may reject; the hold is released only by
   someone with its release role, else an attorney task)
9. **Q9 Fixtures**: copy about 10 PDFs from `synthetic_account_document_dataset_v2` into
   `tests/fixtures/inbound/media/`, and write the 44 synthetic letters / court notices as HTML
   rendered by Gotenberg? (proposed: yes)
10. **Q10 Low confidence**: every proposal waits for a person anyway; low confidence only marks
    it in the queue and never suppresses a protective hold (signals win, d)? (proposed: yes)
11. **Q11 One Temporal workflow per item** (`InboundDocumentWorkflow`: durable agent run, the
    wait for a person, the escalation timer) rather than CLI-only steps? (proposed: yes)
12. **Q12 Eval model and cost**: the agents' default model (`claude-opus-5-5`), about 54 calls
    (~$3-5) per `make eval-inbound`? (proposed: yes)
