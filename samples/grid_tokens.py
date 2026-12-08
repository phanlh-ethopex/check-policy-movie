"""Ước lượng token ảnh đã chuẩn bị trong work/ (token ≈ rộng×cao/750 mỗi lưới)."""
import json, sys
from pathlib import Path
from PIL import Image
work = Path(sys.argv[1] if len(sys.argv) > 1 else "samples/work")
tot = {"frames": 0, "kept": 0, "flagged": 0, "g4": 0, "g6": 0, "tok": 0}
for pj in sorted(work.glob("r1[0-9]/ep*/payload.json")):
    p = json.loads(pj.read_text())
    tot["frames"] += p["n_frames"]; tot["kept"] += p["n_kept"]; tot["flagged"] += p["n_flagged"]
    tot["g4"] += len(p["flag_grids"]); tot["g6"] += len(p["confirm_grids"])
    for g in p["flag_grids"] + p["confirm_grids"]:
        w, h = Image.open(g).size
        tot["tok"] += round(w * h / 750)
print(tot)
