"""So điểm CLIP giữa torch CPU và OpenVINO trên cùng frame: python samples/bench_clip_compare.py ov:GPU [ov:CPU ...]
Trích frame (3s/frame, lọc trùng) từ samples/bench/vids/*.mp4 một lần, rồi chấm bằng từng thiết bị."""
import glob, os, sys, time, logging
sys.path.insert(0, '.')
logging.basicConfig(level=logging.WARNING)
from pathlib import Path
from rulecheck import config as C, frames as F
from rulecheck.prefilter import Prefilter, CLIP_RISK

root = Path("samples/bench/clipcmp")
paths = []
for i, v in enumerate(sorted(glob.glob("samples/bench/vids/*.mp4"))):
    d = root / f"ep{i:02d}"
    fr = sorted((d / "frames").glob("f_*.jpg")) if (d / "frames").exists() else []
    if not fr:
        F.extract_frames(Path(v), d)
    kept = F.dedup([(str(p), j * 3) for j, p in enumerate(sorted((d / "frames").glob("f_*.jpg")))])
    paths += [k["path"] for k in kept]
print("frame:", len(paths))


def scores(dev):
    C.CLIP_DEVICE = dev
    C.DISABLE_PREFILTER = False
    pf = Prefilter.__new__(Prefilter)
    pf._load_clip()
    pf._clip_scores(paths[:8])  # khởi động
    t = time.time(); s = pf._clip_scores(paths); w = time.time() - t
    flags = [{c for c in CLIP_RISK if x[c] >= C.CLIP_THRESHOLD} for x in s]
    return s, flags, w


base, bflags, bw = scores("cpu")
print(f"torch cpu: {bw:.1f}s ({len(paths) / bw:.1f} frame/s, 1 luồng), gắn cờ {sum(1 for f in bflags if f)}")
for dev in sys.argv[1:]:
    s, fl, w = scores(dev)
    diff = max(abs(a[c] - b[c]) for a, b in zip(s, base) for c in a)
    mism = sum(1 for a, b in zip(fl, bflags) if a != b)
    print(f"{dev}: {w:.1f}s ({len(paths) / w:.1f} frame/s), gắn cờ {sum(1 for f in fl if f)}, "
          f"frame khác cờ {mism}/{len(paths)}, lệch điểm lớn nhất {diff:.4f}")
