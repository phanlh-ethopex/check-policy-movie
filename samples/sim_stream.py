"""Mô phỏng 1 lô (không gọi Claude, không tải mạng) để so sánh cách chạy cũ (đợt chung) và mới (dây chuyền).
  STREAM=0 python samples/sim_stream.py   |   STREAM=1 python samples/sim_stream.py
Phim giả dùng video trong samples/bench/vids; tải giả có độ trễ mạng; batch giả có độ trễ."""
import json, os, random, re, sys, time, glob, shutil, threading
from pathlib import Path
ROOT = Path(__file__).parent
tag = "stream" if os.environ.get("STREAM", "1") == "1" else "waves"
SIM = ROOT / f"sim_{tag}"; shutil.rmtree(SIM, ignore_errors=True); SIM.mkdir()
os.environ.update(DB_PATH=str(SIM / "sim.db"), WORK_DIR=str(SIM / "work"), SHEET_ID="")
sys.path.insert(0, str(ROOT.parent))
from rulecheck import config as C, llm, pipeline, frames as F  # noqa: E402

vids = sorted(glob.glob(str(ROOT / "bench/vids/*.mp4")))
STOP = {101: 2, 103: 1, 105: 7, 107: 4}          # phim -> tập có Sexual clear (phim khác sạch)
NEPS = {101: 10, 102: 8, 103: 12, 104: 6, 105: 15, 106: 9, 107: 10, 108: 7}
rows = []
for r, n in NEPS.items():
    meta = {"platform": "sim", "title": f"Phim {r}", "tags": [], "intro": "",
            "episodes": [{"ep": i, "url": vids[(r + i) % len(vids)]} for i in range(1, n + 1)]}
    (SIM / f"{r}.json").write_text(json.dumps(meta))
    rows.append(f"{r},{SIM / f'{r}.json'},,Phim {r},en")
(SIM / "in.csv").write_text("row,url,free,title,locale\n" + "\n".join(rows) + "\n")

rnd = random.Random(7)
_dl = F.download
def slow_download(ep, out_dir):               # giả lập mạng: 2–8 s mỗi tập
    time.sleep(rnd.uniform(2, 8)); return _dl(ep, out_dir)
F.download = slow_download

def fake_call(p, model):
    row = int(re.search(r"/r(\d+)/", (p["flag_grids"] + p["confirm_grids"])[0]).group(1))
    f = [{"category": "sexual", "start": "00:03", "end": "00:06", "severity": "clear", "description": "x"}] \
        if STOP.get(row) == p["ep"] else []
    return {"findings": f, "uncertain": False, "usage": {"in": 1, "out": 1, "cache_read": 0, "cache_write": 0},
            "model": model, "final": True}
_B, _lock = {}, threading.Lock()
def fake_submit(items, model):
    with _lock:
        bid = f"b{len(_B)}"; _B[bid] = (items, time.time())
    return [bid]
def fake_wait(bid):                            # batch giả: 60 s + 0.3 s mỗi tập
    items, t0 = _B[bid]; time.sleep(max(0, t0 + 60 + 0.3 * len(items) - time.time()))
def fake_results(bid, model):
    for cid, p in _B[bid][0]:
        yield cid, fake_call(p, model)
llm.call, llm.submit, llm.wait, llm.results = fake_call, fake_submit, fake_wait, fake_results

t = time.time()
pipeline.main(["run", "--input", str(SIM / "in.csv"), "--workers", "5", "--no-sync"])
w = time.time() - t
import sqlite3
c = sqlite3.connect(str(SIM / "sim.db"))
res = {r: (chk, n) for r, chk, n in c.execute("select row, checking, n_eps from rc_movie")}
print(f"\n{tag}: {w:.0f}s, {len(_B)} batch, {sum(len(v[0]) for v in _B.values())} tập gửi Claude")
for r in sorted(res): print("  ", r, res[r], "dừng ở tập", STOP.get(r, "-"))
