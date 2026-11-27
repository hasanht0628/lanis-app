# How a placement file becomes cases, and how a case runs through the collections lifecycle

This guide follows one YGC placement file from the moment it arrives, through intake, into each
case's lifecycle (stages 01-05 of the firm's collections map), to where a case stops today. Every
step says **what happens**, **where it is defined** (data you edit) and **where it is coded**.

> Built today: intake + lifecycle stages 01-04, the pre-suit wait (05), litigious review, SCRA
> refresh, disputes, the attorney closing review and **litigation part 1** (06 suit readiness ->
> 07 complaint and filing -> 08 service -> 09 answer period -> 10 default judgment, section 3.4,
> docs/litigation.md). Vendors are **fakes** (including e-filing); documents are the firm's
> templates filled from the case data. Every litigation legal value is a best guess refused
> outside local/test until an attorney confirms it (D52, `make rules-status`). Collection
> activity, the contested path and post-judgment are not built yet.

---

## 1. The big picture

```mermaid
flowchart LR
    F[/"YGC placement file<br/>(client: NPF)"/] --> I["Intake<br/>PlacementIntakeWorkflow"]
    I -->|per placement| P["PlacementWorkflow<br/>notes agent + firm rules"]
    P -->|REJECT| R[("No case<br/>reasons on intake_records")]
    P -->|ACCEPT / FLAG / HOLD / ROUTE| C[("Case + consumer + account<br/>(+ holds)")]
    C -->|lifecycle=true| L["CaseLifecycleWorkflow<br/>lifecycle-&lt;case id&gt;"]
    L --> S1["01 Intake result"] --> S2["02 Scrubs"] --> S3["03 Attorney pre-demand"] --> S4["04 Validation notice"] --> S5["05 Pre-suit wait"]
    S5 --> E1(["Ready for suit review"])
    S2 & S3 -.->|bankruptcy, rejection...| CR["Closing review (attorney)"] --> E2(["Closed, returned to client"])
```

Two kinds of durable workflows run on Temporal: **intake** (one per file, short-lived) and the
**case lifecycle** (one per case, lives for weeks or months). PostgreSQL is the system of record;
Temporal holds the execution state (where each workflow is, what it waits for).

| Concept | Defined in (edit this) | Loaded with | Coded in |
|---|---|---|---|
| Client file layout | `clients.intake_config` (seed: [scripts/seed.py](../scripts/seed.py)) | `make seed` | [app/intake/ygc.py](../app/intake/ygc.py) |
| Firm rules (intake + lifecycle) | [rules/baseline_rules.yaml](../rules/baseline_rules.yaml) | `make load-rules` | [app/rules/repository.py](../app/rules/repository.py) |
| Agent prompts | [agents/definitions.yaml](../agents/definitions.yaml) | `make load-agents` | [app/agents/](../app/agents/) |
| The lifecycle (stages, steps, holds, events) | [workflow_definitions/collections_lifecycle.yaml](../workflow_definitions/collections_lifecycle.yaml) | `make load-workflows` | [app/workflows/case_lifecycle.py](../app/workflows/case_lifecycle.py) |
| Letter / court templates | [document_templates/](../document_templates/) | `make load-templates by=<attorney>` | [app/documents/](../app/documents/), [app/services/documents.py](../app/services/documents.py) |
| Case data for a template (what each field is built from) | [docs/case_data_field_map.md](case_data_field_map.md), firm rules `documents.*` / `lifecycle.validation.*` | `make load-rules` | [app/documents/case_data.py](../app/documents/case_data.py) |

Every YAML change becomes a **new version** in the database; the previous version is retired,
never overwritten. A running case keeps the workflow definition version it started on.

---

## 2. What happens to the file (intake)

Start it with:

```bash
make worker                                                   # terminal 1
make intake client=NPF file="docs/case file/NPF_PLACEMENT_20261102.ygc" lifecycle=true
```

`lifecycle=true` starts a lifecycle for every case created; without it intake stops at "case
created".

```mermaid
sequenceDiagram
    autonumber
    participant CLI as make intake
    participant IW as PlacementIntakeWorkflow<br/>(intake-NPF-&lt;sha16&gt;)
    participant PW as PlacementWorkflow<br/>(one per placement, 8 in parallel)
    participant AG as Notes Extraction Agent<br/>(Claude)
    participant DB as PostgreSQL
    participant LW as CaseLifecycleWorkflow

    CLI->>IW: start (same file twice = refused)
    IW->>DB: register_batch: parse with client layout,<br/>intake_records per line, SSN encrypted
    loop pages of 100 placements (continue-as-new per page)
        IW->>PW: child workflow per placement
        PW->>DB: load_notes (09 records)
        PW->>AG: notes -> cited facts (bankruptcy, dispute, SOL dates...)
        AG-->>PW: facts (or failure -> FLAG extraction_failed)
        PW->>DB: decide_placement: data checks + firm rules<br/>-> outcome, case + holds + intake.decision event
        PW-)LW: lifecycle=true and case created:<br/>start detached child
    end
    IW->>DB: complete_batch (totals)
```

### 2.1 Register the batch: no AI
* The file is read with the **client's fixed-width layout** (`clients.intake_config`): record
  `01` = account, `02` = consumer, `09` = notes. Lines group into placements by case id.
* Each line becomes an `intake_records` row. The SSN is stored **only as ciphertext**
  (AES-256-GCM, `PII_ENCRYPTION_KEY`).
* Workflow id `intake-<client>-<sha256[:16]>` = business key: the same file cannot be ingested twice.
* Coded: `register_batch` in [app/services/intake.py](../app/services/intake.py).

### 2.2 Per placement: extract → check → decide
1. **Notes Extraction Agent** ([app/agents/notes_extraction/](../app/agents/notes_extraction/))
   reads only that placement's notes and returns facts, each citing the note line it came from.
   It decides nothing. If it fails after Temporal's retries, the placement is **FLAGged**
   (`extraction_failed`), never accepted.
2. **Data checks** ([app/intake/checks.py](../app/intake/checks.py)): missing records, identity data,
   amounts, dates, PO box, ZIP vs state, product code, duplicates...
3. **Firm rules decide** ([app/intake/decision.py](../app/intake/decision.py)), precedence
   **REJECT > ROUTE > HOLD > FLAG > ACCEPT**:

```mermaid
flowchart TD
    A["Facts + data checks + firm rules"] --> Q{Worst finding}
    Q -->|REJECT<br/>time-barred, bankruptcy,<br/>below minimum, outside footprint| R["No case<br/>intake_records.status = rejected"]
    Q -->|ROUTE<br/>deceased| RT["Case status: paused<br/>+ hold: deceased"]
    Q -->|HOLD<br/>SCRA, open dispute, no media| H["Case status: paused<br/>+ hold: active_duty / dispute / media_missing"]
    Q -->|FLAG<br/>data issues, cease-communication, counsel| FL["Case status: intake_review<br/>(+ hold: cease_and_desist / represented_by_attorney)"]
    Q -->|ACCEPT| AC["Case status: active"]
```

4. **Persist** (one transaction): consumer + account + case, the holds the rules name, and an
   `intake.decision` case event with every finding, the rule versions used and the extracted facts.
   * An intake rule names a **hold type** (`hold: deceased`); what that hold blocks comes from the
     workflow definition (one set of hold types for intake and lifecycle).

The client's 22 test cases ([docs/case file/NPF_test_cases (1).csv](case%20file/)) define the
expected outcome per scenario; they are checked by tests (offline and with real Claude).

---

## 3. How a case runs through the lifecycle

### 3.1 The engine in one picture

`CaseLifecycleWorkflow` is a **generic interpreter**: it knows step *kinds*, not stages. The
stages live in the YAML. For every step it does the same thing:

```mermaid
flowchart TD
    B["begin_step<br/>agent_tasks row, cases.lifecycle_stage"] --> G{"Gate: can_act<br/>(only if the step lists capabilities)"}
    G -->|"active hold blocks a capability"| W["WAIT (blocked)<br/>until a hold is released"] --> G
    G -->|"required sign-off missing"| ESC["ESCALATE<br/>a person decides where to go"]
    G -->|allowed| RUN["Run the step<br/>check / integration / agent / approval /<br/>document / action / wait"]
    RUN --> O["Outcome"]
    O --> T{"Definition: outcome -> transition"}
    T -->|"next / step:x / stage:y"| N["Next step"]
    T -->|"hold:type"| HO["Open hold, then follow its on_open<br/>(or continue)"]
    T -->|"end:name"| FIN["Finish: update case status, plan completed"]
    T -->|"escalate / unmapped / failed"| ESC
    N & HO --> F["finish_step<br/>outcome on the task + lifecycle.step_completed event"]
```

* **Gate** (`can_act`, [app/services/lifecycle.py](../app/services/lifecycle.py)): (1) any active
  hold whose `restricted_capabilities` overlap the step's capabilities → the step waits; (2) every
  `lifecycle.signoff.*` firm rule for those capabilities must be satisfied (e.g. no notice without
  an approved attorney pre-demand review **in this plan**) → otherwise escalate. The sign-off check
  is in code and rules, so an edited YAML cannot skip the attorney.
* **Loop guard**: each step has `max_visits` (default 3); one more visit escalates.
* **Durable waits**: approvals, timers and blocked steps hold no worker and survive restarts.

### 3.2 The stages

```mermaid
stateDiagram-v2
    direction TB
    [*] --> placement_intake: start (or a routing intake hold first)

    state "01 Placement intake" as placement_intake {
        intake_outcome --> intake_review: needs_review (FLAG)
    }
    placement_intake --> scrubs: accepted / on_hold / approved
    placement_intake --> closing_review: review rejected

    state "02 Scrubs" as scrubs {
        scra_scrub --> lexisnexis_scrub: clear / active_duty (hold, continue)
    }
    scrubs --> pre_demand_review: clear
    scrubs --> litigious_review: litigious
    scrubs --> closing_review: bankruptcy
    scrubs --> Escalated: deceased

    state "Litigious review (attorney)" as litigious_review {
        attorney_litigious_review --> release_litigious_hold: approved (different person)
    }
    litigious_review --> pre_demand_review: released
    litigious_review --> closing_review: rejected

    state "03 Attorney pre-demand review" as pre_demand_review {
        scra_freshness --> pre_demand_checklist: fresh
        pre_demand_checklist --> attorney_pre_demand_review: any outcome
        attorney_pre_demand_review --> pre_demand_checklist: changes requested
    }
    pre_demand_review --> scra_refresh: SCRA stale / missing
    scra_refresh --> pre_demand_review: re-scrubbed
    pre_demand_review --> validation_notice: approved
    pre_demand_review --> closing_review: rejected

    state "04 Validation notice" as validation_notice {
        pre_print --> generate_notice: pass
        generate_notice --> approve_notice: generated
        approve_notice --> mail_notice: approved / not_required
    }
    validation_notice --> Escalated: pre-print fail, notice rejected or changes requested
    validation_notice --> pre_suit_collection: mailed

    state "05 Pre-suit (wait only)" as pre_suit_collection {
        wait_suit_eligibility
    }
    pre_suit_collection --> suit_readiness: 45 days elapsed (section 3.4)

    state "Closing review (attorney)" as closing_review {
        attorney_closing_review
    }
    closing_review --> ClosedReturnedToClient: approved
    closing_review --> Escalated: rejected

    Escalated --> [*]: a person resumes it somewhere
    ClosedReturnedToClient --> [*]
```

### 3.3 Every step, in order

Definition: [workflow_definitions/collections_lifecycle.yaml](../workflow_definitions/collections_lifecycle.yaml).
Step code: checks / integrations / documents / actions / deadlines in
[app/services/lifecycle_steps.py](../app/services/lifecycle_steps.py); approvals, holds,
escalation in [app/services/lifecycle.py](../app/services/lifecycle.py); agent and timer handling
in the workflow itself.

**Start.** `start_plan` picks the client's workflow (`clients.config.lifecycle_workflow`, default
`collections_lifecycle`), creates an `agent_plans` row that **pins the definition version**, and
writes `lifecycle.started`. If intake already opened a hold whose type routes the case (today:
`deceased`), the case is routed before any step runs.

#### 01 Placement intake
| Step | Kind | What happens | Outcomes → where |
|---|---|---|---|
| `intake_outcome` | check | Reads how intake left the case (`cases.status`) | accepted → 02 · on_hold → 02 (intake holds keep blocking) · needs_review → next · closed → end |
| `intake_review` | approval | A reviewer or attorney looks at a FLAGged placement (rule `lifecycle.approval.intake_review`) | approved → 02 · rejected → closing review · changes requested → escalate |

#### 02 Scrubs and monitoring
| Step | Kind | What happens | Outcomes → where |
|---|---|---|---|
| `scra_scrub` | integration (DMDC, **fake**) | SCRA active-duty check → `compliance_checks` `scrub.scra` | clear → next · active_duty → hold `active_duty` (blocks default judgment only), continue |
| `lexisnexis_scrub` | integration (LexisNexis, **fake**) | Bankruptcy / deceased / litigious → `compliance_checks` `scrub.lexisnexis` | clear → 03 · bankruptcy → hold → closing review · deceased → hold → escalate · litigious → hold → litigious review |

**Litigious review** (only after a litigious match): `attorney_litigious_review` (approval,
attorney: approve = "a different person") → `release_litigious_hold` (action: resolves the hold,
recording the approving attorney) → 03. Rejected → closing review.

#### 03 Attorney pre-demand review
| Step | Kind | What happens | Outcomes → where |
|---|---|---|---|
| `scra_freshness` | check | Latest SCRA result younger than rule `lifecycle.scrub.scra_max_age_pre_demand` (30 days) | fresh → next · stale / missing → SCRA refresh stage, then back |
| `pre_demand_checklist` | agent (Claude) | Pre-Demand Checklist Agent reads the case with read-only tools and answers the 6 checklist items from the YAML: supported / contradicted / unknown, each cited → `checklist.prefilled` event + summary on the task | all_supported / issues_found / failed → next (the attorney always reviews) |
| `attorney_pre_demand_review` | approval | Attorney sign-off (rule `lifecycle.approval.pre_demand`, attorney only; the DB trigger also demands the attorney role). The approval summary shows the checklist result | approved → 04 · rejected → closing review · changes requested → checklist re-runs with the attorney's notes |

#### 04 Validation notice
| Step | Kind | What happens | Outcomes → where |
|---|---|---|---|
| `pre_print` | check | Full mailing address, balance > 0, creditor, both scrubs clear | pass → next · fail → escalate |
| `generate_notice` | document | **Gate:** sign-off present + no hold blocking `send_validation_notice`. Case data built from the database as of the moment the gate let the step run (a hold that blocked it does not age the letter date) (`build_case_data`, no AI; rules `documents.jurisdiction_timezone`, `lifecycle.validation.itemization`, `lifecycle.validation.period_end`) → newest approved L01 → PDF (Gotenberg) → stored encrypted → `documents` row (`source_type template:L01@v<n>`, status `approved`, linked to the pre-demand approval in the `document.generated` event with the letter date and rules used) + `document_template_uses`. Missing data fails naming every field (no values) → escalated | generated → next; failed → escalate |
| `approve_notice` | document_approval | The template's approval class (rules `documents.approval.*`) decides: L01 is `approved_once` → **not_required** (covered by the pre-demand sign-off). Any other class → the document goes `draft` → `review`, an `approvals` row pinned to its PDF sha256 (`target_type document`), durable wait for `make decide`; approved → document `approved`. See [document_approvals.md](document_approvals.md) | approved / not_required → next; changes_requested → escalate (fix the data, `resume` at `step:generate_notice`: rebuilt as version 2, v1 archived); rejected → escalate |
| `mail_notice` | integration (print vendor, **fake**) | **Guard in code** (whatever the playbook says): only the latest version, status approved, stored file hashing to its sha256, approval pinned to that sha256 (or, approved_once, its covering approval) - else refused, nothing mailed. **Gate:** also `contact_consumer`. Mailed only on the letter date (case time zone); later → nothing mailed. Mail only, never electronic → `integration_operations`, `communications`, `communication_deliveries`, document → final, `validation_notice.mailed` event | mailed → 05; letter_date_passed → `generate_notice` (new date). Plans pinned to definition versions from before 2026-11-25 have no `letter_date_passed` mapping: they escalate instead |

#### 05 Pre-suit collection (wait only)
| Step | Kind | What happens | Outcomes → where |
|---|---|---|---|
| `wait_suit_eligibility` | wait | `case_deadlines` row: rule `lifecycle.suit.earliest_after_notice` = 45 calendar days after `validation_notice.mailed` (mailing day excluded, no roll-forward), counted by the shared deadline math in the case's time zone; takes effect at the start of day 45 (D31). The row records rule + calendar versions and the explanation (`make case-status`). Durable timer; cancelled if a hold interrupts it | elapsed → **06 suit readiness** (section 3.4) |

#### Closing review
| Step | Kind | What happens | Outcomes → where |
|---|---|---|---|
| `attorney_closing_review` | approval | Attorney approves closing and returning the account (rule `lifecycle.approval.closing_review`) | approved → **end: closed_returned_to_client** (case closed) · otherwise escalate |

### 3.4 Litigation, part 1 (06-10)

Plan and field map: [docs/litigation.md](litigation.md). Code:
[app/services/litigation.py](../app/services/litigation.py) (readiness, the lawsuit, court
events, the amount check, the judgment), the court sections of
[app/documents/case_data.py](../app/documents/case_data.py), the background deadlines in the
workflow. Every rule named here is a **best guess** (D52): `make rules-status` lists them and
production refuses them until Yale confirms them (O32, O33).

```mermaid
stateDiagram-v2
    direction TB
    state "06 Suit readiness" as suit_readiness {
        readiness_check --> attorney_suit_review: ready
    }
    suit_readiness --> Escalated: not_ready (conditions named)
    suit_readiness --> complaint: approved
    state "07 Complaint and filing" as complaint {
        open_lawsuit --> choose_complaint --> generate_complaint --> approve_complaint
        approve_complaint --> generate_service_instructions --> approve_service_instructions
        approve_service_instructions --> file_complaint --> await_case_number
    }
    complaint --> service: complaint_filed
    state "08 Service" as service {
        await_service --> generate_reissue: certified mail unclaimed
        generate_reissue --> await_service: re-served (ordinary mail)
        await_service --> generate_c03: refused
        generate_c03 --> await_service: C03 filed
    }
    service --> answer_period: service_perfected
    service --> Escalated: service_failed / 6 months
    state "09 Answer period" as answer_period {
        await_answer --> attorney_contested_review: answer / counterclaim
    }
    answer_period --> ContestedCaseReview: attorney's path chosen
    answer_period --> PaymentReview: payment_received
    answer_period --> default_judgment: answer period ran out
    state "10 Default judgment" as default_judgment {
        default_scra_scrub --> scra_reviewed --> default_notice_check --> generate_c04
        generate_c04 --> generate_c05 --> generate_c06 --> amounts_match
        amounts_match --> default_scra_fresh --> file_default_motion --> await_judgment
        await_judgment --> record_judgment: judgment_entered
    }
    default_judgment --> ReadyForPostJudgment: recorded
    default_judgment --> Escalated: contact / mismatch / denied / 60 days
```

| Step | Kind | What happens | Outcomes → where |
|---|---|---|---|
| `readiness_check` | check `suit_readiness` | Six conditions, each a firm rule, each line kept for the attorney (`result_refs.conditions`, shown in the approval): **notice** (`litigation.readiness.notice`: L01 mailed, the pre-suit deadline completed, no `mail_returned` report since - verified or not), **holds** (no active hold restricting `file_lawsuit`), **limitations** (Ohio 6 years from the later of last payment / charge-off), **scra** (`litigation.scra_freshness`: the client's `scra_freshness_days`, Barclays in business days; and clear), **media** (an agreement or statements; debt buyers also a bill of sale), **venue** (`courts.directory`: the court whose venue covers the consumer's ZIP; balance within its limit) | ready → next · not_ready → **escalate** naming each failed condition |
| `attorney_suit_review` | approval (`choices: suit_readiness`) | The attorney sees the conditions and chooses interest (default `0%`, rule `litigation.claim`), interest start, venue basis, and for Midland the statement source. Sign-off rule `lifecycle.signoff.file_lawsuit` requires this approval before any `file_lawsuit` step | approved → 07 · rejected → closing review · changes → escalate |
| `open_lawsuit` | action | The `lawsuits` row (status `preparing`): court from the check, claim frozen (principal = current balance + the choices), service method (`litigation.service.method`), the approving attorney assigned | opened → next |
| `choose_complaint` / `generate_complaint` / `approve_complaint` | check / document / document_approval | MID01 for Midland, else C01; built from the lawsuit; `attorney_signs`: only the attorney named in it may approve it | → next |
| `generate_service_instructions` / approve | document / document_approval | C02 (certified mail; `attorney_review`) | → next |
| `file_complaint` | integration `court_efile/file_documents` (**fake**) | One envelope with C01/MID01 + C02; the release check (D28) on each; a `court_activities` `filing` row per document; lawsuit `submitted`; `complaint.efiled` event | filed → next · rejected → escalate |
| `await_case_number` | await (`litigation.filing_confirmation`, 10 days from `complaint.efiled`) | The clerk's acceptance arrives as a **court event** `complaint_filed` (case number, judge): lawsuit `filed`, `filed_at`, case number | complaint_filed → 08 · elapsed → escalate |
| `await_service` | await (`litigation.service_deadline`, 6 months from `complaint_filed`) | Court events `service_perfected` (method), `certified_mail_unclaimed`, `service_refused` (with the clerk's `ordinary_mail_on` for C03), `service_failed`. An event resolves one await only, so the step can wait again after a re-service | perfected → 09 · unclaimed → C02 re-issue by ordinary mail, filed, wait again · refused → C03 filed, wait again · failed / elapsed → escalate |
| `await_answer` | await (`litigation.answer_period`, 28 days from `service_perfected`, rolled to a court day) | `answer_filed` (answer type) and `counterclaim_filed` also open the `answer_reported` hold (no default judgment) even when the report is unverified (D40); `counterclaim_filed` starts the background `counterclaim_reply` deadline | answer / counterclaim → contested review · payment → **end: payment_review** · elapsed → 10 |
| `attorney_contested_review` | approval (`choices: contested_case`) | path: judgment_on_pleadings / discovery / settle / dismiss / other (the flows are not built) | approved → **end: contested_case_review** |
| `default_scra_scrub` → `scra_reviewed` | integration / approval | A fresh DMDC check; the reviewer or attorney who approves `scra_reviewed` signs C05 (D22, D56). Sign-off rule `lifecycle.signoff.default_judgment` requires it before any `default_judgment` step | clear → next · active duty → hold + escalate |
| `default_notice_check` | check | `litigation.default.notice_if_appeared`: any `defendant_contact` report since the suit began → a person decides (Civ.R. 55(A) notice) | none → next · contact → escalate |
| `generate_c04` … `approve_c06` | document / document_approval ×3 | C04 (`attorney_signs`), C05 (`attorney_review`), C06 (`attorney_signs`; post-filing payments from `payment_records`, $0.00 when none) | → next |
| `amounts_match` | check `default_judgment_amounts` | The claim each of C04 / C05 / C06 was built with (kept on `document.generated`) must agree: principal, interest rate, interest start | match → next · mismatch → escalate |
| `default_scra_fresh` | check `scrub_freshness` (`litigation.scra_freshness`) | Still fresh right before filing (the client's rule) | fresh → next · stale / missing → re-scrub, re-review, rebuild |
| `file_default_motion` | integration `court_efile/file_documents` | One envelope: C04 + C05 + C06; lawsuit `default_requested` | filed → next · rejected → escalate |
| `await_judgment` | await (`litigation.judgment_wait`, 60 days) | Court events `judgment_entered` (amount, interest rate, costs) / `judgment_denied` | entered → next · denied / elapsed → escalate |
| `record_judgment` | action | The `judgments` row (amount, rate as a fraction, judgment date, C06 as the evidence document) | recorded → **end: ready_for_post_judgment** |

**Court events** (`court: true` in the playbook) are also `court_activities` rows linked to the
lawsuit. A person's report is verified and moves the lawsuit; an agent / docket-feed report is
recorded `unverified` and moves nothing (D40). **Background deadlines** (`background:` in the
playbook, docs/litigation.md c): the counterclaim reply runs beside the main path from a verified
`counterclaim_filed`; `counterclaim_reply_filed` closes it; if it runs out the case escalates. A
lifecycle that reaches an ending keeps running while one is open; if it runs out after the
ending, it leaves a task for a person.

### 3.5 Inbound documents (pieces 4 and 5)

Plan and decisions: [docs/inbound_documents.md](inbound_documents.md), D73-D82. An incoming PDF
(`make ingest file=... source=mail|email|court|vendor`) is stored encrypted, its text read
(pypdf; a scan with no text is never sent to the model), and the `inbound_document` agent
extracts its type, identifiers and fields - each with a page + quote that code checks. Code
matches the case (`inbound.matching`: court case number, our reference, full account number,
last 4 digits + name, name + address) and builds the proposal. A **protective** document
(dispute, original-creditor request, cease, attorney, bankruptcy, death, hardship, complaint,
fraud, answer, counterclaim - or any protective signal the agent quotes) is reported to the
case's lifecycle as an **unverified agent report** at once: its hold opens (on every candidate
case when the match is not unique), nothing else happens - no routing, no await resolved.

A person decides in the queue (`make inbox`, `make inbox-show`, `make inbox-decide`): **confirm**
or **correct** reports the event(s) as that person through the lifecycle's own `report_event`
(verified: it may route, resolve an await, start a background deadline) and reuses the
proposal's hold; **reject** releases only the holds this proposal opened, as their release roles
allow (else an attorney task); **media** files it as account media. Proposals waiting past
`inbound.verification_wait` escalate; a protective one keeps its hold. Dated events keep the
received date (mail) or the document's date (court), never the verification time.

---

## 4. Holds and events: things that can happen at any time

A hold can open **at intake** (an intake rule names it), **from a step** (a scrub match) or **from
a reported event** (`make case-event`; later the mail-sorting agent). There is one set of hold
types, defined in the workflow YAML.

**Events** (YAML `events:`) are what people (and later agents / vendor feeds) report. Each says
who may report it (`reported_by` roles), whether it must be verified first
(`needs_verification`) and whether the report must give the real date it happened (`dated`,
`occurred_on`). An event can **open a hold** (`hold`), **end an `await` step**, or both. Every
report is a case event named after it (`occurred_at` = when it happened, `recorded_at` = when it
was reported). A person's report is verified; an agent / vendor report of an event that needs
verification is recorded unverified and ends nothing until piece 5 verifies it - but it still
opens its hold: an unverified report can make a case safer, never move it forward (D40).

**`await` steps** (none in the real playbook yet; litigation, piece 8, will use them) wait for the
first of their `events` or their `deadline_rule`, whichever comes first: an event that already
happened since the deadline's counting start counts at once; a routing hold interrupts; the
deadline is always closed (cancelled or completed). A dated event reported after its deadline ran
out, but dated before it, escalates (D33). Plan and answers: [events_and_deadlines.md](events_and_deadlines.md).

**Disputes** (side stage `dispute_response`, plan and answers in [disputes.md](disputes.md)): a
reported `dispute_received` / `original_creditor_request` (dated; `details`: channel, what is
disputed) opens `dispute_pending` (all collection stopped). A **verified** report routes the case
into the side stage and records where it was; the stage classifies it by rule (timely = written
and received by the validation end date stored on the mailed L01; a late or oral one gets the
narrower `dispute` hold), picks the letter (L03 for an original-creditor request, L04 with a
cease on file, a possible L18 when already answered - the attorney decides - else L02), the
attorney confirms it and picks the enclosures (`make decide ... choices='{...}'`), the letter is
built, approved as its class requires, **delivered** (mail) with its enclosures, the holds are
released and the case **returns** to the step it was on, which runs again. After a dispute the
45-day pre-suit clock restarts from the response mailing (D43). Account documents are attached with
`make doc-attach` and listed with `make doc-list`.

**Deadline math** (`app/lifecycle/calendar.py`, one function for every count, including the Reg F
validation end date): counting choices are rule data (`count`, `start_day`, `roll_forward`,
`mail_service_extra_days`, `takes_effect`, `calendar`); holiday calendars are versioned rules
in [rules/calendars.yaml](../rules/calendars.yaml) (federal legal public holidays only - court
days need an Ohio court calendar, open item O16).

```mermaid
sequenceDiagram
    autonumber
    actor Op as Operator
    participant WF as CaseLifecycleWorkflow
    participant DB as PostgreSQL
    actor Atty as Attorney

    Op->>WF: report_event(bankruptcy_notice) [Update]
    WF->>DB: open_hold: hold.opened event + case_holds row
    alt hold type has on_open (bankruptcy -> closing review)
        WF->>WF: interrupt: withdraw the pending approval / stop the timer
        WF->>WF: continue at the closing review
    else no on_open (e.g. hardship, fraud)
        WF->>WF: carry on - a step needing a blocked capability waits
    end
    Atty->>WF: release_hold [Update] (role from the YAML)
    WF->>DB: hold resolved + hold.released event
    WF->>WF: blocked step re-checks and continues
```

| Hold type | Blocks | Released by | Routes the case | Opened by |
|---|---|---|---|---|
| `dispute` | suit, default judgment | attorney | - | intake (open, unverified dispute), event `dispute_received` |
| `cease_and_desist` | calls, texts, emails | never clears | - | intake (cease-communication), event |
| `bankruptcy` | contact, notice, suit, default, enforcement | attorney | closing review | scrub, event (intake REJECTs bankruptcy) |
| `deceased` | suit, default, contact, notice | attorney | a person (escalate; probate/estate not built) | intake (ROUTE), scrub, event |
| `active_duty` | default judgment | attorney | - | intake (HOLD), scrub, event |
| `hardship` | contact, suit | attorney, reviewer | - | event |
| `litigious_consumer` | contact, notice, suit | attorney | litigious review | scrub |
| `represented_by_attorney` | contact | attorney | - | intake (FLAG), event |
| `client_recall` | contact, notice, suit, default, enforcement | never clears | closing review | event |
| `complaint` | contact, suit | attorney | - | event |
| `fraud_identity_theft` | contact, notice, suit, default | attorney | - | event |
| `motion_to_vacate` | enforcement | attorney | - | event |
| `media_missing` | suit | attorney, reviewer | - | intake (HOLD) |

Where the client's intake test cases and the lifecycle map disagree, **the test cases win**
(e.g. SCRA only blocks default judgment, deceased is routed to a person instead of closed).

---

## 5. People in the loop: approvals, escalations

```mermaid
sequenceDiagram
    autonumber
    participant WF as CaseLifecycleWorkflow
    participant DB as PostgreSQL
    actor Rev as Reviewer / Attorney
    participant CLI as make decide

    WF->>DB: request_approval: approvals row (pending) -> task "waiting"
    Note over WF: durable wait (no worker held, survives restarts)
    Rev->>CLI: make approvals / make decide approval=... decision=approve
    CLI->>WF: submit_decision [Temporal Update]
    WF->>WF: validator: is THIS approval pending? not already decided?
    WF->>DB: record_decision activity: role from the step's rule<br/>+ approvals trigger (attorney role for attorney_review)
    alt refused (wrong role, ...)
        DB-->>CLI: error, the workflow keeps waiting
    else recorded
        WF->>WF: approved / rejected / changes_requested -> transition from the YAML
    end
```

* **Escalation** (unmapped outcome, missing sign-off, failure after retries, loop guard,
  deceased routing): the case waits, with a "Needs attention" task. An attorney or reviewer runs
  `make resume case=... to=stage:<key>|step:<id>|end:<ending> by=<email>`.
* Roles: approvals per rule (`approver_roles`); hold release per hold type; reporting events:
  operator, reviewer, attorney, firm admin; resuming: attorney, reviewer, firm admin.

---

## 6. Where each of the client's 22 test cases goes

Verified end to end by `test_the_22_client_test_cases_through_intake_and_lifecycle`
([tests/integration/test_durable.py](../tests/integration/test_durable.py)), with fake vendors
returning "clear". No notice is mailed from the NPF **sample** file: consumers outside Ohio are
refused (the template package is Ohio only), and the Ohio case lacks the account number,
original creditor and itemization figures a full YGC file carries
([case_data_decisions.md](case_data_decisions.md) D6, D7). With those facts stored the Ohio
case's L01 builds (`tests/integration/test_case_data.py`).

| Test case | Intake | First stop in the lifecycle | After all approvals |
|---|---|---|---|
| Time-barred, bankruptcy, below minimum, outside FL footprint | REJECT | no case, no lifecycle | - |
| Dispute verified (control, OH), padded id (NY) | ACCEPT | attorney pre-demand review | notice **refused at generate_notice** → escalated (see below) |
| Name parsing (name fills the 43-character field) | FLAG (`name_may_be_truncated`, owner decision D12; the CSV says ACCEPT) | intake review | - |
| SCRA active duty (NJ) | HOLD (`active_duty`) | attorney pre-demand review | notice refused (outside Ohio) |
| Open unverified dispute (NY) | HOLD (`dispute`) | attorney pre-demand review | notice refused (outside Ohio) |
| Media not received (PA) | HOLD (`media_missing`) | attorney pre-demand review | notice refused (outside Ohio) |
| Deceased | ROUTE (`deceased`) | escalated before any step | a person routes it (probate) |
| Cease-communication (PA) | FLAG (`cease_and_desist`) | intake review | notice refused (outside Ohio) |
| Represented by counsel (NJ) | FLAG (`represented_by_attorney`) | intake review | notice refused (outside Ohio; counsel details are not stored either) |
| 9 data problems (SSN/DOB blank, address mismatch, balance, PO box, ZIP/state, dates, product code, account date, duplicate) | FLAG | intake review | continue after the reviewer approves |

---

## 7. What gets written where

| Table | Written when |
|---|---|
| `intake_batches`, `intake_records` | intake: the file and every line (SSN encrypted), outcome + findings |
| `consumers`, `accounts`, `cases` | intake: non-rejected placements; `cases.lifecycle_stage` / `status` updated by the lifecycle |
| `case_holds` | intake rules, scrub outcomes, reported events; resolved on release |
| `workflow_definitions` | `make load-workflows` (versioned) |
| `agent_plans` | one per lifecycle run of a case: pins the definition version + Temporal workflow id |
| `agent_tasks` | one per step run (+ one per escalation); `result_refs` holds the outcome |
| `agent_executions` | one per agent run (notes extraction, checklist) |
| `approvals` | approval steps; document approvals (`target_type document`, `target_hash` = the PDF's sha256); decided via `make decide` |
| `compliance_checks` | scrub results (`scrub.scra`, `scrub.lexisnexis`) |
| `integrations`, `integration_operations` | every vendor call (idempotency key = the step's task id) |
| `documents` | generated letters (encrypted file under `.data/objects/`): draft → review → approved → final, or archived (superseded / rejected); a rebuild is the next version of the same family |
| `communications`, `communication_deliveries` | mailed letters |
| `case_deadlines` | timer steps (rule ref + calculation inputs) |
| `case_events` (append-only) | everything: intake decision, stage entered, step completed, holds, approvals, checklist, documents, mailings, escalations, end |

---

## 8. Running it

```bash
make up && make worker                         # services + worker (keep running)
make lifecycle case=SYN-00002                  # a seeded case (or NPF-... after intake)
make lifecycle case=SYN-00004 fake=lexisnexis=bankruptcy   # steer the fake vendors (dev only)
make case-status case=SYN-00002                # state, stage, step, holds, every step's outcome
make approvals                                 # pending approvals
make doc-approvals                             # documents waiting for approval (exact PDF + sha256)
make doc-show document=<id> by=attorney@example.com   # write the PDF to .data/review/ to read it
make decide approval=<id> decision=approve reviewer=attorney@example.com notes="..."
make case-event case=<case> event=<dated event> by=<email> occurred_on=2026-11-20   # dated events
make case-event case=SYN-00002 event=dispute_received by=operator@example.com occurred_on=2026-11-20 details='{"channel": "mail", "disputes": ["amount"]}'
make doc-attach case=SYN-00002 file=agreement.pdf kind=agreement title="Loan agreement" by=reviewer@example.com
make doc-list case=SYN-00002
make decide approval=<id> decision=approve reviewer=attorney@example.com choices='{"response": "L02", "enclosures": ["<doc id>"]}'
make release-hold case=SYN-00002 hold=<hold id> by=attorney@example.com
make resume case=SYN-00002 to=stage:pre_demand_review by=attorney@example.com
```

Seed users: `attorney@example.com` (attorney + reviewer), `reviewer@example.com`,
`operator@example.com`, `firm.admin@example.com`, `client.viewer@example.com`.

## 9. Changing the lifecycle

1. Edit [workflow_definitions/collections_lifecycle.yaml](../workflow_definitions/collections_lifecycle.yaml)
   (timings and approver roles are firm rules in [rules/baseline_rules.yaml](../rules/baseline_rules.yaml)).
2. `make load-rules` (if rules changed), then `make load-workflows`. Validation refuses the file if
   any step outcome is unhandled, a target / rule / agent / vendor / hold type is unknown, or a
   step is unreachable.
3. New cases use the new version; running cases keep theirs.
4. A new **kind** of building block (a new check, vendor operation, agent or template) needs code:
   register it in [app/lifecycle/catalog.py](../app/lifecycle/catalog.py) with its outcomes and
   implement it in [app/services/lifecycle_steps.py](../app/services/lifecycle_steps.py).

## 10. Not built yet

* Real vendors (DMDC, LexisNexis, PACER, print/mail, e-filing, payments): fakes only, refused
  outside local/test.
* Case data for any template other than L01 (`make case-data-coverage` lists what blocks each);
  the real YGC fields for account number, original creditor and itemization figures (the NPF
  sample file lacks them, so NPF notices are refused today); consumers outside Ohio (the
  template package is Ohio only). Open decisions: [case_data_decisions.md](case_data_decisions.md).
* Stage 05 collection activity; the contested path (C07, C08, C09, C19), post-judgment and
  stage 11; probate/estate handling; sending to counsel; a real e-filing vendor and docket feed.
* Moving running cases to a new definition version; each filing court's own closures (O16, the
  R.C. 1.14 best guess ships as `calendar.oh_courts`); OCR for scanned mail (inbound documents
  read only PDFs with a text layer); a mailbox / docket-feed connector (`make ingest` is manual).
* Timings from the 2023 map (SCRA 30 days, 45 days to suit) need attorney confirmation.
