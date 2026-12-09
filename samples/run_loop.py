"""Chạy liên tục theo vòng: lấy N phim not_yet (chia máy theo content_id) -> soi -> (tùy chọn) đẩy production.

    python samples/run_loop.py --id-div 4 --id-mod 0 --hl en --size 100 [--max-rounds 1] [--push] [-- <tham số thêm cho run>]

Dừng khi endpoint hết phim (CSV vòng mới rỗng) hoặc đủ --max-rounds.
Phim đã quét hoặc đã lỗi trong DB được bỏ qua (fetch --skip-errors) nên vòng lặp không lấy lại mãi.
"""
import argparse
import csv
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def sh(args):
    print("$", " ".join(args), flush=True)
    return subprocess.run([sys.executable, "-W", "ignore", "-m", "rulecheck", *args], cwd=ROOT).returncode


def count(path):
    try:
        with open(path, encoding="utf-8-sig", newline="") as f:
            return sum(1 for r in csv.DictReader(f) if r.get("row"))
    except FileNotFoundError:
        return 0


def summary(out):
    c = {"risk": 0, "medium": 0, "safe": 0, "lỗi": 0}
    with open(out, encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            g = r.get("checking") or ""
            if not (r.get("status") or "").startswith("done"):
                c["lỗi"] += 1
            elif "Sexual" in g:
                c["risk"] += 1
            elif "violent" in g:
                c["medium"] += 1
            else:
                c["safe"] += 1
    return c


def main():
    argv = sys.argv[1:]
    extra = argv[argv.index("--") + 1:] if "--" in argv else []
    argv = argv[:argv.index("--")] if "--" in argv else argv
    ap = argparse.ArgumentParser()
    ap.add_argument("--id-div", type=int, required=True)
    ap.add_argument("--id-mod", type=int, required=True)
    ap.add_argument("--hl", default="en")
    ap.add_argument("--size", type=int, default=100)
    ap.add_argument("--max-rounds", type=int, default=0, help="0 = tới khi hết phim")
    ap.add_argument("--push", action="store_true", help="đẩy production (--yes) sau mỗi vòng")
    a = ap.parse_args(argv)

    runs = ROOT / "runs"
    runs.mkdir(exist_ok=True)
    stamp = time.strftime("%m%d_%H%M")
    k = 0
    while not a.max_rounds or k < a.max_rounds:
        k += 1
        t0 = time.time()
        inp = runs / f"loop_{stamp}_{k}.csv"
        out = runs / f"loop_{stamp}_{k}_out.csv"
        if sh(["fetch", "--limit", str(a.size), "--id-div", str(a.id_div), "--id-mod", str(a.id_mod),
               "--hl", a.hl, "--skip-errors", "-o", str(inp)]) != 0:
            sys.exit(f"Vòng {k}: fetch lỗi, dừng")
        n = count(inp)
        if n == 0:
            print(f"Vòng {k}: hết phim not_yet, xong.", flush=True)
            break
        if sh(["run", "--input", str(inp), "--no-batch", "--no-sync", "--output", str(out), *extra]) != 0:
            print(f"Vòng {k}: run trả lỗi, vẫn xuất kết quả đã có", flush=True)
        pushed = "không đẩy"
        if a.push:
            pushed = "đẩy OK" if sh(["push", "--input", str(inp), "--yes"]) == 0 else "đẩy LỖI"
        print(f"=== Vòng {k}: {n} phim, {summary(out)}, {pushed}, {(time.time() - t0) / 60:.1f} phút -> {out}",
              flush=True)


if __name__ == "__main__":
    main()
