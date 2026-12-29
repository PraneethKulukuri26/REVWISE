"""Measure how well scanned pages are read, by scanning the sample PDFs and comparing with the originals.

uv run python -m packages.evaluation.scans
"""

from concurrent.futures import ProcessPoolExecutor
from itertools import product

from fixtures.synthetic_oem import build_documents as build
from fixtures.synthetic_oem.scan import scan
from packages.extraction.extractors import extract
from packages.extraction.model import Extraction
from packages.extraction.parsers import parse

QUALITIES = {
    "good, 300 dpi, straight": {"dpi": 300, "quality": 85, "grain": 3},
    "ordinary, 200 dpi, tilted 1 degree": {"dpi": 200, "tilt": 1.0},
    "poor, 150 dpi, tilted 2 degrees, grainy": {"dpi": 150, "tilt": -2.0, "quality": 35, "grain": 14},
    "bad, 100 dpi": {"dpi": 100, "tilt": 1.0, "quality": 30, "grain": 14},
}


def facts(result: Extraction) -> dict[tuple, float]:
    return {
        (c.page, c.subject_key, c.predicate, repr(sorted(c.object.items()))): c.confidence
        for c in result.claims
    }


def measure(job: tuple[str, str]) -> tuple[str, int, int, int, int, bool]:
    quality, path = job
    with open(path, "rb") as file:
        data = file.read()
    expected = facts(extract("a.pdf", parse("a.pdf", data)[0]))
    pages, findings = parse("a.pdf", scan(data, **QUALITIES[quality]))
    result = extract("a.pdf", pages)
    found = facts(result)
    wrong = found.keys() - expected.keys()
    other = {f.code for f in findings + result.findings if f.severity == "REVIEW"} - {"READ_FROM_SCAN"}
    missing = expected.keys() - found.keys()
    return (quality, len(expected.keys() & found.keys()), len(expected), len(wrong),
            sum(found[w] >= 0.5 for w in wrong), bool(missing) and not other)  # fmt: skip


def main() -> None:
    files = [str(p) for folder in (build.OUT, build.CORRECTED) for p in sorted(folder.glob("*.pdf"))]
    with ProcessPoolExecutor(3) as pool:
        results = list(pool.map(measure, product(QUALITIES, files)))
    print("| Scan | Facts read correctly | Wrong values | Not marked as disputed | Files with a silent gap |")
    print("|---|---|---|---|---|")
    for quality in QUALITIES:
        own = [r for r in results if r[0] == quality]
        right, total, wrong, quiet, gaps = (sum(r[i] for r in own) for i in range(1, 6))
        print(f"| {quality[0].upper()}{quality[1:]} | {right} of {total} | {wrong} | {quiet} | {gaps} |")


if __name__ == "__main__":
    main()
