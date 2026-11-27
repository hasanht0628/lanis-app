# Disputes stage (piece 8, part 1)

**Built 2026-11-26** with the owner's answers (D41-D51 in
[case_data_decisions.md](case_data_decisions.md)): rules `disputes.*`, P7, P8 and
`documents.delivery` in `rules/baseline_rules.yaml`; the `dispute_pending` hold, the two dated
events with structured `details` and the `dispute_response` stage in the playbook;
`app/services/disputes.py`; returning side stages (`returns` + `return`) in the engine; run-time
template choice; structured approval choices; the builder's `dispute` section; enclosures
(`make doc-attach`, `make doc-list`); the `deliver` step (mail). Changes from the plan below: the
pre-suit clock **restarts** from the later of the notice and the response mailing (D43); both
dispute events need verification, so an agent / vendor report holds the case but routes nothing
(D35, D44); every hold that stops contacting the consumer also stops a dispute response (O31).
Not built: email delivery (designed below), the Yale items (O27-O31).

## The plan (step 1)

A dispute or validation request arrives -> the case is held -> the right response letter is
built from the case data -> approved -> mailed -> the hold is released -> the case goes back to
where it was. Written 2026-11-26; nothing here is built yet. New decisions will be D41+, open
items O27+, and every legal item below goes to "For Yale" in
[case_data_decisions.md](case_data_decisions.md).

**About the sources.** I give the statute / regulation each rule rests on from general
knowledge. The section numbers (especially the 12 CFR 1006.38 paragraphs) need checking against
the current text, and every rule ships with `needs_attorney_confirmation: true`. Where I do not
know a source, the row says **no source - Yale** and nothing is built for it until you answer.

## a) The legal model as rules

| rule (proposed key) | parameters | source | effect on holds / steps |
|---|---|---|---|
| `disputes.written_channels` | written: `mail`, `email`, `fax`, `portal`; oral: `phone`, `in_person` | 15 U.S.C. 1692g(b) ("in writing"); Reg F treats electronic disputes the collector accepts as written (12 CFR 1006.38 - paragraph to confirm); L01 tells consumers they may dispute at `firm.dispute_email` | decides `written` from the report's channel |
| `disputes.timely` | timely = written AND received on or before the **validation end date printed on the L01 that was mailed** (stored on that L01's build, see below); no L01 mailed yet -> `treat_as_timely` | 15 U.S.C. 1692g(b); 12 CFR 1006.34(b)(5) (validation period), 1006.38 (disputes) | timely written -> hold `dispute_pending` stays (all collection stopped) |
| `disputes.stop_until_response` | a timely written dispute stops collection of the debt **until the response (verification, L02/L04/L18) is mailed**; scope `whole_debt` (not only the disputed portion) | 15 U.S.C. 1692g(b) ("shall cease collection ... until the debt collector obtains verification ... and a copy ... is mailed"); 12 CFR 1006.38(d)(2) | `dispute_pending` restricts every collection capability; released only after `mail_dispute_response` |
| `disputes.original_creditor_request` | a timely written request for the original creditor's name and address stops collection until it is mailed (L03) | 15 U.S.C. 1692g(b); 12 CFR 1006.38(c) or (e) (paragraph to confirm) | same hold `dispute_pending`; response L03 |
| `disputes.late_or_oral` | a late (after the validation end date) or oral dispute: **the firm still answers it**, the case may not be sued / judgment taken until answered; no full collection stop | 15 U.S.C. 1692g(b) (the stop applies to timely written disputes only); 15 U.S.C. 1692e(8) (a debt known to be disputed must be reported as disputed - credit reporting is not built). Answering late / oral disputes and blocking suit is **firm policy - no source, Yale** | `dispute_pending` is swapped for the existing `dispute` hold (suit + judgment only) by rule, recorded |
| `disputes.duplicative` | an earlier written dispute on this case was answered with a full verification (an L02 / L04 we mailed), and the attorney confirms the new one has no new and material information -> L18 | 12 CFR 1006.38(d)(2)(ii) (duplicative disputes; L18's `law` field) | response L18 instead of L02; same hold handling as its timeliness |
| `disputes.cease_on_file` | an active `cease_and_desist` hold -> L04 (no balance, demand or offer in the letter or enclosures) | 15 U.S.C. 1692c(c) (L04's `law` field). Whether a verification may be sent after a cease letter, and in what form: **Yale** | response L04 |
| `disputes.release_on_mailing` | the dispute hold(s) for this dispute are released when its response is mailed (print vendor accepted it), by the system, citing this rule | 1692g(b) ("is mailed") | action `release_hold` after `mail_dispute_response` |
| `documents.letter.signer` (P7) | dispute letters are signed by the firm (`firm.name`, no title) | **firm policy - Yale** | needed by L02, L03, L04, L18 |
| `documents.letter.mini_miranda` (P8) | dispute responses are subsequent communications: the short statement ("This communication is from a debt collector") | 15 U.S.C. 1692e(11) | needed by L02, L03, L18 |

Not proposed (no source; Yale decides whether one exists): a deadline by which we must answer
(the FDCPA sets none; collection just stays stopped - a client contract or firm SLA may).

### One dispute hold or two?

**Two**, answering the open memory.md question:

| hold | opened by | restricts | released |
|---|---|---|---|
| `dispute` (exists, unchanged) | intake (an unverified dispute with the previous collector, from the placement notes - the client's test file: "verify before suit"), and a **late or oral** dispute after classification | `file_lawsuit`, `default_judgment` | attorney (as today), or the response mailing (`disputes.release_on_mailing`) |
| `dispute_pending` (new) | `dispute_received` / `original_creditor_request` the moment they are reported (strictest first, also for unverified reports - D40) | `contact_consumer`, `call`, `text`, `email`, `send_validation_notice`, `file_lawsuit`, `default_judgment`, `enforcement` - everything except sending the response itself (`send_dispute_response`) | the response mailing; or swapped for `dispute` when the dispute is late or oral |

`dispute_pending` routes the case into the response stage (`on_open: stage:dispute_response`,
returning - b) **only when the report is verified**: an unverified agent / vendor report opens
the hold (safer) but never starts a letter (D40).

Yale questions in this part: is "stop all collection, whole debt" right (vs only the disputed
portion); is `send_validation_notice` stopped by a dispute that arrives before the notice is
mailed; are late / oral disputes answered and does that block suit; may we verify after a
cease letter (L04).

## b) "Return to where it was"

The engine routes on interrupts but cannot come back. Proposal:

* A hold type may say `returns: true` with its `on_open`. When such a hold interrupts the case,
  the workflow records a **return point** (stage + step) and routes to the side stage.
* The side stage ends with the new transition **`return`**: back to the return point. That step
  **runs again from its start** (a new visit, a new task).
* Return point by what the case was doing:

| when the dispute came in | interrupted how (today) | on `return` |
|---|---|---|
| an approval (e.g. attorney pre-demand review) | approval withdrawn | the approval step runs again: a new approval request |
| a `wait` / `await` (e.g. the 45-day pre-suit wait) | timer stopped, deadline cancelled (D37) | the step runs again and opens a new deadline counted from its rule's `from_event` - for the pre-suit wait the latest `validation_notice.mailed`, so **the same due date: the clock continues, it does not pause or restart** |
| a check / document / integration step | finishes its activity; the interrupt is taken before the next step | the step that would have run next |
| blocked at a gate | stops waiting | that step again (it re-checks the gate) |
| already in `dispute_response` | - | not re-routed: the event and hold are recorded, and the stage answers every open dispute before returning (a loop at its end) |

* Another routing hold during the side stage (e.g. bankruptcy, no `returns`) routes as today and
  **drops** the return point. An escalation keeps it, so `resume ... to=return` works.
* The return point is carried across continue-as-new; behind `workflow.patched`.
* Validation: `return` is allowed only in a stage that a `returns: true` hold routes to.

**Yale question:** should the 45-day pre-suit clock continue (default above), pause (add the days
spent in the dispute), or restart from the response mailing? Restart needs no code: the rule's
`from_event` would become "the latest of `validation_notice.mailed`, `dispute_response.mailed`".
I will not change it without an answer.

## c) YAML and catalog

```yaml
holds:
  dispute_pending:
    title: Dispute or request awaiting our response (collection stopped)
    restricts: [contact_consumer, call, text, email, send_validation_notice, file_lawsuit,
                default_judgment, enforcement]
    release_roles: [attorney]
    on_open: stage:dispute_response
    returns: true                          # new: come back after the side stage

events:
  dispute_received:
    title: Dispute or validation request received
    hold: dispute_pending                  # was: dispute
    reported_by: [operator, reviewer, attorney, firm_admin]
    needs_verification: false
    dated: true                            # occurred_on = when we received it
    details:                               # new: structured fields, checked on report
      channel: {one_of: [mail, email, fax, portal, phone, in_person], required: true}
      disputes: {any_of: [whole_debt, amount, identity, other], required: true}
      other: {text: true}                  # free text only for "other"
  original_creditor_request:
    title: Request for the original creditor's name and address
    hold: dispute_pending
    reported_by: [operator, reviewer, attorney, firm_admin]
    dated: true
    details:
      channel: {one_of: [mail, email, fax, portal, phone, in_person], required: true}

stages:
  - key: dispute_response
    title: Dispute or validation request response
    steps:
      - id: apply_dispute_hold             # action: timeliness by rule; late / oral -> swap
        kind: action                       #   dispute_pending for dispute (recorded)
        action: classify_dispute_hold
        outcomes: {kept: next, downgraded: next, not_verified: return, nothing_open: return}
      - id: choose_dispute_response        # check: which letter, by rule
        kind: check
        check: dispute_response
        outcomes:
          staff: step:generate_dispute_response          # L03
          attorney: next                                 # L02 / L04 / possible L18
      - id: attorney_dispute_review
        kind: approval
        approval_rule: disputes.approval.response        # attorney
        choices: dispute_response                        # new: structured choices (d)
        outcomes: {approved: next, rejected: escalate, changes_requested: escalate}
      - id: generate_dispute_response
        kind: document
        templates: [L02, L03, L04, L18]                  # new: chosen at run time (d)
        template_from: [attorney_dispute_review, choose_dispute_response]
        capabilities: [send_dispute_response]
        outcomes: {generated: next}
      - id: approve_dispute_response
        kind: document_approval
        document_step: generate_dispute_response
        outcomes: {approved: next, not_required: next, changes_requested: escalate,
                   rejected: escalate}
      - id: mail_dispute_response
        kind: integration
        provider: print_vendor
        operation: mail_letter                           # mails the letter + its enclosures
        capabilities: [send_dispute_response]
        params: {document_step: generate_dispute_response, event_type: dispute_response.mailed}
        outcomes: {mailed: next, letter_date_passed: step:generate_dispute_response}
      - id: release_dispute_hold
        kind: action
        action: release_dispute_holds                    # rule disputes.release_on_mailing
        outcomes: {released: next}
      - id: more_disputes
        kind: check
        check: open_disputes
        outcomes: {more: step:apply_dispute_hold, none: return}
```

Catalog: check `dispute_response` (staff / attorney), check `open_disputes` (more / none),
actions `classify_dispute_hold` (kept / downgraded / not_verified / nothing_open) and
`release_dispute_holds` (released); the `return` transition; `returns` on holds; `details` on
events; `choices` on approval steps; `templates` + `template_from` on document steps (validation:
each named template exists, has an approval class, and the `template_from` steps come earlier).

Which dispute a run answers: the earliest **verified** `dispute_received` /
`original_creditor_request` case event with no `dispute_response.mailed` naming it. The response's
build and mailing record that event's id.

## d) The response choice: code vs attorney

| part | who | how |
|---|---|---|
| original-creditor request -> L03 | code | event type |
| `cease_and_desist` hold active -> L04 | code | `disputes.cease_on_file` |
| an earlier dispute already answered with L02 / L04 -> **possible duplicate** | code | the earlier response's `dispute_response.mailed` event |
| "nothing new and material" -> L18, otherwise L02 | **attorney** | `attorney_dispute_review` |
| which enclosures (L02, L04) | **attorney** | same step |
| `dispute.response` (optional text answering specific issues) | **attorney** (drafted) | same step |

The attorney's choice is a structured decision, not free text: `make decide ... choices=...`
(`DecisionInput.choices`, checked against the step's `choices` spec: the allowed templates from
the check, enclosure ids that are this case's account documents, unchanged). It is stored on the
approval task (`agent_tasks.result_refs.choices`, existing jsonb - the G8 home) and on the
`approval.approved` case event, and the builder reads it. No new column.

## e) Enclosures

Today **nothing** stores account documents (the media intake is not built).

Smallest way:

* `make doc-attach case=SYN-00002 file=path/to/agreement.pdf kind=agreement title="Cardmember
  agreement" by=reviewer@example.com` stores the PDF encrypted as a `documents` row:
  `document_type = account_media`, `source_type = upload:<kind>` (kinds: agreement, statement,
  bill_of_sale, chain_of_title, payment_history, other), `status = final`, sha256, created by
  that person; event `document.attached`. Only PDFs (checked by their first bytes).
* `make doc-list case=SYN-00002` lists the case's documents (id, type, title, version, status,
  sha256 prefix).
* The letter records what it encloses: the `document.generated` event gets
  `enclosures: [{document_id, version, sha256, title, kind}]`; the communication's
  `attachment_document_ids` = the letter + its enclosures; the release check before mailing
  re-hashes every enclosure's stored file against the recorded sha256 (a changed enclosure is
  refused, like a changed letter). The letter prints the enclosure titles (`dispute.enclosures`).

Test fixtures: the synthetic set in `~/Desktop/synthetic_account_document_dataset_v2` - only if
you agree (Q9); I have not opened it. Otherwise the tests generate tiny PDFs themselves.

## L01 stores its validation end date

The L01 build already knows `validation.end_date`; it will be stored on the L01's
`document.generated` event (`validation_end_date`), so timeliness is a lookup, never a
recomputation. Notices built before this change have none: proposed - treat a dispute on such a
case as timely (the stricter reading).

## f) Field map: L02, L03, L04, L18

Beyond what L01 already builds (consumer, recipient, account, balance, letter date / reference /
attorney_reviewed, case / court / plaintiff / defendant before suit):

| field | used by | source | status |
|---|---|---|---|
| `dispute.received_date` | L02, L04, L18 | the answered dispute event's `occurred_at` (dated, D38), case time zone | available once built |
| `dispute.enclosures[]` | L02, L04 | titles of the enclosures the attorney chose (e) | available once built; **needs attached documents** |
| `dispute.response` | L02, L04 | attorney text from `attorney_dispute_review` (may be '') | drafted |
| `dispute.previous_received_date` | L18 | the earlier answered dispute's `occurred_at` | available once built |
| `dispute.previous_response_date` | L18 | that dispute's `dispute_response.mailed` date | available once built |
| `account.original_creditor_address` | L03 | debt buyers: `accounts.extra_data.original_creditor.address` (seed has it); original creditors: the client's address - **gap G11** (`clients.config.address`) | split |
| `account.number_masked` | all four | as L01 (client settings) | available |
| `letter.signer`, `letter.signer_title` | all four | rule P7 | **needs rule (Yale)** |
| `letter.mini_miranda_full` | L02, L03, L18 | rule P8 (1692e(11)) | **needs rule (Yale)** |
| `letter.attorney_reviewed` | L02, L03, L18 | as L01: an approved attorney pre-demand review in this plan | available - **Yale**: does the attorney's dispute review also count? |
| `recipient.*` | all four | the consumer; a dispute sent by the consumer's attorney is refused until counsel is stored (O8 / O26) | split |
| `case.number`, `court.name`, `plaintiff.name`, `defendant.name` | L02, L03, L18 | '' before suit (as L01); a dispute after suit is refused until lawsuit data exists | available pre-suit |

Coverage after step 2 (expected): L02, L03, L04, L18 buildable from the builder's side once P7 and
P8 exist; per case, L02/L04 need attached documents, L03 needs the original creditor's address.

## Questions

1. **Q1 Two holds** (`dispute` unchanged; new `dispute_pending` that stops all collection until
   the response is mailed), with late / oral disputes swapped to `dispute` - OK?
2. **Q2 Sources.** OK to ship the rules above with these sources marked for confirmation, and to
   put every "no source - Yale" item in "For Yale" and build nothing for them until answered?
   (late / oral handling, cease + verification, a dispute before the notice, P7.)
3. **Q3 Return** as in b): re-run the interrupted step; the pre-suit clock continues until Yale
   says otherwise?
4. **Q4 Only verified reports route** into the response stage (an unverified one only holds) - OK
   under D40?
5. **Q5 Structured choices** on approval steps (`DecisionInput.choices`, stored on the task's
   `result_refs`) - OK, no new column?
6. **Q6 Run-time template choice** on a document step (`templates` + `template_from`) instead of
   four document / approval / mail chains - OK?
7. **Q7 Enclosures** as `account_media` documents via `make doc-attach`, PDFs only, recorded on the
   letter's build and re-hashed before mailing - OK?
8. **Q8 Old L01s** without a stored validation end date: treat their disputes as timely - OK?
9. **Q9 Test fixtures:** may I use `~/Desktop/synthetic_account_document_dataset_v2`, or should the
   tests make their own small PDFs?
10. **Q10 P7 / P8 now:** dispute letters signed by the firm with no title, short debt-collector
    statement - may I add those two rules (marked for confirmation) so the letters can be built?

## Delivery (D51)

The dispute response is sent by a `deliver` step (`delivery/deliver_document`), not a mail step:
the channel comes from the firm rule `documents.delivery` (`default`, `by_template`,
`email_enabled`). **Built: mail** (the print vendor; the communication lists the letter and its
enclosures; `dispute_response.mailed` names the dispute it answers). The release check before the
vendor call is the same as for mail (exact PDF, approval pinned, every enclosure re-hashed).

**Email - designed, not built.** It would be used only when ALL of these hold, checked in code:

1. the rule allows email for that template (`by_template: {L02: [email, mail]}`) and
   `email_enabled: true`;
2. the consumer's consent to electronic delivery is recorded (a dated event naming the address
   and how consent was given), and not withdrawn;
3. the conditions of **12 CFR 1006.42** (delivering required disclosures electronically: E-SIGN
   consent, or the 1006.42(c)/(d) alternatives), the **1006.6(d)(4)** safe harbor for the email
   address and the opt-out notice are confirmed by Yale (O30) and expressed as rule parameters;
4. a bounce or delivery failure = **not sent**: the step falls back to the next channel (mail) and
   records both attempts; the dispute hold stays until a delivery succeeds.
