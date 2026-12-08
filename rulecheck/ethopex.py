"""Kết nối hệ thống Ethopex.

  fetch: lấy phim đang chạy campaign theo policy (mặc định not_yet) -> CSV input (row=content_id)
  push : đẩy kết quả lên  POST {MULTI_API}/api/v2/movie/policy-reviews/bulk
         body {"items":[{"title","policy_rate","description","reason","score_note"}]} (<=100/lần)
         Backend tìm phim theo TITLE KHỚP CHÍNH XÁC (contents.title, phim gốc) -> phải dùng title
         từ API campaign, không dùng title của nền tảng (YouTube hay đổi title SEO).

Ánh xạ cột G -> policy_rate:
  có "Sexual"                          -> risk
  chỉ "dangerous violent, offensive"   -> medium
  NO_SIGNAL                            -> safe
  NEED_REVIEW / lỗi / chưa có kết quả  -> KHÔNG đẩy (để người xem)
"""
import csv
import json
import logging

import requests

from . import config as C

log = logging.getLogger("ethopex")
BULK_MAX = 50  # mỗi lần gửi tối đa 50 phim (100 từng bị 504)


def _headers():
    if not C.ETHOPEX_TOKEN:
        raise RuntimeError("Chưa có ETHOPEX_TOKEN trong .env")
    return {"Authorization": f"Bearer {C.ETHOPEX_TOKEN}", "Content-Type": "application/json"}


def fetch_movies(policy="not_yet", limit=10, page_size=50):
    out, page = [], 1
    while len(out) < limit:
        r = requests.get(f"{C.ETHOPEX_API}/api/v1/campaigns/movie-running",
                         params={"page": page, "policy": policy, "page_size": page_size},
                         headers=_headers(), timeout=60)
        r.raise_for_status()
        body = r.json()
        data = body.get("data") or []
        for d in data:
            if d.get("policy") == policy and d.get("redirect_url") and d.get("title"):
                out.append({"row": d["content_id"], "url": d["redirect_url"],
                            "title": d["title"], "locale": d.get("locale", "")})
        meta = body.get("meta") or {}
        if not data or page >= (meta.get("total_pages") or page):
            break
        page += 1
    return out[:limit]


def write_input(movies, path):
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["row", "url", "free", "title", "locale"])
        for m in movies:
            w.writerow([m["row"], m["url"], "", m["title"], m["locale"]])


def policy_rate(checking):
    c = (checking or "").strip()
    if "Sexual" in c:
        return "risk"
    if c == "dangerous violent, offensive":
        return "medium"
    if c == "NO_SIGNAL":
        return "safe"
    return None  # NEED_REVIEW / rỗng -> không đẩy


def build_items(input_csv, store):
    """-> (items, skipped). Title lấy từ cột title của CSV input (title của hệ thống)."""
    with open(input_csv, encoding="utf-8-sig", newline="") as f:
        rows = [r for r in csv.DictReader(f) if r.get("row")]
    done = {r[0]: r for r in store.export_rows({int(x["row"]) for x in rows})}
    items, skipped = [], []
    for r in rows:
        row = int(r["row"])
        title = (r.get("title") or "").strip()
        res = done.get(row)
        if not title:
            skipped.append((row, "thiếu title trong CSV"))
            continue
        if res and res[7] and res[7].startswith("DeadLinkError"):
            # quy tắc: link chết / private / phim bị gỡ -> tính là risk
            why = res[7].split(":", 1)[1].strip()
            items.append({"title": title, "policy_rate": "risk",
                          "description": f"[Link phim không truy cập được: {why}]",
                          "reason": "rulecheck AI: link không truy cập được -> risk",
                          "score_note": f"content_id {row}; {res[1]}"})
            continue
        if not res or res[7]:  # chưa có kết quả hoặc lỗi
            skipped.append((row, f"chưa có kết quả ({res[7] if res else 'chưa chạy'})"))
            continue
        _, url, general, checking, review, n_eps, usage, _ = res
        rate = policy_rate(checking)
        if rate is None:
            skipped.append((row, f"{checking}: cần người xem lại"))
            continue
        items.append({
            "title": title,
            "policy_rate": rate,
            "description": review,
            "reason": f"rulecheck AI: {checking}",
            "score_note": f"content_id {row}; đã soi {n_eps} tập; {url}",
        })
    return _dedupe_titles(items), skipped


_SEVERITY = {"safe": 0, "medium": 1, "risk": 2}


def _dedupe_titles(items):
    """Backend ghi review cho MỌI phim gốc trùng title -> mỗi title chỉ gửi 1 lần,
    lấy mức nghiêm trọng nhất (risk > medium > safe), ghi chú các content_id đã gộp."""
    by = {}
    for it in items:
        by.setdefault(it["title"], []).append(it)
    out = []
    for title, group in by.items():
        best = max(group, key=lambda x: _SEVERITY[x["policy_rate"]])
        if len(group) > 1:
            best = dict(best)
            rates = ", ".join(f'{g["score_note"].split(";")[0]} = {g["policy_rate"]}' for g in group)
            best["score_note"] += f" | gộp {len(group)} phim trùng title, lấy mức cao nhất ({rates})"
            log.warning("Title trùng '%s': %s -> gửi %s", title, rates, best["policy_rate"])
        out.append(best)
    return out


def push(items):
    """Gửi theo lô <=BULK_MAX (50). -> (ok, failed) gộp từ phản hồi của backend."""
    ok, failed = [], []
    for i in range(0, len(items), BULK_MAX):
        chunk = items[i:i + BULK_MAX]
        r = requests.post(f"{C.MULTI_API}/api/v2/movie/policy-reviews/bulk",
                          headers=_headers(), data=json.dumps({"items": chunk}), timeout=120)
        if r.status_code >= 400:
            raise RuntimeError(f"HTTP {r.status_code}: {r.text[:300]}")
        body = r.json()
        for x in body.get("ok") or []:
            x["index"] += i
            ok.append(x)
        for x in body.get("failed") or []:
            x["index"] += i
            failed.append(x)
    return ok, failed
