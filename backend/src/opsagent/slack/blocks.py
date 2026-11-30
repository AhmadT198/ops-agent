"""Block Kit for proposal cards: the same Approve / Edit / Reject as the web view."""

from __future__ import annotations

from typing import Any

KIND = {"stakeholder_update": "Client update", "followup_email": "Follow-up", "task_note": "Task note"}


def esc(text: str) -> str:
    """Slack's three control characters. Unescaped, a draft could contain links and mentions that
    show as something other than what will be sent."""
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


BLOCK_LIMIT = 2900  # Slack rejects a section over 3000 characters


def _quoted_sections(text: str) -> list[dict[str, Any]]:
    """The whole body, over as many blocks as it needs: nobody can approve text the card cut off."""
    lines: list[str] = []
    for line in text.splitlines():
        while len(esc(line)) > 1000:
            lines.append("> " + esc(line[:180]))
            line = line[180:]
        lines.append("> " + esc(line) if line else ">")
    out, cur = [], ""
    for line in lines or [">"]:
        if cur and len(cur) + len(line) + 1 > BLOCK_LIMIT:
            out.append(cur)
            cur = ""
        cur = f"{cur}\n{line}" if cur else line
    return [{"type": "section", "text": {"type": "mrkdwn", "text": t}} for t in [*out, cur]]


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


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
    email = f" · {esc(p['to_email'])}" if p.get("to_email") else ""
    edited = f"  ·  _edited v{p['version']}_" if p["version"] > 1 and p["body_current"] != p.get("body_original") else ""
    blocks: list[dict[str, Any]] = [
        {"type": "section", "text": {"type": "mrkdwn",
            "text": f"*{KIND[p['kind']]}* → *{esc(to)}*{email}{edited}\n*{esc(p['subject'])}*"}},
        {"type": "context", "elements": [{"type": "mrkdwn",
            "text": _clip(f":bulb: *Why:* {esc(_clip(p['reason'], 1500))}" + (f"  ·  tasks {esc(', '.join(p['task_ids']))}" if p["task_ids"] else ""), BLOCK_LIMIT)}]},
        *_quoted_sections(p["body_current"]),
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


MODAL_LIMIT = 3000  # the longest text a Slack input accepts


def edit_modal(p: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "modal", "callback_id": "edit_submit", "private_metadata": card_ref(p),
        "title": {"type": "plain_text", "text": "Edit draft"},
        "submit": {"type": "plain_text", "text": "Save & approve"},
        "close": {"type": "plain_text", "text": "Cancel"},
        "blocks": [
            {"type": "context", "elements": [{"type": "mrkdwn", "text": f"To *{esc(p['to_name'] or 'ops lead')}* · {esc(p['subject'])}"}]},
            {"type": "input", "block_id": "body", "label": {"type": "plain_text", "text": "Message"},
             "element": {"type": "plain_text_input", "action_id": "v", "multiline": True, "initial_value": p["body_current"],
                         "max_length": MODAL_LIMIT}},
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

    a, b = esc(before).split(), esc(after).split()
    out: list[str] = []
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(a=a, b=b).get_opcodes():
        if op == "equal":
            out.append(" ".join(a[i1:i2]))
        if op in ("delete", "replace"):
            out.append("~" + " ".join(a[i1:i2]) + "~")
        if op in ("insert", "replace"):
            out.append("*" + " ".join(b[j1:j2]) + "*")
    return " ".join(out)[:2900]
