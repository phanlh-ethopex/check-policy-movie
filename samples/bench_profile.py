"""Thời gian mỗi bước (tổng theo luồng) khi chạy song song: python samples/bench_profile.py <workers>"""
import os, sys, time, shutil, logging, glob, threading, collections
sys.path.insert(0, '.')
K = int(sys.argv[1]); os.environ["WORKERS"] = str(K)
logging.basicConfig(level=logging.WARNING)
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from rulecheck import pipeline as P, frames as F, prefilter as PF, subtitles as SUB
from rulecheck.resolvers import Episode
T = collections.Counter(); lock = threading.Lock()
def wrap(obj, name, key):
    f = getattr(obj, name)
    def g(*a, **k):
        t = time.time(); r = f(*a, **k)
        with lock: T[key] += time.time() - t
        return r
    setattr(obj, name, g)
for n in ("download", "extract_frames", "dedup", "extract_audio", "make_grids"): wrap(F, n, n)
pf = P.prefilter(); pf._load_whisper()
wrap(pf, "transcribe", "whisper"); wrap(pf.nude, "detect", "nudenet"); wrap(pf, "_clip_scores", "clip")
vids = sorted(glob.glob("samples/bench/vids/*.mp4")); root = Path(f"samples/bench/prof_{K}"); shutil.rmtree(root, ignore_errors=True)
t = time.time()
with ThreadPoolExecutor(K) as ex:
    list(ex.map(lambda a: P.prepare_episode(Episode(a[0] + 1, str(Path(a[1]).resolve())), root / f"ep{a[0]:02d}"), enumerate(vids)))
w = time.time() - t
print(f"workers={K} wall {w:.1f}s; tổng thời gian theo bước (giây-luồng):", {k: round(v, 1) for k, v in T.most_common()})
