"""Chạy liên tục theo vòng: lấy N phim not_yet (chia máy theo content_id) -> soi -> (tùy chọn) đẩy production.

    python samples/run_loop.py --id-div 4 --id-mod 0 --hl en --size 100 [--max-rounds 1] [--push] [--batch|--no-batch]
                               [--retry-errors] [--max-429 50] [--max-error-rate 0.2] [-- <tham số thêm cho run>]

- Phim đã quét hoặc đã lỗi trong DB được bỏ qua (fetch --skip-errors) nên vòng lặp không lấy lại mãi.
  --retry-errors: mỗi phim lỗi được thử lại đúng 1 lần (xóa khỏi rc_error trước khi fetch vòng sau).
- Tự DỪNG (thoát mã 2, in "!!! DỪNG: ...") khi: fetch/run lỗi hoặc thiếu file kết quả; hết hạn mức ngày
  của Gemini (PerDay); quá nhiều 429; tỉ lệ phim lỗi trong vòng > --max-error-rate (vòng đó KHÔNG đẩy);
  đẩy production không báo "Xong: N thành công, 0 lỗi".
- Hết phim not_yet -> thoát mã 0.
Log từng bước: runs/loop_<stamp>_<k>_{fetch,run,push}.log
"""
import argparse
import csv
import re
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from rulecheck import config as C  # noqa: E402  (nạp .env để biết DB_PATH)


def stop(reason):
    print(f"!!! DỪNG: {reason}", flush=True)
    sys.exit(2)


def sh(args, log_path):
    """Chạy `python -m rulecheck ...`, in ra màn hình và ghi log. -> (mã thoát, toàn bộ output)."""
    cmd = [sys.executable, "-W", "ignore", "-m", "rulecheck", *args]
    print("$", " ".join(args), flush=True)
    buf = []
    with open(log_path, "w", encoding="utf-8") as lf:
        p = subprocess.Popen(cmd, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             text=True, encoding="utf-8", errors="replace", bufsize=1)
        for line in p.stdout:
            sys.stdout.write(line)
            lf.write(line)
            buf.append(line)
            if "PerDay" in line:  # hết hạn mức ngày: thử lại vô ích, dừng ngay
                p.terminate()
                break
        p.wait()
    return p.returncode, "".join(buf)


def count(path):
    try:
        with open(path, encoding="utf-8-sig", newline="") as f:
            return sum(1 for r in csv.DictReader(f) if r.get("row"))
    except FileNotFoundError:
        return 0


def summary(out):
    c = {"risk": 0, "medium": 0, "safe": 0, "lỗi": 0, "tổng": 0}
    with open(out, encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            if not r.get("row"):
                continue
            c["tổng"] += 1
            g = r.get("checking") or ""
            if (r.get("status") or "").startswith("error"):
                c["lỗi"] += 1
            elif "Sexual" in g:
                c["risk"] += 1
            elif "violent" in g.lower():
                c["medium"] += 1
            else:
                c["safe"] += 1
    return c


_retried = set()


def release_errors():
    """--retry-errors: xóa khỏi rc_error các phim chưa thử lại lần nào -> fetch lấy lại đúng 1 lần."""
    db = sqlite3.connect(C.DB_PATH)
    try:
        rows = {r[0] for r in db.execute("SELECT row FROM rc_error")} - _retried
        if rows:
            db.executemany("DELETE FROM rc_error WHERE row=?", [(r,) for r in rows])
            db.commit()
            _retried.update(rows)
            print(f"Thử lại {len(rows)} phim lỗi trước đó", flush=True)
    except sqlite3.OperationalError:
        pass  # DB chưa có bảng (lần chạy đầu)
    finally:
        db.close()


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
    ap.add_argument("--batch", action=argparse.BooleanOptionalAction, default=None,
                    help="dùng Batch API (rẻ 50%%, cần gói trả phí); mặc định theo DEFAULT_BATCH trong .env")
    ap.add_argument("--retry-errors", action="store_true", help="mỗi phim lỗi được thử lại đúng 1 lần")
    ap.add_argument("--max-429", type=int, default=50)
    ap.add_argument("--max-error-rate", type=float, default=0.2)
    a = ap.parse_args(argv)

    runs = ROOT / "runs"
    runs.mkdir(exist_ok=True)
    stamp = time.strftime("%m%d_%H%M")
    k = 0
    while not a.max_rounds or k < a.max_rounds:
        k += 1
        t0 = time.time()
        base = runs / f"loop_{stamp}_{k}"
        inp, out = Path(f"{base}.csv"), Path(f"{base}_out.csv")
        if a.retry_errors:
            release_errors()
        rc, _ = sh(["fetch", "--limit", str(a.size), "--id-div", str(a.id_div), "--id-mod", str(a.id_mod),
                    "--hl", a.hl, "--skip-errors", "-o", str(inp)], f"{base}_fetch.log")
        if rc != 0:
            stop(f"vòng {k}: fetch lỗi (mã {rc})")
        n = count(inp)
        if n == 0:
            print(f"Vòng {k}: hết phim not_yet, xong.", flush=True)
            return
        batch = C.DEFAULT_BATCH if a.batch is None else a.batch
        rc, text = sh(["run", "--input", str(inp), "--batch" if batch else "--no-batch", "--no-sync",
                       "--output", str(out), *extra],
                      f"{base}_run.log")
        if "PerDay" in text:
            stop(f"vòng {k}: hết hạn mức ngày của Gemini (PerDay) - chưa đẩy vòng này, chạy lại khi hạn mức reset")
        if rc != 0 or not out.exists():
            stop(f"vòng {k}: run lỗi (mã {rc}) hoặc thiếu {out.name}")
        n429 = len(re.findall(r"\b429\b|RESOURCE_EXHAUSTED", text))
        c = summary(out)
        mins = (time.time() - t0) / 60
        print(f"=== Vòng {k}: {mins:.1f} phút | risk {c['risk']} / medium {c['medium']} / safe {c['safe']} | "
              f"lỗi {c['lỗi']}/{c['tổng']} | 429: {n429} | {out}", flush=True)
        if "PerDay" in text:
            stop(f"vòng {k}: hết hạn mức ngày của Gemini (PerDay) - chưa đẩy vòng này")
        if n429 > a.max_429:
            stop(f"vòng {k}: {n429} lỗi 429 (> {a.max_429}) - chưa đẩy vòng này")
        if c["tổng"] and c["lỗi"] / c["tổng"] > a.max_error_rate:
            stop(f"vòng {k}: tỉ lệ lỗi {c['lỗi']}/{c['tổng']} > {a.max_error_rate:.0%} - không đẩy vòng này")
        if a.push:
            rc, text = sh(["push", "--input", str(inp), "--yes"], f"{base}_push.log")
            m = re.search(r"Xong: (\d+) thành công, (\d+) lỗi", text)
            if rc != 0 or not m or int(m.group(2)) > 0:
                stop(f"vòng {k}: đẩy production lỗi (mã {rc}, {m.group(0) if m else 'không thấy dòng Xong'})")
            print(f"=== Vòng {k}: đã đẩy {m.group(1)} phim lên production", flush=True)


if __name__ == "__main__":
    main()
