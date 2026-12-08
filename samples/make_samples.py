"""Tạo dữ liệu thử: 5 phim x 3 tập, video tổng hợp bằng ffmpeg (lavfi) + meta_*.json."""
import json, subprocess
from pathlib import Path

ROOT = Path(__file__).parent
VID = ROOT / "videos"
SRC = ["testsrc2", "smptebars", "mandelbrot", "rgbtestsrc", "color=c=navy", "color=c=darkred"]
MOVIES = [
    ("ReelShort", "Cô Dâu Thế Thân", ["Tổng tài", "Ngôn tình"], "Cô gái nghèo thay chị gái kết hôn với tổng tài lạnh lùng."),
    ("DramaBox", "Báo Thù Nữ Vương", ["Báo thù", "Cung đấu"], "Hoàng hậu bị phản bội trọng sinh trở về báo thù."),
    ("NetShort", "Bác Sĩ Thiên Tài", ["Đô thị", "Y khoa"], "Bác sĩ trẻ bị đuổi việc vô tình có được y thuật cổ."),
    ("ReelShort", "Đêm Định Mệnh", ["Ngôn tình", "Hợp đồng hôn nhân"], "Một đêm nhầm lẫn khiến hai người xa lạ ràng buộc với nhau."),
    ("DramaBox", "Mẹ Đơn Thân Trở Lại", ["Gia đình", "Báo thù"], "Sau 5 năm, người mẹ đơn thân trở về cùng con trai thiên tài."),
]

def make_video(out, seed, secs=30):
    # 3 cảnh 10s, mỗi cảnh 1 nguồn khác nhau để pHash có frame khác nhau / trùng nhau
    parts = [SRC[(seed + k) % len(SRC)] for k in range(3)]
    inputs, filt = [], []
    for i, s in enumerate(parts):
        inputs += ["-f", "lavfi", "-t", "10", "-i", (f"{s}:s=360x640:r=24" if "=" in s else f"{s}=s=360x640:r=24")]
        filt.append(f"[{i}:v]format=yuv420p,setsar=1[v{i}]")
    inputs += ["-f", "lavfi", "-t", str(secs), "-i", f"sine=f={300 + seed * 40}:r=44100"]
    filt.append("".join(f"[v{i}]" for i in range(3)) + "concat=n=3:v=1:a=0[v]")
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *inputs,
                    "-filter_complex", ";".join(filt), "-map", "[v]", "-map", "3:a",
                    "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", "-shortest", str(out)],
                   check=True)

VID.mkdir(exist_ok=True)
for m, (plat, title, tags, intro) in enumerate(MOVIES, 1):
    eps = []
    for e in range(1, 4):
        out = VID / f"m{m}_ep{e}.mp4"
        if not out.exists():
            make_video(out, m + e)
        eps.append({"ep": e, "url": str(out.resolve()), "headers": {}})
    meta = {"platform": plat, "title": title, "tags": tags, "intro": intro, "episodes": eps}
    (ROOT / f"meta_m{m}.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
    print("OK", f"meta_m{m}.json", title)
