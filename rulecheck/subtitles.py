"""Lời thoại từ phụ đề có sẵn của nền tảng (nhanh hơn Whisper rất nhiều).

- My Muse: mỗi tập có file .vtt riêng (Episode.subs = URL).
- YouTube: phụ đề (tự động) cho cả video, tải 1 lần (json3), cắt theo đoạn của "tập".
- ReelShort / DramaBox: phụ đề in thẳng vào hình, không có file rời -> trả None để dùng Whisper.

Mọi hàm trả về [{"start","end","text"}] với mốc thời gian TÍNH TỪ ĐẦU ĐOẠN (giống Whisper),
hoặc None nếu không có phụ đề.
"""
import json
import logging
import re
import subprocess
from pathlib import Path

import requests

from . import config as C

log = logging.getLogger("subtitles")
_TS = re.compile(r"(?:(\d+):)?(\d{1,2}):(\d{2})[.,](\d{3})")
_TAG = re.compile(r"<[^>]+>")


def _sec(m):
    h, mi, s, ms = m.groups()
    return int(h or 0) * 3600 + int(mi) * 60 + int(s) + int(ms) / 1000


def parse_vtt(text):
    """WebVTT / SRT -> segs."""
    segs = []
    for block in re.split(r"\n\s*\n", text.replace("\r", "")):
        lines = [l for l in block.strip().split("\n") if l.strip()]
        for i, line in enumerate(lines):
            if "-->" in line:
                a, b = line.split("-->")[:2]
                ma, mb = _TS.search(a), _TS.search(b)
                txt = " ".join(_TAG.sub("", l).strip() for l in lines[i + 1:]).strip()
                if ma and mb and txt:
                    segs.append({"start": _sec(ma), "end": _sec(mb), "text": txt})
                break
    return _dedupe(segs)


def parse_json3(data):
    """Phụ đề YouTube json3 -> segs (bỏ sự kiện rỗng, gộp dòng trùng của phụ đề tự động)."""
    segs = []
    for e in data.get("events", []):
        txt = "".join(s.get("utf8", "") for s in e.get("segs") or []).replace("\n", " ").strip()
        if not txt:
            continue
        st = e.get("tStartMs", 0) / 1000
        segs.append({"start": st, "end": st + e.get("dDurationMs", 0) / 1000, "text": txt})
    return _dedupe(segs)


def _dedupe(segs):
    out = []
    for s in sorted(segs, key=lambda s: s["start"]):
        if out and s["text"] == out[-1]["text"]:
            out[-1]["end"] = max(out[-1]["end"], s["end"])
        else:
            out.append(s)
    return out


def _youtube_subs(url, movie_dir: Path):
    """Tải phụ đề cả video 1 lần vào thư mục phim. Ưu tiên phụ đề gốc (người làm), rồi tự động."""
    cached = movie_dir / "subs.json"
    if cached.exists():
        return json.loads(cached.read_text(encoding="utf-8"))
    from .resolvers import ytdlp_cmd
    movie_dir.mkdir(parents=True, exist_ok=True)
    out = movie_dir / "yt_subs"
    subprocess.run(ytdlp_cmd() + ["--skip-download", "--write-subs", "--write-auto-subs",
                                  "--sub-langs", C.YT_SUB_LANGS, "--sub-format", "json3",
                                  "-q", "--no-warnings", "-o", str(out), url],
                   capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180)
    files = sorted(movie_dir.glob("yt_subs*.json3"))
    # ưu tiên theo thứ tự trong YT_SUB_LANGS
    order = C.YT_SUB_LANGS.split(",")
    files.sort(key=lambda f: next((i for i, l in enumerate(order) if f.name.endswith(f".{l}.json3")),
                                  len(order)))
    segs = parse_json3(json.loads(files[0].read_text(encoding="utf-8"))) if files else None
    for f in files:
        f.unlink(missing_ok=True)
    cached.write_text(json.dumps(segs, ensure_ascii=False), encoding="utf-8")
    return segs


def load(e, ep_dir: Path):
    """-> segs tính từ đầu đoạn, hoặc None (không có phụ đề / tải lỗi -> dùng Whisper)."""
    if not C.USE_PLATFORM_SUBS:
        return None
    try:
        if getattr(e, "kind", "stream") == "youtube":
            segs = _youtube_subs(e.url, ep_dir.parent)
            if segs is None:
                return None
            a, b = e.start or 0, e.end if e.end is not None else float("inf")
            return [{**s, "start": s["start"] - a, "end": min(s["end"], b) - a}
                    for s in segs if a <= s["start"] < b]
        if getattr(e, "subs", None):
            r = requests.get(e.subs, headers=e.headers or None, timeout=30)
            r.raise_for_status()
            return parse_vtt(r.content.decode("utf-8", "replace"))
    except Exception as ex:
        log.warning("Không lấy được phụ đề tập %s (%s), dùng Whisper", e.ep, ex)
    return None
