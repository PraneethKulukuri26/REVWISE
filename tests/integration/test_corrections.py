"""A person corrects a misread scan. The change is recorded, and every fact follows from the new text."""

import pytest
from sqlalchemy import Engine

from apps.worker.main import run_once
from fixtures.synthetic_oem.scan import SCANNED
from packages.access import Caller
from packages.contracts.enums import Role
from packages.tools.service import ToolContext, find_affected_procedures
from tests.integration.helpers import API, FakeEmbedder, send

pytestmark = pytest.mark.integration
NAME = "PX40-service-manual-r3-scan.pdf"


class Scan:
    def __init__(self, client, work) -> None:
        self.client, self.work = client, work
        self.url = f"{API}/documents/{send(client, NAME, (SCANNED / NAME).read_bytes()).json()['id']}"
        work()

    @property
    def run(self) -> dict:
        return self.client.get(self.url).json()["latest_run"]

    def pieces(self, page: int) -> list[dict]:
        return self.client.get(f"{self.url}/pages/{page}").json()["pieces"]

    def find(self, page: int, text: str) -> int:
        return next(i for i, p in enumerate(self.pieces(page)) if text in p["text"])

    def correct(self, *changes: dict, run_id: str | None = None, client=None):
        body = {
            "run_id": run_id or self.run["id"],
            "changes": list(changes),
            "note": "Compared with the paper",
        }
        return (client or self.client).post(f"{self.url}/corrections", json=body)

    def facts(self) -> dict[str, list]:
        found: dict[str, list] = {}
        for e in self.client.get(f"{self.url}/evidence").json():
            found.setdefault(e["predicate"], []).append(e)
        return found


@pytest.fixture(scope="module")
def scan(connect, engine, storage) -> Scan:
    def work() -> None:
        while run_once(engine, storage, FakeEmbedder()):
            pass

    return Scan(connect("tn_hydraflow", Role.ENGINEER), work)


def test_one_corrected_line_changes_every_fact_that_depends_on_it(scan, connect, engine: Engine):
    first, step = scan.run, scan.find(3, "Step 3.")
    read = scan.pieces(3)[step]["text"]
    date = scan.find(1, "2026-12-20")
    done = scan.correct({"page": 3, "piece": step, "text": read.replace("PX40-1600", "PX40-1650")},
                        {"page": 1, "piece": date, "text": "2026-12-21"})  # fmt: skip
    assert done.status_code == 202
    scan.work()
    document = scan.client.get(scan.url).json()
    assert document["issued_at"] == "2026-12-21" and document["latest_run"]["id"] != first["id"]
    changed = [e for es in scan.facts().values() for e in es if e["locator"].get("corrected")]
    assert {e["predicate"] for e in changed} == {"HAS_STEP", "USES_PART"}
    assert all("PX40-1650" in e["quote"] and e["extraction_method"] == "RECOGNISED" for e in changed)
    piece = scan.pieces(3)[scan.find(3, "Step 3.")]
    assert piece["was"] == read and "PX40-1650" in piece["text"]
    codes = {f["code"] for f in document["latest_run"]["findings"]}
    assert "CORRECTED_BY_HAND" in codes and "CORRECTION_LOST" not in codes
    old = scan.client.get(f"{scan.url}/evidence", params={"run_id": first["id"]}).json()
    assert not any("PX40-1650" in e["quote"] for e in old)  # the earlier reading is untouched
    uploaded, event = scan.client.get(f"{scan.url}/history").json()
    assert uploaded["action"] == "document.uploaded" and uploaded["detail"]["filename"] == NAME
    assert event["action"] == "document.corrected" and event["detail"]["note"] == "Compared with the paper"
    assert {"page": 1, "before": "2026-12-20", "after": "2026-12-21"} in event["detail"]["changes"]

    # Reading again keeps the corrections, and correcting back removes them.
    scan.client.post(f"{scan.url}/reprocess", json={})
    scan.work()
    assert scan.client.get(scan.url).json()["issued_at"] == "2026-12-21"
    back = [{"page": 3, "piece": scan.find(3, "Step 3."), "text": read},
            {"page": 1, "piece": scan.find(1, "2026-12-21"), "text": "2026-12-20"}]  # fmt: skip
    assert scan.correct(*back).status_code == 202
    scan.work()
    assert "CORRECTED_BY_HAND" not in {f["code"] for f in scan.run["findings"]}
    assert not any("was" in p for p in scan.pieces(3))


def test_a_missing_line_can_be_added_and_a_wrong_one_removed(scan):
    last = scan.find(3, "Step 5.")
    added = scan.correct(
        {"page": 3, "piece": last, "text": "Step 6. Install IMP-310 Revision B.", "below": True}
    )
    assert added.status_code == 202, added.json()
    scan.work()
    steps = [e["object"]["step_no"] for e in scan.facts()["HAS_STEP"] if e["subject_key"] == "SP-04"]
    assert steps == [1, 2, 3, 4, 5, 6]
    assert any(
        e["object"]["part"] == "IMP-310" and e["object"]["step_no"] == 6 for e in scan.facts()["USES_PART"]
    )
    assert scan.correct({"page": 3, "piece": scan.find(3, "Step 6."), "text": ""}).status_code == 202
    scan.work()
    assert len([e for e in scan.facts()["HAS_STEP"] if e["subject_key"] == "SP-04"]) == 5


def test_what_is_refused(scan, connect):
    run, line = scan.run, {"page": 3, "piece": 2, "text": "Other"}

    def code(*changes, **options) -> str:
        response = scan.correct(*changes, **options)
        return response.json()["error"]["code"] if response.status_code != 422 else "INVALID"

    assert code(line, run_id="run_old") == "NOT_THE_LATEST"
    assert code({**line, "text": scan.pieces(3)[2]["text"]}) == "NOTHING_CHANGED"
    assert code(line, line) == "REPEATED"
    assert code({**line, "piece": 999}) == code({**line, "page": 99}) == "NOT_A_SCAN"
    assert code({**line, "below": True}) == "NO_ROOM"
    assert code({**line, "text": "a\u0007b"}) == code({**line, "text": "x" * 501}) == code() == "INVALID"
    assert code(line, client=connect("tn_hydraflow", Role.VIEWER)) == "NOT_ALLOWED"
    assert code(line, client=connect("tn_sandbox", Role.ADMIN)) == "NOT_FOUND"
    assert scan.run["id"] == run["id"]
    digital = scan.client.get(f"{API}/documents/dv_man-r2").json()["latest_run"]["id"]
    body = {"run_id": digital, "changes": [line], "note": "Not a scan"}
    refused = scan.client.post(f"{API}/documents/dv_man-r2/corrections", json=body)
    assert refused.json()["error"]["code"] == "NOT_A_SCAN"


def test_a_corrected_scan_must_be_confirmed_and_answers_say_so(scan, connect, engine: Engine):
    admin, step = connect("tn_hydraflow", Role.ADMIN), scan.find(3, "Step 1.")
    text = scan.pieces(3)[step]["text"].replace("eight", "six")
    scan.correct({"page": 3, "piece": step, "text": text})
    scan.work()
    body = {"run_id": scan.run["id"], "note": "Checked against the paper", "confirmed": []}
    assert admin.post(f"{scan.url}/publish", json=body).json()["error"]["code"] == "NOT_CONFIRMED"
    body["confirmed"] = ["details", *(e["id"] for es in scan.facts().values() for e in es)]
    assert admin.post(f"{scan.url}/publish", json=body).json()["published"]
    caller = Caller(scan.client.get(f"{API}/me").json()["id"], "tn_hydraflow", Role.ENGINEER)
    found = find_affected_procedures(ToolContext(engine, None, caller), "SEAL-204")
    assert any("A person corrected parts of it and confirmed" in w for w in found["warnings"])
