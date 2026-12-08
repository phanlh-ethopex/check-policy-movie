"""Bước 3 (trích 3s/frame + lọc trùng pHash) và Bước 5 (ghép lưới ảnh có mốc mm:ss)."""
import math
import shutil
import subprocess
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from . import config as C


def mmss(t):
    t = int(t)
    return f"{t // 60:02d}:{t % 60:02d}"


def _ff(args, timeout=None):
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *args], check=True, timeout=timeout)


def download(ep, out_dir: Path) -> Path:
    """Tải stream về 1 lần (copy, không encode lại) để các bước sau đọc file cục bộ.
    YouTube: tải video gốc 1 lần vào thư mục phim (source.mp4), các "tập" dùng chung file."""
    if getattr(ep, "kind", "stream") == "youtube":
        return _download_youtube(ep.url, out_dir.parent / "source.mp4")
    out = out_dir / "ep.mp4"
    if getattr(ep, "page", None):  # link hết hạn nhanh -> lấy lại ngay trước khi tải
        from .resolvers import refresh_url
        ep.url = refresh_url(ep)
    args = []
    if ep.headers:
        args += ["-headers", "".join(f"{k}: {v}\r\n" for k, v in ep.headers.items())]
    # mạng đứng quá 30s thì báo lỗi; cả tập quá 10 phút thì dừng (lô 0412: DramaBox treo 2 tiếng giữ cả lô)
    args += ["-rw_timeout", "30000000", "-i", ep.url, "-c", "copy", "-bsf:a", "aac_adtstoasc", str(out)]
    _ff(args, timeout=C.DOWNLOAD_TIMEOUT)
    return out


import threading as _th
_YT_SEM = _th.Semaphore(2)  # tối đa 2 video YouTube tải cùng lúc (đang dùng cookie tài khoản người dùng)


def _download_youtube(url, out: Path) -> Path:
    if out.exists():
        return out
    with _YT_SEM:
        return _download_youtube_locked(url, out)


def _download_youtube_locked(url, out: Path) -> Path:
    from .resolvers import ytdlp_cmd
    ff = shutil.which("ffmpeg")
    tmp = out.with_name("source.tmp.mp4")
    # khung chỉ cần cạnh ngắn = FRAME_WIDTH (360) -> bản ~360p là đủ, nhẹ hơn 480p ~40%
    # (-S res tính theo cạnh ngắn -> đúng cả video dọc); hình + tiếng tách thì ghép (cần ffmpeg)
    r = subprocess.run(ytdlp_cmd() + ["-f", "bv*+ba/b", "-S", f"res:{C.YT_RES}",
                                      "--merge-output-format", "mp4",
                                      "--ffmpeg-location", ff or "ffmpeg", "-q", "--no-warnings",
                                      "-o", str(tmp), url],
                       capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=3600)
    if r.returncode != 0:
        msg = (r.stderr.strip().splitlines() or ["?"])[-1]
        if "403" in msg:
            msg += " (thường do yt-dlp cũ: chạy `brew upgrade yt-dlp`)"
        raise RuntimeError("yt-dlp tải video lỗi: " + msg[:300])
    tmp.rename(out)
    return out


def _clip(start, end):
    """Tham số cắt đoạn (YouTube); đặt trước -i để tua nhanh, ffmpeg vẫn cắt chính xác khi giải mã."""
    if start is None:
        return []
    return ["-ss", f"{start:.3f}"] + (["-t", f"{end - start:.3f}"] if end else [])


def extract_frames(video: Path, out_dir: Path, start=None, end=None):
    fdir = out_dir / "frames"
    fdir.mkdir(parents=True, exist_ok=True)
    # khung dọc rộng FRAME_WIDTH; khung ngang (YouTube) giữ cạnh ngắn = FRAME_WIDTH để không quá nhỏ
    scale = f"scale='if(gt(iw,ih),-2,{C.FRAME_WIDTH})':'if(gt(iw,ih),{C.FRAME_WIDTH},-2)'"
    hw = ["-hwaccel", C.FFMPEG_HWACCEL] if C.FFMPEG_HWACCEL else []
    _ff(hw + _clip(start, end) + ["-i", str(video), "-vf", f"fps=1/{C.FRAME_INTERVAL},{scale}",
                             "-q:v", "3", str(fdir / "f_%04d.jpg")])
    files = sorted(fdir.glob("f_*.jpg"))
    base = start or 0
    return [(str(p), base + i * C.FRAME_INTERVAL) for i, p in enumerate(files)]


def extract_audio(video: Path, out_dir: Path, start=None, end=None):
    wav = out_dir / "audio.wav"
    try:
        _ff(_clip(start, end) + ["-i", str(video), "-vn", "-ac", "1", "-ar", "16000", str(wav)])
        return str(wav)
    except subprocess.CalledProcessError:
        return None  # tập không có tiếng


def dedup(frames):
    """Giữ frame đầu của mỗi cụm gần giống nhau; t_end ghi lại thời điểm cuối của cụm."""
    import imagehash
    kept, last = [], None
    for path, t in frames:
        with Image.open(path) as im:
            h = imagehash.phash(im)
        if last is not None and h - last <= C.PHASH_THRESHOLD:
            kept[-1]["t_end"] = t + C.FRAME_INTERVAL
            kept[-1]["dups"] += 1
            continue
        kept.append({"path": path, "t": t, "t_end": t + C.FRAME_INTERVAL, "dups": 0})
        last = h
    return kept


def _font(size):
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def make_grids(items, cols, rows, tile_w, out_prefix):
    if not items:
        return []
    with Image.open(items[0]["path"]) as im0:
        w0, h0 = im0.size
    # tile_w được chọn cho khung dọc 9:16; khung ngang thì giữ nguyên DIỆN TÍCH ô
    # (cùng số token/khung), nếu không ô ngang sẽ chỉ cao ~80px và mất chi tiết
    if w0 > h0:
        tile_w = round(math.sqrt(tile_w * tile_w * 16 / 9 * w0 / h0))
        tile_w = min(tile_w, 1568 // cols)  # cạnh dài lưới <= 1568px
    tile_h = round(tile_w * h0 / w0)
    per = cols * rows
    font = _font(max(12, tile_w // 9))
    paths = []
    for g in range(0, len(items), per):
        chunk = items[g:g + per]
        nrows = -(-len(chunk) // cols)
        canvas = Image.new("RGB", (cols * tile_w, nrows * tile_h), "black")
        d = ImageDraw.Draw(canvas)
        for i, it in enumerate(chunk):
            with Image.open(it["path"]) as im:
                tile = im.convert("RGB").resize((tile_w, tile_h))
            x, y = (i % cols) * tile_w, (i // cols) * tile_h
            canvas.paste(tile, (x, y))
            label = mmss(it["t"])
            bb = d.textbbox((x + 3, y + 3), label, font=font)
            d.rectangle((bb[0] - 2, bb[1] - 2, bb[2] + 2, bb[3] + 2), fill="black")
            d.text((x + 3, y + 3), label, fill="yellow", font=font)
            d.rectangle((x, y, x + tile_w - 1, y + tile_h - 1), outline=(70, 70, 70))
        p = f"{out_prefix}_{g // per + 1}.jpg"
        canvas.save(p, quality=82)
        paths.append(p)
    return paths
