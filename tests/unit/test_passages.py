"""Names are read the way people write them, without inventing any."""

import pytest

from packages.retrieval.passages import identifiers


@pytest.mark.parametrize(
    ("text", "names"),
    [
        ("Fit SEAL-204 Revision B.", {"SEAL-204", "SEAL-204 REVISION B"}),
        ("seal-204 revision c on px40-1642", {"SEAL-204", "SEAL-204 REVISION C", "PX40-1642"}),
        (
            "COUP-115 Revision 02, then COUP-115 Revision A1",
            {"COUP-115", "COUP-115 REVISION 02", "COUP-115 REVISION A1"},
        ),
        ("Which IMP-310 revision fits? The FLT-090 revision conflict is open.", {"IMP-310", "FLT-090"}),
        ("The SEAL-204 revision is disputed; SEAL-204 revision of 2026", {"SEAL-204"}),
        ("ECN-0241 and SP-04", {"ECN-0241", "SP-04"}),
        ("SEAL-20 and XSEAL-204", set()),
    ],
)
def test_identifiers(text, names):
    assert set(identifiers(text)) == names
