"""Bước 2 (cột F): lấy metadata + danh sách tập từ backend nền tảng. KHÔNG dùng AI.

Tên khóa JSON của từng nền tảng có thể thay đổi. Hàm tìm khóa đệ quy nên chịu được
việc khóa nằm ở độ sâu khác. Nếu nền tảng đổi tên khóa thì sửa các tuple *_KEYS.
"""
import html as _html
import json
import logging
import re
import shutil
import subprocess
from dataclasses import dataclass, field

import requests
from urllib.parse import unquote as _unq

log = logging.getLogger("resolvers")
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"}

IDX_KEYS = ("serial_number", "chapter_index", "chapterIndex", "episode", "episodeNo",
            "episodeNum", "index", "chapterNum")
LOCK_KEYS = ("is_lock", "isLock", "locked", "isCharge", "is_charge", "needPay", "isVip")
VIDEO_RE = re.compile(r"\.(m3u8|mp4)(\?|$)", re.I)


@dataclass
class Episode:
    ep: int
    url: str
    headers: dict = field(default_factory=dict)
    # YouTube: 1 video dài được cắt thành nhiều "tập" (chương / đoạn) -> mốc giây trong video gốc
    start: float = None
    end: float = None
    kind: str = "stream"     # "stream" = tải từng tập; "youtube" = tải video gốc 1 lần rồi cắt
    subs: str = None         # URL phụ đề rời (.vtt) nếu nền tảng có -> khỏi chạy Whisper
    page: str = None         # trang tập: link video hết hạn nhanh -> lấy lại ngay trước khi tải


@dataclass
class Movie:
    platform: str
    title: str
    tags: list
    intro: str
    episodes: list


# ---------- helpers ----------
def _walk(o):
    if isinstance(o, dict):
        yield o
        for v in o.values():
            yield from _walk(v)
    elif isinstance(o, list):
        for v in o:
            yield from _walk(v)


def _first(data, *keys):
    for d in _walk(data):
        for k in keys:
            v = d.get(k)
            if v not in (None, "", [], {}):
                return v
    return None


def _names(v):
    if isinstance(v, str):
        return [s.strip() for s in re.split(r"[,，/|]", v) if s.strip()]
    out = []
    for t in v or []:
        if isinstance(t, str):
            out.append(t)
        elif isinstance(t, dict):
            n = (t.get("name") or t.get("text") or t.get("tag_name") or t.get("tagName")
                 or t.get("labelName") or t.get("label"))
            if n:
                out.append(n)
    return out


def _episodes_generic(data, headers):
    eps = {}
    for d in _walk(data):
        url = next((v for v in d.values() if isinstance(v, str) and VIDEO_RE.search(v)), None)
        if not url:
            continue
        idx = next((int(d[k]) for k in IDX_KEYS if str(d.get(k, "")).isdigit()), None)
        if idx is None:
            continue
        if any(d.get(k) in (1, True, "1") for k in LOCK_KEYS):
            continue
        eps.setdefault(idx, Episode(idx, url, headers))
    return [eps[k] for k in sorted(eps)]


import threading as _th
import time as _time
from urllib.parse import urlparse as _urlparse

# Giới hạn tốc độ theo tên miền: các trang dùng AWS WAF (ReelShort) chặn IP khi bị gọi dồn dập.
_HOST_GAP = {"www.reelshort.com": 2.0, "netshort.com": 1.5, "www.flickreels.net": 1.5,
             "www.shorttv.live": 1.0, "www.goodshort.com": 1.0, "my-drama.com": 1.0, "pocketfm.com": 1.5,
             "www.joyreels.com": 1.5, "api.mydramawave.com": 1.0}   # giây tối thiểu giữa 2 yêu cầu (dùng chung mọi luồng)
_host_lock, _host_last = _th.Lock(), {}


_HOST_CONC = 3  # tối đa số kết nối mở cùng lúc tới 1 site trong _HOST_GAP (lô 0412: 150 phim gọi dồn -> timeout hàng loạt)
_host_sem = {}
_RETRY_WAIT = (10,)  # timeout / mất kết nối: chờ 10s thử lại 1 lần, còn lỗi thì bỏ qua phim (ưu tiên tốc độ)


def _fetch(url, headers=None):
    """GET có giới hạn theo site: giãn khoảng cách, tối đa _HOST_CONC kết nối, thử lại khi timeout/mất kết nối.
    Không thử lại khi bị thử thách chống bot (BlockedError do hàm gọi tự kiểm tra)."""
    host = _urlparse(url).netloc
    if host not in _HOST_GAP:
        return requests.get(url, headers={**UA, **(headers or {})}, timeout=30)
    with _host_lock:
        sem = _host_sem.setdefault(host, _th.Semaphore(_HOST_CONC))
    for i in range(len(_RETRY_WAIT) + 1):
        with sem:
            _throttle(url)
            try:
                return requests.get(url, headers={**UA, **(headers or {})}, timeout=30)
            except (requests.Timeout, requests.ConnectionError) as e:
                if i == len(_RETRY_WAIT):
                    raise
                log.warning("%s không phản hồi (%s), thử lại sau %ds", host, type(e).__name__, _RETRY_WAIT[i])
        _time.sleep(_RETRY_WAIT[i])


def _throttle(url):
    gap = _HOST_GAP.get(_urlparse(url).netloc)
    if not gap:
        return
    with _host_lock:
        host = _urlparse(url).netloc
        wait = _host_last.get(host, 0) + gap - _time.time()
        if wait > 0:
            _time.sleep(wait)
        _host_last[host] = _time.time()


class DeadLinkError(RuntimeError):
    """Link phim không xem được nữa: video private / đã xóa / phim bị gỡ khỏi nền tảng.
    (Khác lỗi tạm thời như mất mạng hay bị chặn chống bot.)"""


class BlockedError(RuntimeError):
    """Trang trả về thử thách chống bot (AWS WAF). Không vượt qua; chờ rồi chạy lại sau."""


def _page(url, headers=None):
    """-> (__NEXT_DATA__, URL cuối cùng sau redirect)"""
    # DramaBox đôi khi trả trang thiếu __NEXT_DATA__ một lúc (lô 1210_0015 vòng 5: 61 phim lúc ~03:00,
    # mở lại sau thì bình thường) -> thử lại có giãn cách trước khi báo lỗi
    for wait in (0, 15, 60):
        if wait:
            _time.sleep(wait)
        r = _fetch(url, headers)
        if r.headers.get("x-amzn-waf-action") == "challenge":
            raise BlockedError(f"{_urlparse(url).netloc} đang tạm chặn (AWS WAF challenge), chạy lại sau ít phút")
        m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', r.text, re.S)
        if m:
            break
    if not m:
        raise RuntimeError(f"Không thấy __NEXT_DATA__ trong {url}")
    return json.loads(m.group(1)), r.url


def _next_data(url, headers=None):
    return _page(url, headers)[0]


def _dedupe(xs):
    seen, out = set(), []
    for x in xs:
        if x not in seen:
            seen.add(x); out.append(x)
    return out


# ---------- platforms ----------
RS_EP_RE = re.compile(r"^(https?://[^/]+/(?:[a-z]{2}(?:-[a-z]{2})?/)?)episodes/episode-\d+-(.+)-([0-9a-f]{24})-(\w+)/?$", re.I)
RS_MOVIE_RE = re.compile(r"^(https?://[^/]+/(?:[a-z]{2}(?:-[a-z]{2})?/)?)movie/(.+)-([0-9a-f]{24})/?$", re.I)


def reelshort(url, limit=None):
    """Mỗi trang tập chỉ chứa video của tập đó -> đọc danh sách tập ở trang /movie/, rồi mở
    từng trang tập miễn phí (serial < paid_start) để lấy video_url."""
    h = {"Referer": "https://www.reelshort.com/"}
    url = url.split("#")[0].split("?")[0]  # bỏ ?play_time=1 ...
    m = RS_EP_RE.match(url) or RS_MOVIE_RE.match(url)
    if not m:
        raise ValueError(f"URL ReelShort không đúng dạng episodes/... hoặc movie/...: {url}")
    base, slug, book_id = m.group(1), m.group(2), m.group(3)
    d, final = _page(f"{base}movie/{slug}-{book_id}")
    # Link cũ có thể bị chuyển sang phim mới (book_id + slug khác) -> dùng URL sau redirect
    m2 = RS_MOVIE_RE.match(final)
    if m2:
        base, slug, book_id = m2.group(1), m2.group(2), m2.group(3)
    info = d["props"]["pageProps"].get("data")
    if not info:
        raise DeadLinkError("ReelShort: trang phim không còn dữ liệu (phim đã bị gỡ)")
    # chapter_type 2 = trailer (serial 0) -> không phải tập phim
    chapters = {int(c["serial_number"]): c["chapter_id"] for c in info.get("online_base") or []
                if str(c.get("chapter_type", 1)) == "1" and int(c["serial_number"]) >= 1}
    paid = int(info.get("paid_start") or 0)
    free = [n for n in sorted(chapters) if paid <= 0 or n < paid]
    if limit:
        free = free[:limit]
    eps = []
    for n in free:
        x = _next_data(f"{base}episodes/episode-{n}-{slug}-{book_id}-{chapters[n]}")
        x = x["props"]["pageProps"].get("data") or {}
        if str(x.get("serial_number")) != str(n) or x.get("chapter_id") != chapters[n]:
            log.warning("ReelShort %s: trang tập %s trả về tập %s, bỏ qua", book_id, n, x.get("serial_number"))
            continue
        if x.get("video_url"):
            eps.append(Episode(n, x["video_url"], h))
    return Movie("ReelShort", info.get("book_title") or "",
                 _names(info.get("tag_list") or info.get("tag")),
                 info.get("special_desc") or info.get("book_desc") or "", eps)


def dramabox(url, limit=None):
    """chapterList trên trang có đủ tập; index đếm từ 0, unlock=True là tập mở miễn phí."""
    pp = _next_data(url)["props"]["pageProps"]
    bi = pp.get("bookInfo") or {}
    h = {"Referer": "https://www.dramabox.com/"}
    eps = []
    for c in pp.get("chapterList") or []:
        if str(c.get("unlock")).lower() != "true" or not c.get("mp4"):
            continue
        n = int(c["indexStr"]) if str(c.get("indexStr", "")).isdigit() else int(c["index"]) + 1
        # link mp4 có Expires (~1 giờ) -> lưu trang để lấy lại link ngay trước khi tải
        eps.append(Episode(n, c["mp4"], h, page=url))
    eps.sort(key=lambda e: e.ep)
    if limit:
        eps = eps[:limit]
    tags = _dedupe(_names(bi.get("tags") or bi.get("labels")) + _names(bi.get("typeTwoNames")))
    return Movie("DramaBox", bi.get("bookName") or "", tags, bi.get("introduction") or "", eps)


NS_ID_RE = re.compile(r"netshort\.com/(?:([a-z]{2})/)?(?:episode|full-episodes)/.*?-(\d{15,})", re.I)


def netshort(url, limit=None):
    """Trang có thông tin phim + danh sách tập (isLock) nhưng KHÔNG có link video (link lấy qua API
    mã hóa). Không giải mã API: dùng trình duyệt mở trang, đọc link MP4 trình phát đang dùng,
    bấm 'tập sau' (Later) để đi qua các tập miễn phí. Link có chữ ký, hạn ~8-9 ngày."""
    url = url.replace("/full-episodes/", "/episode/")  # trang full-episodes không có danh sách tập
    m = NS_ID_RE.search(url)
    if not m:
        raise ValueError(f"Không tìm thấy shortPlayId trong URL NetShort: {url}")
    html = _get(url).text
    fl = _flight(html)
    vo = None
    for key in ("shortPlayDetailVo", "shortPlayDetail"):
        for mm in re.finditer(r'"%s":\{' % key, fl):
            o, _ = json.JSONDecoder().raw_decode(fl, mm.end() - 1)
            if str(o.get("shortPlayId")) == m.group(2):
                vo = o
                break
        if vo:
            break
    # Chú ý: chuỗi "Short drama removed" có trong bộ chữ dịch của MỌI trang -> không dùng HTML để nhận diện
    if not vo:
        raise RuntimeError("NetShort: không thấy thông tin phim trên trang")
    if vo.get("isDelisted"):
        raise DeadLinkError("NetShort: phim đã bị gỡ (isDelisted)")
    free = sorted(e["episodeNo"] for e in vo.get("videoEpisodeInfos") or [] if not e.get("isLock"))
    # chỉ lấy dãy tập miễn phí liên tiếp từ tập 1 (trình phát đi tuần tự bằng nút 'tập sau')
    n = 0
    while n < len(free) and free[n] == n + 1:
        n += 1
    if limit:
        n = min(n, limit)
    from .browser import episode_sources
    try:
        srcs = episode_sources(url, n, 'img[alt="Later"]') if n else []
    except RuntimeError as e:
        if "REMOVED" in str(e):
            raise DeadLinkError("NetShort: phim đã bị gỡ (trang hiển thị 'Short drama removed')") from e
        raise
    if len(srcs) < n:
        log.warning("NetShort %s: chỉ lấy được %d/%d tập miễn phí", m.group(2), len(srcs), n)
    h = {"Referer": "https://netshort.com/"}
    eps = [Episode(i + 1, s, h) for i, s in enumerate(srcs)]
    tags = list((vo.get("shortPlayLabels") or {}).keys())
    return Movie("NetShort", vo.get("shortPlayName") or "", tags, vo.get("shotIntroduce") or "", eps)


def refresh_url(ep):
    """Lấy link video mới ngay trước khi tải (nền tảng có link hết hạn nhanh)."""
    if "dramabox" in ep.page:
        for c in _next_data(ep.page)["props"]["pageProps"].get("chapterList") or []:
            n = int(c["indexStr"]) if str(c.get("indexStr", "")).isdigit() else int(c["index"]) + 1
            if n == ep.ep and c.get("mp4"):
                return c["mp4"]
        raise RuntimeError(f"DramaBox: không thấy tập {ep.ep} trên {ep.page}")
    if "joyreels.com" in ep.page:
        # link m3u8 có auth_key (hết hạn) chỉ có khi trình phát của trang chạy -> mở trang tập
        # bằng trình duyệt ngầm, đọc <video>.currentSrc (giống NetShort). Không gọi API riêng.
        from .browser import episode_sources
        srcs = episode_sources(ep.page, 1, None)
        if not srcs:
            raise RuntimeError(f"JoyReels: trình phát không có video ở {ep.page}")
        return srcs[0]
    page = _get(ep.page, ep.headers).text
    mm = re.search(r'"contentUrl":"(https?://[^"]+\.m3u8[^"]*)"', page)
    if not mm:
        raise RuntimeError(f"Không thấy link video trên {ep.page}")
    return mm.group(1).replace("\\u0026", "&")


def nuxt_data(html):
    """Giải mã __NUXT_DATA__ (định dạng devalue: mảng phẳng, giá trị trỏ nhau theo chỉ số)."""
    m = re.search(r'<script[^>]*id="__NUXT_DATA__"[^>]*>(.*?)</script>', html, re.S)
    if not m:
        return None
    arr, memo = json.loads(m.group(1)), {}
    wrap = ("Reactive", "ShallowReactive", "Ref", "ShallowRef", "EmptyRef", "EmptyShallowRef")

    def rev(i):
        if not isinstance(i, int) or i < 0:
            return None
        if i in memo:
            return memo[i]
        v = arr[i]
        if isinstance(v, list):
            if v and isinstance(v[0], str) and v[0] in wrap:
                memo[i] = rev(v[1]) if len(v) > 1 else None
                return memo[i]
            if v and isinstance(v[0], str) and v[0] in ("Set", "Map", "Date", "Object", "RegExp", "BigInt", "NuxtError"):
                memo[i] = None
                return None
            out = []
            memo[i] = out
            out.extend(rev(x) for x in v)
            return out
        if isinstance(v, dict):
            out = {}
            memo[i] = out
            for k, x in v.items():
                out[k] = rev(x)
            return out
        memo[i] = v
        return v
    return rev(0)


def _get(url, headers=None):
    r = _fetch(url, headers)
    if r.headers.get("x-amzn-waf-action") == "challenge" or (
            r.status_code in (403, 503) and "just a moment" in r.text[:3000].lower()):
        raise BlockedError(f"{_urlparse(url).netloc} đang tạm chặn (thử thách chống bot), chạy lại sau")
    r.raise_for_status()
    return r


FLICK_RE = re.compile(r"^(https?://[^/]+/(?:[a-z]{2}/)?)(?:playlist/([^/]+)/(\d+)|movie/(.+)-(\d+))", re.I)


def flickreels(url, limit=None):
    """Trang /movie/<slug>-<id>: thông tin phim + danh sách tập (is_lock). Link video .m3u8 (có
    chữ ký) nằm trong JSON-LD contentUrl của trang từng tập /playlist/<slug>/<id>/episode-N."""
    m = FLICK_RE.match(url)
    if not m:
        raise ValueError(f"URL FlickReels không đúng dạng: {url}")
    base, slug, pid = m.group(1), m.group(2) or m.group(4), m.group(3) or m.group(5)
    h = {"Referer": "https://www.flickreels.net/"}
    d = nuxt_data(_get(f"{base}movie/{slug}-{pid}", h).text) or {}
    md = next((v.get("data") for k, v in (d.get("data") or {}).items()
               if k.startswith("movieDetail-") and isinstance(v, dict) and v.get("data")), None)
    if not md:
        raise RuntimeError("FlickReels: không thấy thông tin phim")
    free = sorted(int(c["chapter_num"]) for c in md.get("list") or [] if str(c.get("is_lock")) == "0")
    if limit:
        free = free[:limit]
    # link .m3u8 (verify=...) hết hạn sau vài phút -> chỉ lưu trang tập, lấy link lúc tải (refresh_url)
    eps = [Episode(n, "", h, page=f"{base}playlist/{slug}/{pid}/episode-{n}") for n in free]
    tags = _names(md.get("tag_name"))
    return Movie("FlickReels", md.get("title") or "", tags, md.get("introduce") or "", eps)


SHORTTV_RE = re.compile(r"shorttv\.live/(?:[a-z]{2}/)?(?:episode|drama)/(.+?)-(\d+)(?:-\d+)?/?$", re.I)


def shorttv(url, limit=None):
    """Trang tập 1 có episodeList; tập miễn phí có encryptedVideoUrl (JSON chứa link .m3u8 720p,
    HLS thường, cần Referer). lockBegin = số tập miễn phí."""
    m = SHORTTV_RE.search(url.split("?")[0])
    if not m:
        raise ValueError(f"URL ShortTV không đúng dạng: {url}")
    slug, sid = m.group(1), m.group(2)
    h = {"Referer": "https://www.shorttv.live/"}
    d = nuxt_data(_get(f"https://www.shorttv.live/episode/{slug}-{sid}-1", h).text) or {}
    sp = ((d.get("data") or {}).get(f"shortPlay-{sid}") or {}).get("data")
    if not sp:
        raise RuntimeError("ShortTV: không thấy thông tin phim")
    eps = []
    for e in sp.get("episodeList") or []:
        try:
            v = json.loads(e.get("encryptedVideoUrl") or "{}")
        except ValueError:
            continue
        if v:  # chỉ tập miễn phí mới có link -> dùng để biết tập nào xem được
            n = int(e["episodeNum"])
            # Luồng hình bị mã hóa riêng -> KHÔNG tải/giải mã file. Để trình phát của trang hiển thị
            # rồi chụp khung (browser.video_frames). Không có âm thanh: lời thoại chỉ từ phụ đề in trên hình.
            eps.append(Episode(n, f"https://www.shorttv.live/episode/{slug}-{sid}-{n}", h,
                               kind="browser_frames"))
    eps.sort(key=lambda e: e.ep)
    if limit:
        eps = eps[:limit]
    # labelName/className là tiếng Trung; displayName là tên tiếng Anh hiển thị trên web
    tags = _dedupe([x.get("displayName") or x.get("labelName") or x.get("className")
                    for x in (sp.get("labelList") or []) + (sp.get("classList") or [])
                    if isinstance(x, dict) and (x.get("displayName") or x.get("labelName") or x.get("className"))])
    return Movie("ShortTV", sp.get("shortPlayName") or "", tags, sp.get("summary") or "", eps)


# /video/<uuid> hoặc /series/<slug>-<uuid> (trang series dùng chung uuid với trang xem tập 1)
MYDRAMA_RE = re.compile(r"my-drama\.com/(?:([a-z]{2}(?:-[a-z]{2})?)/)?(?:video/|series/(?:[^/?#]*-)?)"
                        r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})", re.I)


def mydrama(url, limit=None):
    """my-drama.com: cùng hệ với My Muse. Trang chỉ có JSON-LD của tập 1; danh sách tập (isFree,
    videoUrl .m3u8, subs .vtt) nằm trong dữ liệu Next.js của chính trang (yêu cầu RSC ?from=cover)."""
    m = MYDRAMA_RE.search(url)
    if not m:
        raise ValueError(f"URL my-drama.com không đúng dạng: {url}")
    lang, vid = (m.group(1) or "en"), m.group(2)
    page_url = f"https://my-drama.com/{lang}/video/{vid}"
    html = _get(page_url).text
    ld = re.search(r'"contentUrl":"(https?://[^"]+\.m3u8)"', html)
    rsc = _get(page_url + "?from=cover", {"RSC": "1"}).text
    eps_raw, arrs = None, []
    for mm in re.finditer(r'"episodes":\[', rsc):
        arr, _ = json.JSONDecoder().raw_decode(rsc, mm.end() - 1)
        if arr:
            arrs.append(arr)
        # link JSON-LD có thể mã hóa khác (%20 / dấu cách) -> so sánh sau khi giải mã
        if arr and (not ld or any(_unq(e.get("videoUrl") or "") == _unq(ld.group(1)) for e in arr)):
            eps_raw = arr
            break
    if eps_raw is None and len(arrs) == 1:
        # JSON-LD có thể trỏ tới bản tải lên khác của tập 1 -> trang chỉ có 1 danh sách tập thì dùng luôn
        eps_raw = arrs[0]
    if eps_raw is None:
        raise RuntimeError("my-drama.com: không thấy danh sách tập")
    h = {"Referer": "https://my-drama.com/"}

    def subs_url(e):
        vlang = next(iter(e.get("videoUrls") or {}), "en")
        subs = e.get("subs") or {}
        return subs.get(vlang) or subs.get("en")

    eps = sorted((Episode(int(e["position"]), e["videoUrl"], h, subs=subs_url(e))
                  for e in eps_raw if (e.get("isFree") or e.get("isFreeWeb")) and e.get("videoUrl")),
                 key=lambda e: e.ep)
    if limit:
        eps = eps[:limit]
    name = re.search(r'"@type":"(?:TVSeries|VideoObject|Movie)"[^{}]*?"name":"([^"]+)"', html)
    title = name.group(1) if name else (re.search(r"<title>(.*?)</title>", html) or [None, ""])[1]
    genres = re.search(r'"genre":(\[[^\]]*\])', html)
    desc = re.search(r'"description":"([^"]{20,})"', html)
    return Movie("My Drama", title.split(" — ")[0], json.loads(genres.group(1)) if genres else [],
                 desc.group(1) if desc else "", eps)


POCKET_RE = re.compile(r"pocketfm\.com/([a-z]{2}-[a-z]{2})/show/(?:.+/)?([0-9a-f]{40})", re.I)


def pocketfm(url, limit=None):
    """Pocket FM: show có bản video (story_type=video). Tập miễn phí: coins_required = 0.
    Video phát qua trình phát của trang (DASH) -> không tải file, chụp khung từ trình phát như ShortTV
    (kind='browser_frames'). Không có âm thanh: lời thoại chỉ từ phụ đề in trên hình nếu có."""
    m = POCKET_RE.search(url)
    if not m:
        raise ValueError(f"URL Pocket FM không đúng dạng: {url}")
    loc = m.group(1)
    html = _get(url).text
    fl = _flight(html)
    i = fl.find('"stories":[')
    if i < 0:
        raise RuntimeError("Pocket FM: không thấy danh sách tập")
    stories, _ = json.JSONDecoder().raw_decode(fl, i + len('"stories":'))
    free = sorted((s for s in stories if not s.get("coins_required") and not s.get("is_locked")
                   and s.get("story_type") == "video"), key=lambda s: s["natural_sequence_number"])
    if not free:
        raise RuntimeError("Pocket FM: không có tập video miễn phí")
    if limit:
        free = free[:limit]
    eps = [Episode(int(s["natural_sequence_number"]), f"https://pocketfm.com/{loc}/episode/{s['story_id']}",
                   {"Referer": "https://pocketfm.com/"}, kind="browser_frames") for s in free]
    title = re.search(r'"show_title":"([^"]+)"', fl)
    genre = re.search(r'"genre":"([^"]+)"', fl)
    desc = re.search(r'<meta name="description" content="([^"]+)"', html)
    return Movie("Pocket FM", title.group(1) if title else "", [genre.group(1)] if genre else [],
                 desc.group(1) if desc else "", eps)


def goodshort(url, limit=None):
    """window.__INITIAL_STATE__.BookRead: chapterList có m3u8Path cho mọi tập miễn phí (price=0)."""
    h = {"Referer": "https://www.goodshort.com/"}
    html = _get(url.split("?")[0], h).text
    m = re.search(r"window\.__INITIAL_STATE__\s*=\s*(\{.*?\})\s*;?\s*(?:\(function|</script>)", html, re.S)
    if not m:
        raise RuntimeError("GoodShort: không thấy dữ liệu trang")
    st = json.loads(m.group(1))
    br = st.get("BookRead") or {}
    bim = st.get("BookInfoModule") or {}
    # trang tập (/episode/...): BookRead; trang phim (/drama/...): BookInfoModule.chapterVoList
    chapters = br.get("chapterList") or bim.get("chapterVoList") or []
    free = lambda c: str(c.get("price") or "0").strip() in ("0", "0.0")  # price là chuỗi "0"
    eps = [Episode(int(c["index"]) + 1, c["m3u8Path"], h) for c in chapters
           if free(c) and c.get("m3u8Path")]
    eps.sort(key=lambda e: e.ep)
    if limit:
        eps = eps[:limit]
    bi = br.get("bookInfo") or bim.get("book") or {}
    tags = _names(bi.get("labels") or bi.get("tags") or [])
    return Movie("GoodShort", bi.get("bookName") or "", tags, bi.get("introduction") or "", eps)


def _flight(html):
    """Ghép dữ liệu Next.js App Router (self.__next_f.push) thành 1 chuỗi."""
    chunks = re.findall(r'self\.__next_f\.push\(\[\d+,"(.*?)"\]\)</script>', html, re.S)
    return "".join(json.loads('"' + c + '"') for c in chunks)


MUSE_ID_RE = re.compile(r"my-muse\.ai/(?:series/.*-|video/)([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})", re.I)


def mymuse(url, limit=None):
    """Trang /video/<id> chứa seriesData + episodes (isFree, videoUrl .m3u8) + JSON-LD thể loại.
    Chỉ lấy tập isFree / isFreeWeb."""
    m = MUSE_ID_RE.search(url)
    if not m:
        raise ValueError(f"Không tìm thấy id phim trong URL My Muse: {url}")
    vid = m.group(1)
    html = requests.get(f"https://my-muse.ai/video/{vid}", headers=UA, timeout=30).text
    fl = _flight(html)
    i = fl.find('"seriesData":{')
    if i < 0:
        raise RuntimeError("My Muse: không thấy seriesData trên trang video")
    props, _ = json.JSONDecoder().raw_decode(fl, fl.rfind("{", 0, i))
    sd = props["seriesData"]
    if sd.get("videoId") != vid:
        raise RuntimeError(f"My Muse: trang trả về phim khác ({sd.get('videoId')})")
    h = {"Referer": "https://my-muse.ai/"}
    def subs_url(e):
        # phụ đề cùng ngôn ngữ với tiếng của video; không có thì tiếng Anh
        lang = next(iter(e.get("videoUrls") or {}), "en")
        subs = e.get("subs") or {}
        return subs.get(lang) or subs.get("en")

    eps = [Episode(int(e["position"]), e["videoUrl"], h, subs=subs_url(e))
           for e in props.get("episodes") or []
           if (e.get("isFree") or e.get("isFreeWeb")) and e.get("videoUrl")]
    eps.sort(key=lambda e: e.ep)
    if limit:
        eps = eps[:limit]
    genres = re.search(r'"genre":(\[[^\]]*\])', html)
    return Movie("My Muse", sd.get("name") or "", json.loads(genres.group(1)) if genres else [],
                 sd.get("description") or "", eps)


YT_SEGMENT_SEC = 300  # video không có chương (hoặc chương quá dài) -> cắt đoạn tối đa 5 phút


def ytdlp_cmd():
    exe = shutil.which("yt-dlp")
    if not exe:
        raise RuntimeError("Chưa cài yt-dlp (brew install yt-dlp)")
    cmd = [exe, "--no-update", "--no-playlist", "--js-runtimes", "node"]
    from . import config as _C
    import os as _os
    if _C.YTDLP_COOKIES and _os.path.exists(_C.YTDLP_COOKIES):
        cmd += ["--cookies", _C.YTDLP_COOKIES]  # đăng nhập bằng tài khoản YouTube của người dùng
    return cmd


def _segments(duration, chapters):
    """[(start, end)] theo chương; chương dài quá YT_SEGMENT_SEC thì chia nhỏ."""
    bounds = [(c["start_time"], c["end_time"]) for c in chapters or []] or [(0, duration)]
    out = []
    for a, b in bounds:
        while b - a > YT_SEGMENT_SEC * 1.2:
            out.append((a, a + YT_SEGMENT_SEC)); a += YT_SEGMENT_SEC
        out.append((a, b))
    return out


def youtube(url, limit=None):
    """Video đơn (YouTube, Dailymotion... - mọi trang yt-dlp hỗ trợ): 1 video = cả phim.
    Mỗi chương (hoặc đoạn ≤5 phút) là 1 "tập"; mốc thời gian giữ theo video gốc."""
    r = subprocess.run(ytdlp_cmd() + ["-J", url], capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=180)
    if r.returncode != 0:
        msg = r.stderr.strip().splitlines()[-1][:300] if r.stderr.strip() else "?"
        dead = ("Private video", "Video unavailable", "Not found", "Access forbidden",
                "has been removed", "This video is no longer available", "account associated")
        if any(k in msg for k in dead):
            raise DeadLinkError("video không xem được: " + msg)
        raise RuntimeError("yt-dlp lỗi: " + msg)
    info = json.loads(r.stdout)
    if info.get("is_live"):
        raise RuntimeError("Video đang livestream, không hỗ trợ")
    from . import config as _C
    if (info.get("duration") or 0) > _C.YT_MAX_MIN * 60:
        raise RuntimeError(f"BỎ QUA: video dài {int(info['duration'] // 60)} phút (> {_C.YT_MAX_MIN} phút)")
    segs = _segments(info.get("duration") or 0, info.get("chapters"))
    if limit:
        segs = segs[:limit]
    eps = [Episode(i, info.get("webpage_url") or url, {}, a, b, "youtube")
           for i, (a, b) in enumerate(segs, 1)]
    tags = _dedupe((info.get("categories") or []) + (info.get("tags") or []))[:10]
    platform = {"Youtube": "YouTube"}.get(info.get("extractor_key"), info.get("extractor_key") or "Video")
    return Movie(platform, info.get("title") or "", tags, (info.get("description") or "")[:600], eps)


JOY_RE = re.compile(r"^(https?://[^/]*joyreels\.com/(?:[a-z]{2}(?:-[a-z]{2})?/)?)play/(.+?)-(\d+)(?:-ep-\d+)?/?(?:[?#].*)?$", re.I)


def joyreels(url, limit=None):
    """Trang /play/<slug>-<id>-ep-N (Nuxt): __NUXT_DATA__ có thông tin phim + catalog tập
    (price 0 = miễn phí). Link video lấy lúc tải bằng trình duyệt (refresh_url)."""
    m = JOY_RE.match(url)
    if not m:
        raise ValueError(f"URL JoyReels không đúng dạng: {url}")
    base, slug, pid = m.groups()
    h = {"Referer": "https://www.joyreels.com/"}
    d = nuxt_data(_get(f"{base}play/{slug}-{pid}-ep-1", h).text) or {}
    pl = next((v for k, v in (d.get("data") or {}).items()
               if k.startswith(f"public-playlet:{pid}") and isinstance(v, dict)), None)
    if not pl or not pl.get("detail"):
        raise DeadLinkError(f"JoyReels: không thấy phim {pid} (có thể đã bị gỡ)")
    det = pl["detail"]
    free = sorted(int(c["idx"]) for c in pl.get("catalog") or [] if not c.get("price"))
    if limit:
        free = free[:limit]
    eps = [Episode(n, "", h, page=f"{base}play/{slug}-{pid}-ep-{n}") for n in free]
    tags = [t.get("name") for t in det.get("tags") or [] if t.get("name")]
    return Movie("JoyReels", det.get("title") or "", tags, det.get("summary") or "", eps)


MDW_ID_RE = re.compile(r"(?:series_id=|/(?:episode|series|drama|video)/)([A-Za-z0-9]{6,})")


def mydramawave(url, limit=None):
    """DramaWave (m.mydramawave.com) KHÔNG có trình phát web: link chia sẻ chỉ phát được các tập
    mà API chia sẻ công khai (series_info) trả về (thường chỉ tập 1); xem tiếp phải dùng app.
    -> chỉ soi được những tập đó."""
    m = MDW_ID_RE.search(url)
    if not m:
        raise ValueError(f"Không tìm thấy series_id trong URL DramaWave: {url}")
    sid = m.group(1)
    r = _get(f"https://api.mydramawave.com/dm-api/drama/share/series_info?series_id={sid}",
             {"Referer": "https://m.mydramawave.com/"}).json()
    si = (r.get("data") or {}).get("series_info")
    if r.get("code") != 200 or not si:
        raise DeadLinkError(f"DramaWave: không thấy phim {sid} ({r.get('message')})")
    h = {"Referer": "https://m.mydramawave.com/"}
    eps = []
    for e in si.get("episode_list") or []:
        u = e.get("external_audio_h264_m3u8") or e.get("m3u8_url") or e.get("video_url")
        if u:
            eps.append(Episode(int(e.get("index", 0)) + 1, u, h))
    if limit:
        eps = eps[:limit]
    log.warning("DramaWave %s: chỉ soi được %d/%s tập (link chia sẻ không phát các tập còn lại trên web)",
                sid, len(eps), si.get("episode_count"))
    tags = list(si.get("content_tags") or [])
    return Movie("DramaWave", si.get("name") or "", tags, si.get("desc") or "", eps)


# Nền tảng resolve() đọc được (giữ khớp với các nhánh bên dưới); dùng để lọc phim khi fetch
SUPPORTED_HOSTS = ("reelshort", "dramabox", "netshort", "my-muse.ai", "youtube.com", "youtu.be",
                   "dailymotion.com", "dai.ly", "flickreels", "shorttv.live", "my-drama.com",
                   "pocketfm.com", "goodshort.com", "joyreels.com", "mydramawave.com")


def supported(url):
    u = (url or "").lower()
    if "mydramawave.com" in u and _urlparse(u).path in ("", "/"):
        return False  # link trang chủ, không phải 1 phim
    return any(h in u for h in SUPPORTED_HOSTS)


def resolve(url, limit=None):
    """limit = số tập miễn phí tối đa cần lấy (tránh tải thừa trang)."""
    u = url.lower()
    if "reelshort" in u:
        return reelshort(url, limit)
    if "dramabox" in u:
        return dramabox(url, limit)
    if "netshort" in u:
        return netshort(url)
    if "my-muse.ai" in u:
        return mymuse(url, limit)
    if "youtube.com" in u or "youtu.be" in u or "dailymotion.com" in u or "dai.ly" in u:
        return youtube(url, limit)
    if "flickreels" in u:
        return flickreels(url, limit)
    if "shorttv.live" in u:
        return shorttv(url, limit)
    if "my-drama.com" in u:
        return mydrama(url, limit)
    if "pocketfm.com" in u:
        return pocketfm(url, limit)
    if "dramadunyam.com" in u:
        # Cloudflare chặn mọi truy cập tự động (403, cf-mitigated: challenge). Không vượt qua.
        raise BlockedError("dramadunyam.com chặn truy cập tự động (thử thách Cloudflare), cần xem tay")
    if "goodshort.com" in u:
        return goodshort(url, limit)
    if "joyreels.com" in u:
        return joyreels(url, limit)
    if "mydramawave.com" in u:
        return mydramawave(url, limit)
    raise ValueError(f"Không nhận diện được nền tảng: {url}")


def load_manual(path):
    """Fallback: meta.json = {"platform","title","tags":[...],"intro",
    "episodes":[{"ep":1,"url":"...m3u8","headers":{}}]}"""
    d = json.load(open(path, encoding="utf-8"))
    return Movie(d.get("platform", "manual"), d.get("title", ""), d.get("tags", []),
                 d.get("intro", ""),
                 [Episode(int(e["ep"]), e["url"], e.get("headers", {})) for e in d["episodes"]])


def clean_html(s: str) -> str:
    """Tóm tắt của vài trang là HTML (div, &eacute;, có khi mã hóa 2 lần) -> chữ thường, giữ xuống dòng."""
    s = s or ""
    for _ in range(3):  # &amp;eacute; -> &eacute; -> é
        u = _html.unescape(s)
        if u == s:
            break
        s = u
    s = re.sub(r"(?i)<br\s*/?>|</(div|p|li|h\d)>", "\n", s)
    s = re.sub(r"<[^>]+>", "", s).replace("\xa0", " ")
    lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in s.splitlines()]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def general_text(m: Movie) -> str:
    return (f"[Chủ đề / Thể loại]: {', '.join(clean_html(t) for t in m.tags) or 'Không có tag'}\n"
            f"[Nội dung chính]: {clean_html(m.intro)}")
