"""Match an inbound document to a case from the identifiers it shows (firm rule
`inbound.matching`, D78). Pure: the service loads the candidate cases (`CaseKey`), this decides.

Rules run in the rule's order; the first one that finds candidates decides. Exactly one case:
`matched`. None: `unmatched`. Several, or a later rule whose candidates leave out the chosen case
(identifiers that disagree): `ambiguous` - every candidate is kept, with the rules that found it,
so a person sees why (and a protective document holds every candidate, D78). A weaker rule that
also finds the same consumer's other cases does not make it ambiguous.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

SUFFIXES = {"jr", "sr", "ii", "iii", "iv", "esq"}
TITLES = {"mr", "mrs", "ms", "miss", "dr"}


def digits(text: str | None) -> str:
    return re.sub(r"\D", "", text or "")


def compact(text: str | None) -> str:
    return re.sub(r"[^0-9a-z]", "", (text or "").casefold())


def reference_keys(identifiers: list[dict[str, Any]]) -> set[str]:
    """Our reference and account number, compacted the way the `our_reference` rule compares
    them (punctuation and spaces ignored). The case pre-filter uses the same form, so a
    reference written "SYN 00002" still reaches the case "SYN-00002"."""
    keys = set()
    for ident in identifiers:
        if ident.get("kind") in ("our_reference", "account_number"):
            key = compact(str(ident.get("value") or ""))
            if key:
                keys.add(key)
    return keys


def name_parts(text: str | None) -> tuple[str, str] | None:
    """(first initial, last name), from "Jordan A. Testcase" or "TESTCASE, JORDAN"."""
    raw = (text or "").casefold()
    if "," in raw:
        last, _, first = raw.partition(",")
        raw = f"{first} {last}"
    tokens = [t for t in re.split(r"[^a-z'-]+", raw) if t and t not in SUFFIXES | TITLES]
    if len(tokens) < 2:
        return None
    return tokens[0][0], tokens[-1].replace("'", "")


def same_name(a: str | None, b: str | None) -> bool:
    pa, pb = name_parts(a), name_parts(b)
    return pa is not None and pa == pb


STREET_TYPES = (
    "street|st|avenue|ave|road|rd|drive|dr|lane|ln|court|ct|boulevard|blvd|way|plaza|square|sq"
)
STREET = re.compile(rf"(\d+)\s+((?:[a-z0-9.]+\s+)*?)({STREET_TYPES})\b\.?", re.IGNORECASE)


def address_key(text: str | None) -> tuple[str, str] | None:
    """(house number + street name, ZIP5) from an address as printed (one or more lines); the
    street type (Street / St. ...) is dropped, so "102 Example St." equals "102 EXAMPLE STREET"."""
    raw = text or ""
    zips = re.findall(r"\b(\d{5})(?:-\d{4})?\b", raw)
    street = STREET.search(raw)
    if not zips or not street:
        return None
    return f"{street.group(1)}{compact(street.group(2))}", zips[-1]


@dataclass(frozen=True)
class CaseKey:
    """What a case can be recognised by (loaded from cases, accounts, consumers, lawsuits)."""

    case_id: UUID
    case_number: str
    status: str
    court_case_numbers: tuple[str, ...] = ()
    account_numbers: tuple[str, ...] = ()  # external id, the original creditor's digits
    consumer_name: str | None = None
    addresses: tuple[str, ...] = ()  # "line1, city, ST zip"


@dataclass
class MatchResult:
    status: str  # matched | ambiguous | unmatched
    case_id: UUID | None = None
    rule: str | None = None
    candidates: list[dict[str, Any]] = field(default_factory=list)  # {case_id, case_number, rules}


def _hits(rule: str, ids: list[dict[str, Any]], keys: list[CaseKey], n: int) -> set[UUID]:
    of = lambda kind: [i["value"] for i in ids if i["kind"] == kind]  # noqa: E731
    found: set[UUID] = set()
    for key in keys:
        if rule == "court_case_number":
            wanted = {compact(v) for v in of("court_case_number")} - {""}
            if wanted & {compact(c) for c in key.court_case_numbers}:
                found.add(key.case_id)
        elif rule == "our_reference":
            wanted = {compact(v) for v in of("our_reference") + of("account_number")} - {""}
            if compact(key.case_number) in wanted:
                found.add(key.case_id)
        elif rule == "account_number_full":
            wanted = {digits(v) for v in of("account_number")} - {""}
            if wanted & {digits(a) for a in key.account_numbers if len(digits(a)) > n}:
                found.add(key.case_id)
        elif rule == "account_digits_and_name":
            tails = {digits(v)[-n:] for v in of("account_number") if len(digits(v)) >= n}
            if tails & {digits(a)[-n:] for a in key.account_numbers if len(digits(a)) >= n} and any(
                same_name(v, key.consumer_name) for v in of("name")
            ):
                found.add(key.case_id)
        elif rule == "name_and_address":
            wanted = {address_key(v) for v in of("address")} - {None}
            if any(same_name(v, key.consumer_name) for v in of("name")) and wanted & {
                address_key(a) for a in key.addresses
            }:
                found.add(key.case_id)
        else:
            raise ValueError(f"unknown matching rule {rule!r}")
    return found


def match_case(
    identifiers: list[dict[str, Any]], keys: list[CaseKey], params: dict[str, Any]
) -> MatchResult:
    order = list(params.get("order") or [])
    n = int(params.get("account_digits") or 4)
    by_rule = [(rule, _hits(rule, identifiers, keys, n)) for rule in order]
    numbers = {k.case_id: k.case_number for k in keys}
    rules_of: dict[UUID, list[str]] = {}
    for rule, found in by_rule:
        for case_id in found:
            rules_of.setdefault(case_id, []).append(rule)
    candidates = [
        {"case_id": str(c), "case_number": numbers[c], "rules": rules}
        for c, rules in sorted(rules_of.items(), key=lambda kv: numbers[kv[0]])
    ]
    deciding = next(((rule, found) for rule, found in by_rule if found), None)
    if deciding is None:
        return MatchResult("unmatched")
    rule, found = deciding
    if len(found) != 1:
        return MatchResult("ambiguous", None, rule, candidates)  # several cases
    chosen = next(iter(found))
    # A later (weaker) rule disagrees only when it points AWAY from the chosen case - one that
    # also finds the same consumer's other cases (name + address) does not.
    if any(hits and chosen not in hits for _, hits in by_rule):
        return MatchResult("ambiguous", None, rule, candidates)
    matched = [c for c in candidates if c["case_id"] == str(chosen)]
    return MatchResult("matched", chosen, rule, matched)
