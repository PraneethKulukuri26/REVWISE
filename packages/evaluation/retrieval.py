"""Measure search against the gold cases.

    uv run python -m packages.evaluation.retrieval

Recall@5 follows the project report: at least one gold evidence item appears in the first five results.
"""

from collections import defaultdict

import yaml
from sqlalchemy import create_engine

from packages.config import database_url, model_dir
from packages.contracts.evaluation import GOLD_PATH, GoldCase, load_gold_set
from packages.domain.db import tenant_session
from packages.retrieval.embedding import Embedder, LocalEmbedder
from packages.retrieval.search import ALL_CHANNELS, search

EVERYDAY_PATH = GOLD_PATH.with_name("search_everyday_v1.yaml")
SETTINGS = {
    "identifiers and words": ("identifier", "words"),
    "meaning only": ("meaning",),
    "all combined": ALL_CHANNELS,
}


def found(session, embedder: Embedder, case: GoldCase, channels, top_k: int) -> set[str]:
    result = search(
        session, "tn_hydraflow", case.question, case.as_of_date, embedder, top_k=top_k, channels=channels
    )
    return {e for hit in result.hits for e in hit.evidence_ids} & set(case.gold_evidence_ids)


def main() -> None:
    embedder = LocalEmbedder(model_dir())
    gold = load_gold_set()
    cases = [c for c in gold.cases if c.gold_evidence_ids]
    print(
        f"{gold.dataset_version}, {gold.corpus_version}, {embedder.name}, {len(cases)} cases with evidence\n"
    )
    with tenant_session(create_engine(database_url()), "tn_hydraflow") as session:
        for name, channels in SETTINGS.items():
            any5, all10, missed = defaultdict(list), [], []
            for case in cases:
                hit = bool(found(session, embedder, case, channels, 5))
                any5[case.family].append(hit)
                all10.append(found(session, embedder, case, channels, 10) == set(case.gold_evidence_ids))
                if not hit:
                    missed.append(case.id)
            total = [h for hits in any5.values() for h in hits]
            print(
                f"{name}: recall@5 {sum(total)}/{len(total)}, all evidence in ten {sum(all10)}/{len(all10)}"
            )
            print("   " + ", ".join(f"{family} {sum(h)}/{len(h)}" for family, h in any5.items()))
            print(f"   missed: {', '.join(missed) or 'none'}")

        everyday = yaml.safe_load(EVERYDAY_PATH.read_text(encoding="utf-8"))
        print(f"\n{everyday['dataset_version']}: questions in everyday words, not used for tuning")
        for name, channels in SETTINGS.items():
            missed = []
            for case in everyday["cases"]:
                hits = search(
                    session,
                    "tn_hydraflow",
                    case["question"],
                    everyday["as_of_date"],
                    embedder,
                    channels=channels,
                ).hits
                if not any(case["expected"] in hit.quote for hit in hits):
                    missed.append(case["question"])
            total = len(everyday["cases"])
            print(f"{name}: recall@5 {total - len(missed)}/{total}; missed: {'; '.join(missed) or 'none'}")


if __name__ == "__main__":
    main()
