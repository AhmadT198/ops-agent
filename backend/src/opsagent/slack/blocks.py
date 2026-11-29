"""Block Kit for proposal cards: the same Approve / Edit / Reject as the web view."""

from __future__ import annotations

from typing import Any

KIND = {"stakeholder_update": "Client update", "followup_email": "Follow-up", "task_note": "Task note"}


def _quote(text: str, limit: int = 2800) -> str:
    text = text if len(text) <= limit else text[:limit] + "…"
    return "\n".join("> " + line if line else ">" for line in text.splitlines())


def card_ref(p: dict[str, Any]) -> str:
    """What a button carries: the draft and the version shown on the card."""
    return f"{p['id']}|{p['version']}"


def parse_ref(ref: str) -> tuple[str, int]:
    """Cards posted before versions existed always showed version 1."""
    pid, _, version = ref.partition("|")
    return pid, int(version or 1)


def proposal_card(p: dict[str, Any], status_line: str | None = None) -> list[dict[str, Any]]:
    ref = card_ref(p)
    to = p["to_name"] or "Ops lead (internal note)"
    email = f" · {p['to_email']}" if p.get("to_email") else ""
    edited = f"  ·  _edited v{p['version']}_" if p["version"] > 1 else ""
    blocks: list[dict[str, Any]] = [
        {"type": "section", "text": {"type": "mrkdwn",
            "text": f"*{KIND[p['kind']]}* → *{to}*{email}{edited}\n*{p['subject']}*"}},
        {"type": "context", "elements": [{"type": "mrkdwn",
            "text": f":bulb: *Why:* {p['reason']}  ·  tasks {', '.join(p['task_ids'])}"}]},
        {"type": "section", "text": {"type": "mrkdwn", "text": _quote(p["body_current"])}},
    ]
    if status_line:
        blocks.append({"type": "context", "elements": [{"type": "mrkdwn", "text": status_line}]})
    else:
        blocks.append({"type": "actions", "block_id": f"act:{p['id']}", "elements": [
            {"type": "button", "action_id": "approve", "style": "primary", "value": ref,
             "text": {"type": "plain_text", "text": "Approve"}},
            {"type": "button", "action_id": "edit", "value": ref, "text": {"type": "plain_text", "text": "Edit"}},
            {"type": "button", "action_id": "reject", "value": ref, "style": "danger",
             "text": {"type": "plain_text", "text": "Reject"}},
        ]})
    blocks.append({"type": "divider"})
    return blocks


def edit_modal(p: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "modal", "callback_id": "edit_submit", "private_metadata": card_ref(p),
        "title": {"type": "plain_text", "text": "Edit draft"},
        "submit": {"type": "plain_text", "text": "Save & approve"},
        "close": {"type": "plain_text", "text": "Cancel"},
        "blocks": [
            {"type": "context", "elements": [{"type": "mrkdwn", "text": f"To *{p['to_name'] or 'ops lead'}* · {p['subject']}"}]},
            {"type": "input", "block_id": "body", "label": {"type": "plain_text", "text": "Message"},
             "element": {"type": "plain_text_input", "action_id": "v", "multiline": True, "initial_value": p["body_current"],
                         "max_length": 3000}},
        ],
    }


def reject_modal(p: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "modal", "callback_id": "reject_submit", "private_metadata": card_ref(p),
        "title": {"type": "plain_text", "text": "Reject draft"},
        "submit": {"type": "plain_text", "text": "Reject"},
        "close": {"type": "plain_text", "text": "Cancel"},
        "blocks": [
            {"type": "input", "block_id": "reason", "optional": True,
             "label": {"type": "plain_text", "text": "Why? The agent learns from this on the next run."},
             "element": {"type": "plain_text_input", "action_id": "v", "multiline": True, "max_length": 500}},
        ],
    }


def diff_text(before: str, after: str) -> str:
    """Slack has no tracked changes, so show word-level changes as ~strike~ and *bold*."""
    import difflib

    a, b = before.split(), after.split()
    out: list[str] = []
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(a=a, b=b).get_opcodes():
        if op == "equal":
            out.append(" ".join(a[i1:i2]))
        if op in ("delete", "replace"):
            out.append("~" + " ".join(a[i1:i2]) + "~")
        if op in ("insert", "replace"):
            out.append("*" + " ".join(b[j1:j2]) + "*")
    return " ".join(out)[:2900]
