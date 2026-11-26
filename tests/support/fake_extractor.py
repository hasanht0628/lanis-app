"""Offline stand-in for the Notes Extraction Agent (no API calls).

Reads the NPF note templates with regular expressions and returns NotesFacts JSON through a
PydanticAI FunctionModel, so the whole intake pipeline can be tested deterministically. The live
eval (tests/integration/test_live_intake_eval.py) checks the real model against the same cases.
"""

from __future__ import annotations

import json
import re
from datetime import date, datetime
from typing import Any

from pydantic_ai.messages import ModelMessage, ModelRequest, ModelResponse, TextPart, UserPromptPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from app.agents.notes_extraction.agent import PROMPT_MARKER

D = r"(\d{2}/\d{2}/\d{4})"
M = r"\$([\d,]+\.\d{2})"


def _d(value: str) -> str:
    return datetime.strptime(value, "%m/%d/%Y").date().isoformat()


def _m(value: str) -> str:
    return value.replace(",", "")


def _notes(messages: list[ModelMessage]) -> list[dict[str, Any]]:
    for message in messages:
        if isinstance(message, ModelRequest):
            for part in message.parts:
                content = part.content if isinstance(part, UserPromptPart) else None
                if isinstance(content, str) and PROMPT_MARKER in content:
                    body = content.split(PROMPT_MARKER, 1)[1]
                    return [json.loads(row) for row in body.splitlines() if row.strip()]
    raise AssertionError("notes not found in prompt")


def extract(notes: list[dict[str, Any]]) -> dict[str, Any]:
    f: dict[str, Any] = {
        "first_delinquency_date": None, "charge_off": None, "last_payment": None,
        "payments_after_charge_off": [], "post_charge_off_interest": None,
        "current_balance": None, "client_sol_calculation": None, "placement": None,
        "bankruptcy": None, "deceased": None, "active_military_duty": None,
        "cease_communication": None, "disputes": [], "represented_by_counsel": None,
        "returned_mail": [], "new_addresses": [], "media": None,
        "original_creditor": None, "sale": None,
    }  # fmt: skip
    charge_off_on: date | None = None
    for n in notes:
        line, text, when = n["line"], n["text"], n["date"]
        cite = {"note_lines": [line]}
        if m := re.search(rf"FIRST DELINQUENT {D}; CHARGED OFF {D} AT {M}", text):
            f["first_delinquency_date"] = {**cite, "value": _d(m[1])}
            f["charge_off"] = {**cite, "charged_off_on": _d(m[2]), "amount": _m(m[3])}
            charge_off_on = date.fromisoformat(_d(m[2]))
        if m := re.search(rf"LAST PAYMENT {D} {M}; CURRENT BALANCE {M}; POST CHARGE-OFF "
                          rf"INTEREST CLAIMED {M}", text):  # fmt: skip
            f["last_payment"] = {**cite, "paid_on": _d(m[1]), "amount": _m(m[2])}
            f["current_balance"] = {**cite, "amount": _m(m[3])}
            f["post_charge_off_interest"] = {**cite, "amount": _m(m[4])}
        if m := re.search(rf"CLIENT SOL CALC \((\w+)\): START {D} END {D}", text):
            f["client_sol_calculation"] = {
                **cite,
                "state": m[1],
                "start": _d(m[2]),
                "end": _d(m[3]),
            }
        if m := re.search(r"PLACED FOR LEGAL REVIEW; VENUE (.+) COUNTY (\w{2})", text):
            f["placement"] = {**cite, "placed_on": when, "venue_county": m[1], "venue_state": m[2]}
        if m := re.search(rf"PAYMENT RECEIVED {M}", text):
            f["payments_after_charge_off"].append({**cite, "paid_on": when, "amount": _m(m[1])})
        if m := re.search(rf"BANKRUPTCY NOTICE: CH (\d+) PETITION FILED {D}", text):
            f["bankruptcy"] = {**cite, "chapter": m[1], "filed_date": _d(m[2])}
        if m := re.search(r"DECEASED SCRUB HIT: DATE OF DEATH (\S+?);", text):
            f["deceased"] = {**cite, "date_of_death": m[1]}
        if m := re.search(rf"SCRA: .*ACTIVE DUTY AS OF {D}", text):
            f["active_military_duty"] = {**cite, "as_of": _d(m[1])}
        if "CEASE COMMUNICATION RECEIVED" in text:
            f["cease_communication"] = {**cite, "received_date": when}
        if "WRITTEN DISPUTE RECEIVED" in text:
            f["disputes"].append({**cite, "received_date": when, "status": "open"})
        if "DISPUTE VERIFIED" in text and f["disputes"]:
            last = f["disputes"][-1]
            last["status"] = "verified"
            last["note_lines"] = [*last["note_lines"], line]
        if m := re.search(r"DEBTOR REPRESENTED BY ([^,]+)", text):
            f["represented_by_counsel"] = {**cite, "attorney": m[1]}
        if "LETTER RETURNED" in text:
            f["returned_mail"].append({**cite, "value": when})
        if m := re.search(r"NEW ADDRESS FOUND (.+)$", text):
            f["new_addresses"].append({**cite, "address": m[1], "found_date": when})
        if m := re.search(r"ORIGINAL CREDITOR: ([^;]+?)(?:; ORIG ACCT ENDING (\d+))?(?:;|$)", text):
            f["original_creditor"] = {**cite, "name": m[1].strip(), "account_ending": m[2]}
        if m := re.search(rf"PURCHASED {D}", text):
            f["sale"] = {**cite, "sold_on": _d(m[1])}
        if "MEDIA ON FILE" in text:
            f["media"] = {**cite, "status": "on_file"}
        if "MEDIA NOT YET RECEIVED" in text:
            f["media"] = {**cite, "status": "not_received"}
    # Only payments after the charge-off date count.
    if charge_off_on is not None:
        f["payments_after_charge_off"] = [
            p for p in f["payments_after_charge_off"]
            if p["paid_on"] and date.fromisoformat(p["paid_on"]) > charge_off_on
        ]  # fmt: skip
    return f


KIND_FOR = {
    "first_delinquency_date": "first_delinquency", "charge_off": "charge_off",
    "last_payment": "last_payment", "post_charge_off_interest": "post_charge_off_interest",
    "current_balance": "current_balance", "client_sol_calculation": "client_sol_calculation",
    "placement": "placement", "bankruptcy": "bankruptcy", "deceased": "deceased",
    "active_military_duty": "active_military_duty", "cease_communication": "cease_communication",
    "represented_by_counsel": "represented_by_counsel", "media": "media",
    "payments_after_charge_off": "payment_after_charge_off", "disputes": "dispute",
    "returned_mail": "returned_mail", "new_addresses": "new_address",
    "original_creditor": "original_creditor", "sale": "sale",
}  # fmt: skip


def as_fact_list(facts: dict[str, Any]) -> dict[str, Any]:
    """NotesFacts-shaped dict -> the flat ExtractionOutput the model returns."""
    out = []
    for name, value in facts.items():
        for item in value if isinstance(value, list) else [value]:
            if not item:
                continue
            out.append({
                "kind": KIND_FOR[name],
                "note_lines": item["note_lines"],
                "on": item.get("value") or item.get("paid_on") or item.get("charged_off_on")
                or item.get("sold_on")
                or item.get("start") or item.get("placed_on") or item.get("filed_date")
                or item.get("as_of") or item.get("received_date") or item.get("found_date"),
                "end_date": item.get("end"),
                "amount": item.get("amount"),
                "state": item.get("state") or item.get("venue_state"),
                "status": item.get("status"),
                "text": item.get("chapter") or item.get("date_of_death") or item.get("attorney")
                or item.get("address") or item.get("venue_county") or item.get("name"),
                "account_ending": item.get("account_ending"),
            })  # fmt: skip
    return {"facts": out}


def fake_extractor_model() -> FunctionModel:
    def respond(messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        facts = as_fact_list(extract(_notes(messages)))
        return ModelResponse(parts=[TextPart(json.dumps(facts))])

    return FunctionModel(respond, model_name="fake-notes-extractor")
