"""Revision history from recorded supersession links. Revision codes are never compared or sorted."""

from dataclasses import dataclass
from datetime import date

from packages.contracts.enums import LifecycleStatus
from packages.rules.facts import Part, Revision


@dataclass(frozen=True)
class RevisionHistory:
    chains: tuple[tuple[str, ...], ...]  # each oldest first; unlinked revisions form their own chain
    problems: tuple[str, ...]  # branches or loops; when present, chains is empty
    evidence_ids: tuple[str, ...]


def revision_history(part: Part) -> RevisionHistory:
    links = {(s.previous, s.new) for s in part.supersessions}
    evidence = tuple(
        dict.fromkeys([r.evidence_id for r in part.revisions] + [s.evidence_id for s in part.supersessions])
    )
    codes = [r.code for r in part.revisions]
    after = {c: sorted(new for old, new in links if old == c) for c in codes}
    before = {c: sorted(old for old, new in links if new == c) for c in codes}

    problems = [f"{c} is replaced by {' and '.join(n)}" for c, n in after.items() if len(n) > 1]
    problems += [f"{c} replaces {' and '.join(o)}" for c, o in before.items() if len(o) > 1]
    problems += [
        f"a link names unrecorded revision {c}"
        for c in sorted({c for pair in links for c in pair} - set(codes))
    ]
    if not problems:
        chains = []
        for start in (c for c in codes if not before[c]):
            chain = [start]
            while after[chain[-1]]:
                chain.append(after[chain[-1]][0])
            chains.append(tuple(chain))
        looped = sorted(set(codes) - {c for chain in chains for c in chain})
        if not looped:
            return RevisionHistory(tuple(chains), (), evidence)
        problems.append(f"revisions {', '.join(looped)} replace each other in a loop")
    return RevisionHistory((), tuple(problems), evidence)


def why_unusable(revision: Revision, as_of: date) -> str | None:
    """Why a revision may not be fitted on a date according to its lifecycle, or None."""
    if revision.lifecycle is LifecycleStatus.IN_REVIEW:
        return "is still in review"
    if revision.valid_from and as_of < revision.valid_from:
        return f"is not valid until {revision.valid_from}"
    if revision.valid_to and as_of >= revision.valid_to:
        return f"was withdrawn on {revision.valid_to}"
    if revision.lifecycle is LifecycleStatus.OBSOLETE and not revision.valid_to:
        return "is obsolete"
    return None
