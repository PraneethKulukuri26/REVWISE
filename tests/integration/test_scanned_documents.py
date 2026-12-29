"""A scan can change an answer only after a person compared every value with it."""

import pytest
from sqlalchemy import Engine

from fixtures.synthetic_oem.scan import SCANNED
from packages.access import Caller
from packages.contracts.enums import Role
from packages.tools.service import ToolContext, find_affected_procedures
from tests.integration.helpers import API, send

pytestmark = pytest.mark.integration


def test_values_from_a_scan_count_only_after_a_person_confirmed_them(connect, work, engine: Engine):
    client, name = connect("tn_hydraflow", Role.ADMIN), "PX40-service-manual-r3-scan.pdf"
    id = send(client, name, (SCANNED / name).read_bytes()).json()["id"]
    work()
    document = client.get(f"{API}/documents/{id}").json()
    assert (document["state"], document["version_label"]) == ("REVIEW_REQUIRED", "Revision 3")
    values = [e["id"] for e in client.get(f"{API}/documents/{id}/evidence").json()]
    assert len(values) > 10

    def attempt(confirmed: list[str]):
        body = {
            "run_id": document["latest_run"]["id"],
            "note": "Compared with the scan",
            "confirmed": confirmed,
        }
        return client.post(f"{API}/documents/{id}/publish", json=body)

    for confirmed in ([], values, [*values[1:], "details"], [*values[1:], "details", "ev_other"]):
        refused = attempt(confirmed)
        assert (refused.status_code, refused.json()["error"]["code"]) == (409, "NOT_CONFIRMED")
    done = attempt([*values, "details"])
    assert "SCR-825 QUANTITY" in done.json()["conflicts_resolved"]  # the same effect as the digital file
    _, entry = client.get(f"{API}/documents/{id}/history").json()
    assert entry["detail"]["confirmed_from_scan"] == sorted(values) and entry["actor_id"].startswith("usr_")
    caller = Caller(entry["actor_id"], "tn_hydraflow", Role.ADMIN)
    found = find_affected_procedures(ToolContext(engine, None, caller), "SEAL-204")
    assert any("read from a scan. A person confirmed" in w for w in found["warnings"])
    client.post(f"{API}/documents/{id}/withdraw", json={"note": "End of test"})
