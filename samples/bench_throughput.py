"""Đo throughput chuẩn bị tập (không Claude): python samples/bench_throughput.py <workers> [nhãn]
Dùng các file samples/bench/vids/*.mp4 như 'link' (ffmpeg copy cục bộ ~ tức thì)."""
import os, sys, time, shutil, logging, glob
sys.path.insert(0, '.')
K = int(sys.argv[1]); label = sys.argv[2] if len(sys.argv) > 2 else "run"
os.environ["WORKERS"] = str(K)
logging.basicConfig(level=logging.WARNING)
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from rulecheck import config as C, pipeline as P
from rulecheck.resolvers import Episode
vids = sorted(glob.glob("samples/bench/vids/*.mp4"))
root = Path(f"samples/bench/out_{label}_{K}"); shutil.rmtree(root, ignore_errors=True)
P.prefilter()._load_whisper()
t = time.time()
with ThreadPoolExecutor(K) as ex:
    res = list(ex.map(lambda a: P.prepare_episode(Episode(a[0] + 1, str(Path(a[1]).resolve())), root / f"ep{a[0]:02d}"),
                      enumerate(vids)))
w = time.time() - t
print(f"{label} workers={K}: {len(vids)} tập trong {w:.1f}s = {w / len(vids):.2f}s/tập; gắn cờ {sum(r['n_flagged'] for r in res)}/{sum(r['n_kept'] for r in res)}")
