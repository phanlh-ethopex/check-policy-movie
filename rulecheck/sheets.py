"""Đọc URL cột D, ghi F/G/H bằng Google Sheets REST API v4 (Service Account)."""
from urllib.parse import quote

from . import config as C

BASE = "https://sheets.googleapis.com/v4/spreadsheets"
_sess = None


def _s():
    global _sess
    if _sess is None:
        from google.auth.transport.requests import AuthorizedSession
        from google.oauth2 import service_account
        creds = service_account.Credentials.from_service_account_file(
            C.GOOGLE_SA_JSON, scopes=["https://www.googleapis.com/auth/spreadsheets"])
        _sess = AuthorizedSession(creds)
    return _sess


def _rng(a1):
    return f"'{C.SHEET_TAB}'!{a1}"


def read_urls(rows):
    lo, hi = min(rows), max(rows)
    r = _s().get(f"{BASE}/{C.SHEET_ID}/values/{quote(_rng(f'D{lo}:D{hi}'))}")
    r.raise_for_status()
    vals = r.json().get("values", [])
    out = []
    for row in rows:
        i = row - lo
        v = vals[i][0].strip() if i < len(vals) and vals[i] else ""
        if v:
            out.append((row, v))
    return out


def write_rows(items):
    """items: [(row, general, checking, review)]"""
    if not items:
        return
    data = [{"range": _rng(f"F{r}:H{r}"), "values": [[g, c, rv]]} for r, g, c, rv in items]
    r = _s().post(f"{BASE}/{C.SHEET_ID}/values:batchUpdate",
                  json={"valueInputOption": "RAW", "data": data})
    r.raise_for_status()
