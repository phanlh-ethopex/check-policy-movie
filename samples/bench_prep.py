"""Đo thời gian từng bước chuẩn bị 1 tập (không gọi Claude). Dùng: python samples/bench_prep.py <thư mục có ep.mp4>"""
import sys, time, json, shutil, logging
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
logging.basicConfig(level=logging.WARNING)
from rulecheck import frames as F, prefilter as P, config as C

d = Path(sys.argv[1]); video = d / "ep.mp4"
T = {}
def tick(k, t0): T[k] = round(time.time() - t0, 2)
t = time.time(); pf = P.Prefilter(); pf._load_whisper(); tick("load_models", t)
shutil.rmtree(d / "frames", ignore_errors=True)
t = time.time(); frames = F.extract_frames(video, d); tick("extract_frames", t)
t = time.time(); kept = F.dedup(frames); tick("dedup", t)
t = time.time(); audio = F.extract_audio(video, d); tick("extract_audio", t)
t = time.time(); segs = pf.transcribe(audio); tick("whisper", t)
for it in kept: it["reasons"] = []
t = time.time()
nud = [pf.nude.detect(it["path"]) for it in kept]; tick("nudenet", t)
t = time.time(); cs = pf._clip_scores([k["path"] for k in kept]); tick("clip", t)
pf.flag(kept, segs); fl, rest = pf.select(kept)
print(json.dumps({"frames": len(frames), "kept": len(kept), "flagged": len(fl),
                  "words": sum(len(s["text"].split()) for s in segs), **T}))
print(" | ".join(s["text"] for s in segs)[:600])
