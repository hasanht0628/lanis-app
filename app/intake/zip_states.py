"""ZIP -> state validation using the 3-digit ZIP prefix (USPS sectional centre).

Built from the bundled `zipcodes` dataset. The prefix is used rather than the full ZIP so a ZIP
that is not in the dataset (e.g. newly issued, or synthetic test data) still validates by region.
"""

from __future__ import annotations

from collections import defaultdict
from functools import cache

import zipcodes


@cache
def _prefix_states() -> dict[str, frozenset[str]]:
    states: dict[str, set[str]] = defaultdict(set)
    for entry in zipcodes.list_all():
        states[entry["zip_code"][:3]].add(entry["state"])
    return {prefix: frozenset(s) for prefix, s in states.items()}


def states_for_zip(zip_code: str) -> frozenset[str]:
    """States whose ZIPs share this ZIP's 3-digit prefix; empty if unknown."""
    if len(zip_code) < 3:
        return frozenset()
    return _prefix_states().get(zip_code[:3], frozenset())
