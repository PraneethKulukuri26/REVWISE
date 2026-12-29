"""What a Slack message says, and what happens when Slack does not take it. No test reaches Slack."""

from datetime import UTC, datetime

import httpx2 as httpx
import pytest

from packages.contracts.enums import DeliveryState as State
from packages.integrations import slack

URL = "https://hooks.slack.com/services/T000/B000/test"
CONFLICT = {
    "part_number": "SEAL-204",
    "about": "REVISION",
    "statements": [{"document": "ECN-0241", "says": "do not fit B"}, {"document": "Manual", "says": "fit B"}],
}
USED = {
    "part_number": "SEAL-204",
    "procedures": [{"procedure": "SP-04", "steps": [{"step": 3}]}, {"procedure": "SP-05", "steps": []}],
    "listed_in": [{"document": "Catalog, Revision 4"}, {"document": "Catalog, Revision 4"}],
}


def words(question="Is it <!channel> valid?", decision="Fit C & tell <@U1>", **changes) -> str:
    values = {"conflicts": [CONFLICT], "affected": [USED], "link": None} | changes
    made = slack.message(question, decision, datetime(2026, 12, 29, tzinfo=UTC), **values)
    texts = [b["text"]["text"] for b in made["blocks"] if "text" in b]
    return "\n".join([made["text"], *texts])


def test_the_message_says_what_was_decided_and_what_it_touches():
    text = words(link="https://revwise.test/reviews#rc_1")
    for expected in ("Engineering decision: SEAL-204", "Decision of 29 Dec 2026", "Manual says fit B",
                     "SP-04 step 3; SP-05; Catalog, Revision 4",
                     "<https://revwise.test/reviews#rc_1|"):  # fmt: skip
        assert expected in text
    assert text.count("Catalog, Revision 4") == 1


def test_text_cannot_alert_a_channel_or_a_person():
    text = words()
    assert "<!" not in text and "<@" not in text and "&lt;!channel&gt;" in text and "C &amp; tell" in text


def test_long_texts_stay_within_what_slack_accepts():
    made = slack.message("q" * 9000, "d" * 9000, datetime.now(UTC), [CONFLICT] * 200, [USED] * 200)
    assert all(len(b["text"]["text"]) <= 3000 for b in made["blocks"] if "text" in b)
    assert len(made["blocks"][0]["text"]["text"]) <= 150 and len(made["blocks"]) <= 50


def send(answer, url=URL):
    seen = []

    def handle(request):
        seen.append(request)
        if isinstance(answer, Exception):
            raise answer
        return answer

    result = slack.post(url, {"text": "x"}, httpx.Client(transport=httpx.MockTransport(handle)))
    return *result, seen


@pytest.mark.parametrize(
    ("answer", "state"),
    [
        (httpx.Response(200, text="ok"), State.SENT),
        (httpx.Response(404, text="no_service"), State.FAILED),
        (httpx.Response(302, headers={"location": "https://elsewhere.test"}), State.FAILED),
        (httpx.ConnectError("refused"), State.FAILED),
        (httpx.ReadTimeout("slow"), State.UNKNOWN),
        (httpx.Response(500, text="rollup_error"), State.UNKNOWN),
    ],
)
def test_only_a_clear_answer_counts(answer, state):
    outcome, error, seen = send(answer)
    assert outcome == state and len(seen) == 1
    assert "hooks.slack.com" not in error and "T000" not in error


@pytest.mark.parametrize(
    "url",
    [None, "", "http://hooks.slack.com/services/T/B/x", "https://hooks.slack.com.evil.test/services/T/B/x",
     "https://evil.test/services/T/B/x", "https://hooks.slack.com@evil.test/services/x"],
)  # fmt: skip
def test_nothing_goes_to_any_other_address(url):
    outcome, _, seen = send(httpx.Response(200), url)
    assert outcome == State.FAILED and seen == [] and not slack.usable(url)
