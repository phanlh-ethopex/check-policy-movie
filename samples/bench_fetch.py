"""Tải bộ video mẫu cho bench: python samples/bench_fetch.py <csv> <n_reelshort> <n_netshort> <eps/phim>
-> samples/bench/vids/*.mp4 (bỏ qua nếu đã có)."""
import csv, logging, shutil, sys
sys.path.insert(0, '.')
from pathlib import Path
from dotenv import load_dotenv
load_dotenv()
from rulecheck import frames as F, resolvers as R

logging.basicConfig(level=logging.WARNING)
src, n_rs, n_ns, k = sys.argv[1], int(sys.argv[2]), int(sys.argv[3]), int(sys.argv[4])
out = Path("samples/bench/vids"); out.mkdir(parents=True, exist_ok=True)
tmp = Path("samples/bench/_dl")
rows = list(csv.DictReader(open(src, encoding="utf-8-sig")))
want = {"reelshort": n_rs, "netshort": n_ns}
for r in rows:
    plat = next((p for p in want if p in r["url"]), None)
    if not plat or want[plat] <= 0:
        continue
    try:
        m = R.resolve(r["url"], limit=k)
        got = 0
        for ep in m.episodes[:k]:
            dst = out / f"{plat}_{r['row']}_ep{ep.ep:02d}.mp4"
            if not dst.exists():
                d = tmp / f"{r['row']}_{ep.ep}"; d.mkdir(parents=True, exist_ok=True)
                shutil.move(str(F.download(ep, d)), dst)
            got += 1
        print(plat, r["row"], "tập:", got)
        want[plat] -= 1
    except Exception as e:
        print("bỏ", r["row"], e)
shutil.rmtree(tmp, ignore_errors=True)
print("tổng file:", len(list(out.glob("*.mp4"))))
