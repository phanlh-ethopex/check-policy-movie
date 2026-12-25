"""Kết nối hệ thống Ethopex.

  fetch: lấy phim theo policy (mặc định not_yet) -> CSV input (row=content_id):
         ưu tiên GET {ETHOPEX_API}/api/v1/campaigns/movie-running, thiếu thì bù từ
         GET {MULTI_API}/api/v2/contents?content_type_id=1&status=1&policy=...&is_ref=0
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
import time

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


def iter_contents(policy="not_yet", page_size=50, id_div=None, id_mod=None, hl=None):
    """Duyệt /api/v2/contents (kho phim chung, không chỉ phim đang chạy campaign).
    id_div/id_mod: chỉ lấy content_id % id_div == id_mod (chia việc cho nhiều máy)."""
    page = 1
    extra = {"id_div": id_div, "id_mod": id_mod} if id_div else {}
    excl = hl[1:].lower() if hl and hl.startswith("!") else None
    if hl and not excl:
        extra["hl"] = hl  # vd "en": chỉ phim tiếng Anh; "!en": mọi ngôn ngữ trừ tiếng Anh (lọc ở đây)
    while True:
        r = requests.get(f"{C.MULTI_API}/api/v2/contents", headers=_headers(), timeout=60,
                         params={"content_type_id": 1, "page": page, "page_size": page_size,
                                 "status": 1, "policy": policy, "is_ref": 0, **extra})
        r.raise_for_status()
        body = r.json()
        data = body.get("data") or []
        for d in data:
            if excl and (d.get("locale") or "").lower().split("-")[0] == excl:
                continue
            if d.get("policy_rate") == policy:
                yield {"row": d.get("content_id"), "url": d.get("redirect_url"),
                       "title": (d.get("title") or "").strip(), "locale": d.get("locale", "")}
        if not data or page >= ((body.get("meta") or {}).get("total_pages") or page):
            return
        page += 1


def load_skip_ids(path):
    """File danh sách content_id bỏ qua (link xấu đã biết): mỗi dòng 1 id, '#' là ghi chú."""
    import os
    if not path or not os.path.exists(path):
        return set()
    with open(path, encoding="utf-8") as f:
        return {int(x.split("#")[0]) for x in f if x.split("#")[0].strip()}


def fetch_candidates(limit, policy="not_yet", contents=True, skip_ids=(), scanned=(),
                     id_div=None, id_mod=None, hl=None):
    """Lấy tối đa `limit` phim cần quét: ưu tiên campaign movie-running, thiếu thì bù từ
    /api/v2/contents (contents=False để tắt). Bỏ trùng content_id, phim đã quét (scanned),
    id trong skip_ids, phim thiếu link/title và nền tảng resolvers chưa hỗ trợ.
    id_div/id_mod: chia việc cho nhiều máy -> chỉ lấy từ contents, content_id % id_div == id_mod
    (bỏ movie-running vì danh sách đó không lọc theo id).
    -> (movies, stats); mỗi phim có thêm khóa "src" = running | contents."""
    from collections import Counter
    from .resolvers import supported
    skip, out, seen = Counter(), [], set()

    def take(m, src):
        row = m["row"]
        if id_div and row % id_div != id_mod:  # phòng khi API bỏ qua id_div/id_mod
            skip["khác id_mod"] += 1
            return
        why = ("trùng" if row in seen else "link lỗi đã biết" if row in skip_ids
               else "đã quét" if row in scanned else "thiếu link/title" if not (m["url"] and m["title"])
               else "nền tảng chưa hỗ trợ" if not supported(m["url"]) else None)
        if why:
            skip[why] += 1
            return
        seen.add(row)
        out.append({**m, "src": src})

    if not id_div and not hl:  # movie-running không lọc được theo id/ngôn ngữ
        for m in fetch_movies(policy, 100000):
            if len(out) >= limit:
                break
            take(m, "running")
    elif hl and hl.startswith("!"):  # không lấy từ movie-running, nhưng bỏ phim trùng (máy khác đang quét)
        for m in fetch_movies(policy, 100000):
            seen.add(m["row"])
            skip["movie-running (loại trùng)"] += 1
    n_running = len(out)
    if contents and len(out) < limit:
        for m in iter_contents(policy, id_div=id_div, id_mod=id_mod, hl=hl):
            if len(out) >= limit:
                break
            take(m, "contents")
    return out, {"running": n_running, "contents": len(out) - n_running, "skipped": dict(skip)}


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


PUSH_RETRY_WAITS = (30, 60, 120)  # giây chờ trước mỗi lần gửi lại khi máy chủ 5xx/52x (Cloudflare)/timeout
_TRANSIENT = {500, 502, 503, 504, 520, 521, 522, 523, 524}  # 52x: lỗi Cloudflare trước production


def _post_bulk(chunk, offset):
    """Gửi 1 lô; 502/503/504, timeout, lỗi kết nối -> chờ 30/60/120s rồi gửi lại đúng lô đó.
    Gửi lại an toàn: backend ghi đè đánh giá theo title (đẩy lại cùng phim chỉ ghi đè cùng giá trị)."""
    for k, wait in enumerate((0, *PUSH_RETRY_WAITS)):
        if wait:
            time.sleep(wait)
        try:
            r = requests.post(f"{C.MULTI_API}/api/v2/movie/policy-reviews/bulk",
                              headers=_headers(), data=json.dumps({"items": chunk}), timeout=120)
        except (requests.Timeout, requests.ConnectionError) as e:
            err = f"{type(e).__name__}: {e}"
        else:
            if r.status_code not in _TRANSIENT:
                if r.status_code >= 400:
                    raise RuntimeError(f"HTTP {r.status_code}: {r.text[:300]}")
                return r.json()
            err = f"HTTP {r.status_code}: {r.text[:200]}"
        if k < len(PUSH_RETRY_WAITS):
            log.warning("Đẩy lô %d-%d lỗi tạm (%s), chờ %ds rồi gửi lại", offset, offset + len(chunk) - 1,
                        err, PUSH_RETRY_WAITS[k])
    raise RuntimeError(f"{err} (đã thử {len(PUSH_RETRY_WAITS) + 1} lần)")


def push(items):
    """Gửi theo lô <=BULK_MAX (50). -> (ok, failed) gộp từ phản hồi của backend."""
    ok, failed = [], []
    for i in range(0, len(items), BULK_MAX):
        chunk = items[i:i + BULK_MAX]
        body = _post_bulk(chunk, i)
        for x in body.get("ok") or []:
            x["index"] += i
            ok.append(x)
        for x in body.get("failed") or []:
            x["index"] += i
            failed.append(x)
    return ok, failed
