"""Chạy liên tục theo vòng: lấy N phim not_yet (chia máy theo content_id) -> soi -> (tùy chọn) đẩy production.

    python samples/run_loop.py --id-div 4 --id-mod 0 --hl en --size 100 [--max-rounds 1] [--push] [--batch|--no-batch]
                               [--forever --idle-hours 4] [--retry-errors] [--max-429 50] [--max-error-rate 0.2] [-- <tham số thêm cho run>]

- Phim đã quét hoặc đã lỗi trong DB được bỏ qua (fetch --skip-errors) nên vòng lặp không lấy lại mãi.
  --retry-errors: mỗi phim lỗi được thử lại đúng 1 lần (xóa khỏi rc_error trước khi fetch vòng sau).
- Tự DỪNG (thoát mã 2, in "!!! DỪNG: ...") khi: fetch/run lỗi hoặc thiếu file kết quả; hết hạn mức ngày
  của Gemini (PerDay); quá nhiều 429; tỉ lệ phim lỗi trong vòng > --max-error-rate (vòng đó KHÔNG đẩy; bỏ qua với lượt dưới 20 phim);
  đẩy production không báo "Xong: N thành công, 0 lỗi".
- Phim NetShort bị "chỉ lấy được x/y tập" (chưa risk) được quét lại chậm (BROWSER_TABS=1, BROWSER_GAP=4)
  trước khi đẩy; vẫn thiếu thì dừng, không đẩy. Nên đặt luôn BROWSER_TABS=1, BROWSER_GAP=4 trong .env.
- Bỏ --id-div/--id-mod: quét mọi phim (có --hl thì chỉ lấy từ contents, không lấy movie-running).
- Hết phim not_yet -> thoát mã 0; với --forever thì nghỉ --idle-hours giờ rồi lấy phim lại, lặp mãi.
  Khi đó vòng không có phim nào để đẩy, nếu ít hơn --size phim hoặc phần lớn không có tập miễn phí, không
  bị tính là lỗi. Trước khi nghỉ có kiểm tra mẫu: phim từng quét được mà giờ cũng không lấy được tập -> DỪNG.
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


PRICE = {"in": 0.125, "out": 0.75, "cache_read": 0.025}  # USD / 1 triệu token, giá Batch gemini-3.1-flash-lite (cache: ước 10% giá thường)


def round_cost(rows):
    """Chi phí token (USD) đã phát sinh cho các phim của vòng này, đọc từ DB (rc_episode.result.usage)."""
    import json
    try:
        db = sqlite3.connect(C.DB_PATH, timeout=30)
        q = f"SELECT result FROM rc_episode WHERE row IN ({','.join('?' * len(rows))})"
        tot = 0.0
        for (res,) in db.execute(q, list(rows)):
            u = (json.loads(res) if res else {}).get("usage") or {}
            tot += sum(u.get(k, 0) * v for k, v in PRICE.items()) / 1e6
        db.close()
        return tot
    except Exception:
        return 0.0


def sh(args, log_path, watch=None):
    """Chạy `python -m rulecheck ...`, in ra màn hình và ghi log. -> (mã thoát, toàn bộ output)."""
    cmd = [sys.executable, "-W", "ignore", "-m", "rulecheck", *args]
    print("$", " ".join(args), flush=True)
    buf = []
    with open(log_path, "w", encoding="utf-8") as lf:
        p = subprocess.Popen(cmd, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             text=True, encoding="utf-8", errors="replace", bufsize=1)
        if watch:  # theo dõi chi phí trong lúc chạy: vượt trần thì dừng ngay
            rows, limit = watch
            over = []

            def guard():
                while p.poll() is None:
                    c = round_cost(rows)
                    if c > limit:
                        over.append(c)
                        print(f"!!! Chi phí vòng đã {c:.3f} USD > {limit} USD: dừng ngay", flush=True)
                        p.terminate()
                        return
                    time.sleep(20)
            import threading
            threading.Thread(target=guard, daemon=True).start()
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


# lỗi "không xem được" (không đẩy, không tính vào tỉ lệ lỗi): không có tập miễn phí, video quá dài,
# video YouTube khoá theo quốc gia (không cho xem ở Việt Nam; yt-dlp gợi ý dùng VPN/proxy)
UNWATCHABLE = ("Không lấy được tập miễn phí", "BỎ QUA: video dài", "use a VPN or a proxy",
               "not made this video available in your country")

# link trong danh sách phim sai: lỗi dữ liệu, không đẩy, không tính vào tỉ lệ lỗi (cần sửa link trong hệ thống)
BAD_LINK = ("không đúng dạng", "Không tìm thấy shortPlayId", "404 Client Error")


def summary(out, retried=()):
    """retried: phim đang thử lại lần cuối (đã lỗi ở lượt trước) -> lỗi lại thì tính "lỗi lại", không tính vào tỉ lệ lỗi."""
    c = {"risk": 0, "medium": 0, "safe": 0, "bị gỡ": 0, "không xem được": 0, "link sai": 0, "lỗi": 0, "tổng": 0, "lỗi lại": 0}
    with open(out, encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            if not r.get("row"):
                continue
            c["tổng"] += 1
            g = r.get("checking") or ""
            st = r.get("status") or ""
            if st.startswith("error") and ("concurrent_batches" in st or "RESOURCE_EXHAUSTED" in st):
                c["chờ batch"] = c.get("chờ batch", 0) + 1  # hết chỗ batch chung key: không đẩy, vòng sau thử lại
                c["tổng"] -= 1
            elif st.startswith("error") and "DeadLinkError" in st:
                c["bị gỡ"] += 1  # link chết / phim bị gỡ: vẫn đẩy là risk, không tính là lỗi
            elif st.startswith("error") and any(x in st for x in UNWATCHABLE):
                c["không xem được"] += 1  # không có tập miễn phí / video quá dài / khoá vùng: không đẩy, không tính là lỗi
                c["tổng"] -= 1
            elif st.startswith("error") and any(x in st for x in BAD_LINK):
                c["link sai"] += 1  # link trong danh sách sai (trang chủ, trang tìm kiếm, sai mẫu, 404): lỗi dữ liệu
                c["tổng"] -= 1
            elif st.startswith("error") and int(r["row"]) in retried:
                c["lỗi lại"] += 1
                c["tổng"] -= 1
            elif st.startswith("error"):
                c["lỗi"] += 1
            elif "Sexual" in g:
                c["risk"] += 1
            elif "violent" in g.lower():
                c["medium"] += 1
            else:
                c["safe"] += 1
    return c


PARTIAL = re.compile(r"\[dòng (\d+)\][^\n]*chỉ lấy được")


def rescan_partial(base, inp, out, text, batch, extra):
    """NetShort đôi khi chỉ trả một phần danh sách tập (mở trang quá nhanh) -> nhãn bị nhẹ đi.
    Quét lại các phim đó (trừ phim đã risk: xem thêm tập không làm nhẹ đi) sau khi bỏ danh sách tập
    đã lưu (work/r<row> chuyển sang work_partial_bak/), rồi ghép kết quả mới vào out.
    -> số phim vẫn thiếu tập sau khi quét lại (0 = ổn)."""
    import os
    import shutil
    rows = {int(x) for x in PARTIAL.findall(text)}
    if not rows:
        return 0
    with open(out, encoding="utf-8-sig", newline="") as f:
        res = list(csv.DictReader(f))
    redo = {int(r["row"]) for r in res if int(r["row"]) in rows and "Sexual" not in (r.get("checking") or "")}
    print(f"Vòng: {len(rows)} phim thiếu tập, quét lại {len(redo)} phim chưa risk", flush=True)
    if not redo:
        return 0
    bak = ROOT / "work_partial_bak"
    bak.mkdir(exist_ok=True)
    for r in redo:
        src = Path(C.WORK_DIR) / f"r{r}"
        if not src.is_absolute():
            src = ROOT / src
        if src.exists():
            dst = bak / f"r{r}_{time.strftime('%m%d%H%M%S')}"
            shutil.move(str(src), str(dst))
    with open(inp, encoding="utf-8-sig", newline="") as f:
        rd = csv.DictReader(f)
        sub = [r for r in rd if int(r["row"]) in redo]
        fields = rd.fieldnames
    rinp, rout = Path(f"{base}_redo.csv"), Path(f"{base}_redo_out.csv")
    with open(rinp, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(sub)
    env = {**os.environ, "BROWSER_TABS": "1", "BROWSER_GAP": os.environ.get("BROWSER_GAP_SLOW", "4")}
    cmd = [sys.executable, "-W", "ignore", "-m", "rulecheck", "run", "--input", str(rinp),
           "--batch" if batch else "--no-batch", "--no-sync", "--output", str(rout), *extra]
    print("$", " ".join(cmd[4:]), "(BROWSER_TABS=1)", flush=True)
    with open(f"{base}_redo.log", "w", encoding="utf-8") as lf:
        p = subprocess.run(cmd, cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                           text=True, encoding="utf-8", errors="replace")
        lf.write(p.stdout)
    still = {int(x) for x in PARTIAL.findall(p.stdout)}
    if p.returncode != 0 or not rout.exists():
        return len(redo)
    with open(rout, encoding="utf-8-sig", newline="") as f:
        new = {r["row"]: r for r in csv.DictReader(f)}
    with open(out, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(res[0].keys()))
        w.writeheader()
        w.writerows(new.get(r["row"], r) for r in res)
    return len(still)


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


CANARY = ("dramabox", "reelshort", "netshort")  # nền tảng luôn kiểm tra mẫu trước khi nghỉ
CANARY_N = 4


def n_episodes(url):
    from rulecheck import resolvers
    return len(resolvers.resolve(url, 10).episodes)


def known_good(platform, n=CANARY_N):
    """Link các phim quét thành công gần nhất của 1 nền tảng."""
    db = sqlite3.connect(C.DB_PATH)
    try:
        return [u for (u,) in db.execute("SELECT url FROM rc_movie WHERE url LIKE ? ORDER BY updated_at DESC LIMIT ?",
                                         (f"%{platform}%", n))]
    finally:
        db.close()


def broken_platforms(wait=60):
    """Kiểm tra mẫu (không soi, không đẩy): lấy lại danh sách tập của vài phim từng quét được.
    Nền tảng nào KHÔNG lấy được tập ở mọi phim mẫu, cả khi thử lại sau `wait` giây -> coi là hỏng."""
    bad = []
    for pf in CANARY:
        urls = known_good(pf)
        if not urls:
            print(f"Kiểm tra mẫu {pf}: chưa có phim nào từng quét được, bỏ qua", flush=True)
            continue
        for attempt in range(2):
            ok = 0
            for u in urls:
                try:
                    ok += n_episodes(u) > 0
                except Exception as e:  # noqa: BLE001
                    print(f"  mẫu lỗi {u[:90]}: {type(e).__name__}: {str(e)[:120]}", flush=True)
            if ok or attempt:
                break
            time.sleep(wait)
        print(f"Kiểm tra mẫu {pf}: {ok}/{len(urls)} phim lấy được tập", flush=True)
        if not ok:
            bad.append(pf)
    return bad


def check_canary(k):
    bad = broken_platforms()
    if bad:
        stop(f"vòng {k}: phim từng quét được của {', '.join(bad)} giờ cũng không lấy được tập "
             "- có thể trang đã đổi hoặc mất mạng, không nghỉ chờ")


SMALL_ROUND = 20  # lượt ít phim hơn mức này không áp dụng --max-error-rate


def main():
    argv = sys.argv[1:]
    extra = argv[argv.index("--") + 1:] if "--" in argv else []
    argv = argv[:argv.index("--")] if "--" in argv else argv
    ap = argparse.ArgumentParser()
    ap.add_argument("--id-div", type=int, help="chia việc nhiều máy; bỏ trống = mọi phim")
    ap.add_argument("--id-mod", type=int)
    ap.add_argument("--hl", default="en", help="en = chỉ tiếng Anh; !en = mọi ngôn ngữ trừ tiếng Anh (mới nhất trước)")
    ap.add_argument("--size", type=int, default=100)
    ap.add_argument("--max-rounds", type=int, default=0, help="0 = tới khi hết phim")
    ap.add_argument("--forever", action="store_true", help="hết phim thì nghỉ --idle-hours rồi chạy lại, lặp mãi")
    ap.add_argument("--idle-hours", type=float, default=4)
    ap.add_argument("--push", action="store_true", help="đẩy production (--yes) sau mỗi vòng")
    ap.add_argument("--batch", action=argparse.BooleanOptionalAction, default=None,
                    help="dùng Batch API (rẻ 50%%, cần gói trả phí); mặc định theo DEFAULT_BATCH trong .env")
    ap.add_argument("--retry-errors", action="store_true", help="mỗi phim lỗi được thử lại đúng 1 lần")
    ap.add_argument("--max-429", type=int, default=50)
    ap.add_argument("--max-error-rate", type=float, default=0.2)
    ap.add_argument("--max-cost", type=float, default=0.5, help="USD/vòng: vượt thì dừng ngay, không đẩy vòng đó")
    a = ap.parse_args(argv)
    if (a.id_div is None) != (a.id_mod is None):
        ap.error("--id-div và --id-mod phải đi cùng nhau")
    split = ["--id-div", str(a.id_div), "--id-mod", str(a.id_mod)] if a.id_div else []

    runs = ROOT / "runs"
    runs.mkdir(exist_ok=True)
    stamp = time.strftime("%m%d_%H%M")
    k = 0
    total_cost = 0.0
    seen_cost = seen_films = 0  # các vòng trước: chi phí và số phim đã xem được
    while not a.max_rounds or k < a.max_rounds:
        k += 1
        t0 = time.time()
        base = runs / f"loop_{stamp}_{k}"
        inp, out = Path(f"{base}.csv"), Path(f"{base}_out.csv")
        if a.retry_errors:
            release_errors()
        rc, _ = sh(["fetch", "--limit", str(a.size), *split,
                    "--hl", a.hl, "--skip-errors", "-o", str(inp)], f"{base}_fetch.log")
        if rc != 0:
            stop(f"vòng {k}: fetch lỗi (mã {rc})")
        n = count(inp)
        if n == 0:
            if not a.forever:
                print(f"Vòng {k}: hết phim not_yet, xong.", flush=True)
                return
            check_canary(k)
            wake = time.strftime("%d/%m %H:%M", time.localtime(time.time() + a.idle_hours * 3600))
            print(f"--- Vòng {k}: {time.strftime('%d/%m %H:%M')} hết phim quét được, nghỉ {a.idle_hours:g} giờ, chạy lại lúc {wake}", flush=True)
            time.sleep(a.idle_hours * 3600)
            continue
        batch = C.DEFAULT_BATCH if a.batch is None else a.batch
        with open(inp, encoding="utf-8-sig", newline="") as f:
            rows = {int(r["row"]) for r in csv.DictReader(f) if r.get("row")}
        rc, text = sh(["run", "--input", str(inp), "--batch" if batch else "--no-batch", "--no-sync",
                       "--output", str(out), *extra],
                      f"{base}_run.log", watch=(rows, a.max_cost))
        if rc == 0 and out.exists() and "PerDay" not in text:
            left = rescan_partial(base, inp, out, text, batch, extra)
            if left:
                stop(f"vòng {k}: {left} phim vẫn thiếu tập sau khi quét lại chậm - không đẩy vòng này")
        cost = round_cost(rows)
        total_cost += cost
        if cost > a.max_cost:
            stop(f"vòng {k}: chi phí {cost:.3f} USD > {a.max_cost} USD - không đẩy vòng này")
        # chỉ chia cho phim đã xem được: phim bị gỡ / không có tập miễn phí / lỗi gần như không tốn token,
        # tính vào thì trung bình bị kéo xuống và vòng sau bình thường lại bị dừng nhầm
        c = summary(out, _retried) if out.exists() else None
        viewed = c["risk"] + c["medium"] + c["safe"] if c else 0
        if viewed:
            per = cost / viewed
            # lượt nhỏ (< SMALL_ROUND phim): vài phim nhiều tập là đủ vượt 1,5 lần, chỉ giữ chốt --max-cost
            if n >= SMALL_ROUND and seen_cost and per > 1.5 * seen_cost / seen_films:
                stop(f"vòng {k}: {per:.4f} USD/phim > 1,5 lần trung bình các vòng trước - không đẩy vòng này")
            seen_cost += cost
            seen_films += viewed
        if "PerDay" in text:
            stop(f"vòng {k}: hết hạn mức ngày của Gemini (PerDay) - chưa đẩy vòng này, chạy lại khi hạn mức reset")
        if rc != 0 or not out.exists():
            stop(f"vòng {k}: run lỗi (mã {rc}) hoặc thiếu {out.name}")
        # 429 "quá số batch đang chạy" (chung key 4 máy) đã được chờ và gửi lại -> không tính
        n429 = sum(1 for ln in text.splitlines() if re.search(r"\b429\b|RESOURCE_EXHAUSTED", ln)
                   and "concurrent_batches" not in ln and "batchGenerateContent" not in ln
                   and "đủ số batch chạy cùng lúc" not in ln)
        mins = (time.time() - t0) / 60
        print(f"=== Vòng {k}: {mins:.1f} phút | risk {c['risk']} / medium {c['medium']} / safe {c['safe']} | "
              f"bị gỡ {c['bị gỡ']} | không xem được {c['không xem được']} | link sai {c['link sai']} | lỗi {c['lỗi']}/{c['tổng']} (+{c['lỗi lại']} phim thử lại vẫn lỗi) | 429: {n429} | {cost:.3f} USD (tổng {total_cost:.2f}) | {out}", flush=True)
        if "PerDay" in text:
            stop(f"vòng {k}: hết hạn mức ngày của Gemini (PerDay) - chưa đẩy vòng này")
        if n429 > a.max_429:
            stop(f"vòng {k}: {n429} lỗi 429 (> {a.max_429}) - chưa đẩy vòng này")
        # không có gì để đẩy và (đuôi danh sách, hoặc phần lớn phim không có tập miễn phí) -> hết phim, không phải
        # sự cố; kiểm tra mẫu để chắc là code lấy tập không hỏng
        if a.forever and not viewed and not c["bị gỡ"] and (n < a.size or c["không xem được"] + c["link sai"] > n / 2):
            print(f"=== Vòng {k}: không có phim nào quét được ({n} phim), không đẩy", flush=True)
            check_canary(k)
            continue
        # lượt nhỏ (vd vài phim mới sau khi nghỉ): 1-2 phim lỗi đã quá 20% -> bỏ chốt này, phim lỗi vẫn không đẩy
        if n >= SMALL_ROUND and c["tổng"] and c["lỗi"] / c["tổng"] > a.max_error_rate:
            stop(f"vòng {k}: tỉ lệ lỗi {c['lỗi']}/{c['tổng']} > {a.max_error_rate:.0%} - không đẩy vòng này")
        if a.push:
            rc, text = sh(["push", "--input", str(inp), "--yes"], f"{base}_push.log")
            m = re.search(r"Xong: (\d+) thành công, (\d+) lỗi", text)
            if rc != 0 or not m or int(m.group(2)) > 0:
                stop(f"vòng {k}: đẩy production lỗi (mã {rc}, {m.group(0) if m else 'không thấy dòng Xong'})")
            print(f"=== Vòng {k}: đã đẩy {m.group(1)} phim lên production", flush=True)


if __name__ == "__main__":
    main()
