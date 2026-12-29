"""One Slack channel, reached through an incoming webhook that the operator sets up.

`message` words the draft and `post` hands an already stored draft to Slack. Only the API calls `post`, after
an administrator has seen the text and asked for it. The agent and the MCP server have no way to reach it.
"""

import re
from collections.abc import Iterable
from datetime import datetime
from typing import Any

import httpx2 as httpx

from packages.contracts.enums import DeliveryState as State

# Slack's own hosts only, so that a wrong setting cannot send internal text somewhere else.
_WEBHOOK = re.compile(r"https://hooks\.slack(-gov)?\.com/(services|workflows|triggers)/[\w/-]+")
FOOTER = "Sent by REVWISE after a person approved it. Fictional demo data, not a repair instruction."


def usable(url: str | None) -> bool:
    return bool(url and _WEBHOOK.fullmatch(url))


def message(
    question: str,
    decision: str,
    decided_at: datetime,
    conflicts: Iterable[dict[str, Any]],
    affected: Iterable[dict[str, Any]],
    link: str | None = None,
) -> dict[str, Any]:
    conflicts, affected = list(conflicts), list(affected)
    parts = list(dict.fromkeys([c["part_number"] for c in conflicts] + [a["part_number"] for a in affected]))
    title = "Engineering decision" + (f": {', '.join(parts[:3])}" if parts else "")
    blocks: list[dict[str, Any]] = [
        {"type": "header", "text": {"type": "plain_text", "text": _short(title, 150)}},
        _section("Question", _safe(question)),
        _section(f"Decision of {decided_at:%d %b %Y}", _safe(decision)),
    ]
    said = [
        f"• {_safe(c['part_number'])}, {_safe(c['about'].replace('_', ' ').lower())}: "
        + "; ".join(f"{_safe(s['document'])} says {_safe(s['says'])}" for s in c["statements"])
        for c in conflicts
    ]
    if said:
        blocks.append(_section("What the documents disagree about", "\n".join(said)))
    used = []
    for part in affected:
        steps = [
            f"{p['procedure']}"
            + (f" step {', '.join(str(s['step']) for s in p['steps'])}" if p["steps"] else "")
            for p in part["procedures"]
        ]
        places = [*steps, *dict.fromkeys(x["document"] for x in part["listed_in"])]
        if places:
            used.append(f"• {_safe(part['part_number'])}: {_safe('; '.join(places))}")
    if used:
        blocks.append(_section("Where it is used", "\n".join(used)))
    if link:
        blocks.append({"type": "section", "text": {"type": "mrkdwn", "text": f"<{link}|Open the review>"}})
    blocks.append({"type": "context", "elements": [{"type": "plain_text", "text": FOOTER}]})
    return {"text": _safe(_short(f"{title}. {decision}", 500)), "blocks": blocks}


def post(url: str | None, payload: dict[str, Any], client: httpx.Client) -> tuple[State, str]:
    """Returns what happened and a reason to show. The address is a secret and never part of it."""
    if not usable(url):
        return State.FAILED, "SLACK_WEBHOOK_URL is not a Slack webhook address."
    with client as http:
        try:
            reply = http.post(url, json=payload)
        except (httpx.ConnectError, httpx.ConnectTimeout):
            return State.FAILED, "Slack could not be reached."
        except httpx.HTTPError:
            return State.UNKNOWN, "Slack did not answer in time."
    if reply.status_code == 200:
        return State.SENT, ""
    if reply.status_code < 500:
        code = reply.text if re.fullmatch(r"[a-z_]{1,40}", reply.text) else "no reason given"
        return State.FAILED, f"Slack refused the message ({reply.status_code}, {code})."
    return State.UNKNOWN, f"Slack had a problem of its own ({reply.status_code})."


def _section(title: str, text: str) -> dict[str, Any]:
    return {"type": "section", "text": {"type": "mrkdwn", "text": _short(f"*{title}*\n{text}", 2900)}}


def _safe(text: str) -> str:
    """Slack reads <...> as links and calls such as <!channel>. Text from documents must not trigger them."""
    return str(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _short(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"
