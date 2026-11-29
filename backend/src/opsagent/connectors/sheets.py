"""Google Sheets tracker reader (read-only). Row 1 is the header."""

from __future__ import annotations

import re
from typing import Any

import httpx

from opsagent.config import get_settings
from opsagent.models import TrackerRow

API = "https://sheets.googleapis.com/v4/spreadsheets"


def sheet_id_from_url(url_or_id: str) -> str:
    m = re.search(r"/spreadsheets/d/([a-zA-Z0-9-_]+)", url_or_id)
    return m.group(1) if m else url_or_id.strip()


def rows_from_values(values: list[list[str]]) -> list[TrackerRow]:
    if not values:
        return []
    header = [h.strip() for h in values[0]]
    out = []
    for i, raw in enumerate(values[1:], start=2):
        cells = {h: (raw[j] if j < len(raw) else "") for j, h in enumerate(header) if h}
        if any(v.strip() for v in cells.values()):
            out.append(TrackerRow(row=i, cells=cells))
    return out


ALL_ROWS = "A:AZ"  # no row limit: anything past a fixed last row would be silently ignored


def read_rows(ws: dict[str, Any], range_: str = ALL_ROWS) -> list[TrackerRow]:
    """Read the workspace's tracker with the ops lead's OAuth token."""
    from opsagent.connectors import google

    sid = ws.get("sheet_id")
    if not sid:
        raise RuntimeError("No tracker sheet configured: set it in /admin")
    with google.client(ws) as c:
        r = c.get(f"{API}/{sid}/values/{range_}")
        r.raise_for_status()
        return rows_from_values(r.json().get("values", []))


def read_public(sheet_id: str, range_: str = ALL_ROWS) -> list[TrackerRow]:
    """Read a link-shared sheet with an API key (the public sample sheet)."""
    r = httpx.get(f"{API}/{sheet_id}/values/{range_}", params={"key": get_settings().google_sheets_api_key}, timeout=20)
    r.raise_for_status()
    return rows_from_values(r.json().get("values", []))
