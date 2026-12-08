"""Chạy lô PHIM THẬT (mạng thật) nhưng Claude giả lập (batch trễ 90 s) để so sánh cách chạy cũ/mới.
  STREAM=0|1 python samples/sim_real.py samples/sim_real_in.csv"""
import os, re, sys, time, shutil, threading
from pathlib import Path
ROOT = Path(__file__).parent
tag = "stream" if os.environ.get("STREAM", "1") == "1" else "waves"
SIM = ROOT / f"simreal_{tag}"; shutil.rmtree(SIM, ignore_errors=True); SIM.mkdir()
os.environ.update(DB_PATH=str(SIM / "sim.db"), WORK_DIR=str(SIM / "work"), SHEET_ID="")
sys.path.insert(0, str(ROOT.parent))
from rulecheck import config as C, llm, pipeline  # noqa: E402
STOP_EP = 2  # mọi phim có row chẵn: tập 2 là Sexual clear -> dừng; row lẻ: sạch
def fake_call(p, model):
    row = int(re.search(r"/r(\d+)/", (p["flag_grids"] + p["confirm_grids"])[0]).group(1))
    f = [{"category": "sexual", "start": "00:03", "end": "00:06", "severity": "clear", "description": "x"}] \
        if row % 2 == 0 and p["ep"] == STOP_EP else []
    return {"findings": f, "uncertain": False, "usage": {"in": 1, "out": 1, "cache_read": 0, "cache_write": 0},
            "model": model, "final": True}
_B, _lock = {}, threading.Lock()
def fake_submit(items, model):
    with _lock:
        bid = f"b{len(_B)}"; _B[bid] = (items, time.time())
    return [bid]
def fake_wait(bid):
    items, t0 = _B[bid]; time.sleep(max(0, t0 + 90 - time.time()))
def fake_results(bid, model):
    for cid, p in _B[bid][0]:
        yield cid, fake_call(p, model)
llm.call, llm.submit, llm.wait, llm.results = fake_call, fake_submit, fake_wait, fake_results
t = time.time()
pipeline.main(["run", "--input", sys.argv[1], "--free", "9", "--workers", "5", "--no-sync"])
import sqlite3
c = sqlite3.connect(str(SIM / "sim.db"))
print(f"\n{tag}: {time.time() - t:.0f}s, {len(_B)} batch, {sum(len(v[0]) for v in _B.values())} tập gửi Claude")
for r in c.execute("select row, checking, n_eps from rc_movie order by row"): print("  ", r)
for r in c.execute("select row, substr(error,1,120) from rc_error"): print("   LỖI", r)
