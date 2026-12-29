"""Compare the claims of two runs over the same file."""

from collections.abc import Iterable
from typing import Any

from packages.domain.models import EvidenceClaim

# The parts of a claim's value that say which fact it is, rather than what the fact says.
_IDENTIFYING = {
    "HAS_REVISION": ["revision"],
    "BOM_LISTS_REVISION": ["parent_part", "item_ref"],
    "HAS_STEP": ["step_no"],
    "USES_PART": ["step_no", "part"],
    "EXCLUDES_SERIALS": ["serial_from"],
}


def _keyed(claims: Iterable[EvidenceClaim]) -> dict[str, dict[str, Any]]:
    result: dict[str, dict[str, Any]] = {}
    for claim in sorted(claims, key=lambda c: sorted((k, str(v)) for k, v in c.object.items())):
        which = [str(claim.object.get(name)) for name in _IDENTIFYING.get(claim.predicate, [])]
        base = key = " / ".join([claim.subject_key, claim.predicate, *which])
        repeat = 1
        while key in result:
            repeat += 1
            key = f"{base} #{repeat}"
        result[key] = claim.object
    return result


def compare_claims(before: Iterable[EvidenceClaim], after: Iterable[EvidenceClaim]) -> dict[str, Any]:
    old, new = _keyed(before), _keyed(after)
    return {
        "added": sorted(new.keys() - old.keys()),
        "removed": sorted(old.keys() - new.keys()),
        "changed": [
            {"claim": key, "before": old[key], "after": new[key]}
            for key in sorted(old.keys() & new.keys())
            if old[key] != new[key]
        ],
    }
