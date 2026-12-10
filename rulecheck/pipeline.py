"""Điều phối toàn bộ pipeline.

  python -m rulecheck run --rows 5,7-9 --free 10            # đọc URL cột D, gọi API thường
  python -m rulecheck run --rows 5-40 --free 10 --batch     # Batch API (rẻ ~50%)
  python -m rulecheck run --url <URL> --free 10 --no-sync   # thử 1 phim, không ghi Sheet
  python -m rulecheck run --meta meta.json --row 12         # tự cung cấp danh sách tập
  python -m rulecheck run --input movies.csv                # nhiều phim từ CSV (row,url,free) -> movies_results.csv
  python -m rulecheck run --input movies.csv --workers 5    # 5 phim song song
  python -m rulecheck export -o results.csv                 # xuất kết quả trong DB ra CSV
  python -m rulecheck collect                               # lấy kết quả batch còn dở
  python -m rulecheck sync                                  # đẩy các dòng chưa ghi lên Sheet
"""
import argparse
import csv
import json
import time
from concurrent.futures import TimeoutError as FutTimeout
import logging
import shutil
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import config as C
from . import frames as F
from . import llm
from . import resolvers as R
from . import subtitles as SUB
from .store import Store

log = logging.getLogger("pipeline")


def _rm(path):
    """Xóa file tạm; trên Windows file còn bị luồng khác mở thì bỏ qua thay vì làm sập cả lô."""
    try:
        Path(path).unlink(missing_ok=True)
    except OSError as e:
        log.warning("Không xóa được %s (bỏ qua): %s", path, e)
_pf = None
_pf_lock = threading.Lock()


def prefilter():
    """Nạp NudeNet/CLIP/Whisper 1 lần, các luồng dùng chung."""
    global _pf
    with _pf_lock:
        if _pf is None:
            from .prefilter import Prefilter
            _pf = Prefilter()
    return _pf


def read_input(path, default_free=None):
    """CSV cột row,url,free (free để trống = dùng --free). url là link nền tảng hoặc file meta .json."""
    out = []
    with open(path, encoding="utf-8-sig", newline="") as f:
        for i, r in enumerate(csv.DictReader(f), 1):
            r = {(k or "").strip().lower(): (v or "").strip() for k, v in r.items()}
            url = r.get("url", "")
            if not url or url.startswith("#"):
                continue
            row = int(r["row"]) if r.get("row") else i
            free = int(r["free"]) if r.get("free") else default_free
            if url.lower().endswith(".json"):
                meta = url if Path(url).is_absolute() else str(Path(path).parent / url)
                out.append((row, None, meta, free))
            else:
                out.append((row, url, None, free))
    return out


EXPORT_COLS = ["row", "url", "general", "checking", "review", "n_eps",
               "tokens_in", "tokens_out", "status"]


def export(store, out_path, rows=None):
    """Ghi CSV UTF-8 có BOM (Excel đọc đúng tiếng Việt); cột general/checking/review = F/G/H."""
    n = 0
    with open(out_path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(EXPORT_COLS)
        for row, url, gen, chk, rev, n_eps, usage, err in store.export_rows(rows):
            u = json.loads(usage) if usage else {}
            status = (f"error: {err}" if err else
                      "NEED_REVIEW" if "cần người xem lại" in (rev or "") else "done")
            w.writerow([row, url, gen, chk, rev, n_eps,
                        u.get("in", 0) + u.get("cache_read", 0) + u.get("cache_write", 0) if u else "",
                        u.get("out", "") if u else "", status])
            n += 1
    log.info("Đã xuất %d dòng ra %s", n, out_path)


def parse_rows(s):
    out = []
    for part in s.split(","):
        part = part.strip()
        if "-" in part:
            a, b = part.split("-")
            out += range(int(a), int(b) + 1)
        elif part:
            out.append(int(part))
    return sorted(set(out))


# ---------- chuẩn bị (cục bộ, không tốn token) ----------
_dir_locks, _dir_locks_lock = {}, threading.Lock()


def _dir_lock(path):
    """Khóa theo thư mục phim: các 'tập' YouTube dùng chung 1 file video/phụ đề gốc."""
    with _dir_locks_lock:
        return _dir_locks.setdefault(str(path), threading.Lock())


def fetch_episode(e, ed: Path):
    """Phần chờ mạng của 1 tập: tải video (+ phụ đề có sẵn), hoặc chụp khung qua trình duyệt.
    -> dict cho process_episode; {"payload": ...} nếu tập đã chuẩn bị từ trước."""
    pj = ed / "payload.json"
    if pj.exists():
        return {"payload": json.loads(pj.read_text(encoding="utf-8"))}
    ed.mkdir(parents=True, exist_ok=True)
    kind = getattr(e, "kind", "stream")
    if kind == "browser_frames":
        # video mã hóa riêng: trình phát của trang hiển thị, ta chụp khung mỗi FRAME_INTERVAL giây
        from .browser import video_frames
        frames = video_frames(e.url, ed / "frames", C.FRAME_INTERVAL, C.FRAME_WIDTH)
        return {"frames": frames, "video": None, "segs": [], "source": "không có (chỉ phụ đề in trên hình)"}
    with (_dir_lock(ed.parent) if kind == "youtube" else _nolock()):
        video = F.download(e, ed)
        segs = SUB.load(e, ed)  # phụ đề có sẵn của nền tảng (None = không có -> Whisper)
    return {"video": video, "segs": segs, "source": "subs"}


class _nolock:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def process_episode(e, ed: Path, got):
    """Phần nặng CPU của 1 tập: trích khung, lọc trùng, Whisper, lọc sơ bộ, ghép lưới."""
    if "payload" in got:
        return got["payload"]
    pf = prefilter()
    shared = getattr(e, "kind", "stream") == "youtube"  # video gốc dùng chung cho nhiều "tập"
    video, segs, source, audio = got["video"], got["segs"], got["source"], None
    if video is None:
        frames = got["frames"]
    else:
        frames = F.extract_frames(video, ed, e.start, e.end)
    kept = F.dedup(frames)
    if segs is None:  # không có phụ đề -> Whisper
        audio = F.extract_audio(video, ed, e.start, e.end)
    if video and not shared and not C.KEEP_RAW:
        _rm(video)  # đã có khung + âm thanh -> xóa video ngay, đỡ chiếm ổ đĩa
    if segs is None:
        segs, source = pf.transcribe(audio), "whisper"
    for s in segs:  # đưa mốc lời thoại về thời gian của video gốc
        s["start"] += e.start or 0
        s["end"] += e.start or 0
    pf.flag(kept, segs)
    flagged, rest = pf.select(kept)
    fg = F.make_grids(flagged, C.FLAG_COLS, C.FLAG_ROWS, C.FLAG_TILE_W, ed / "flag")
    cg = F.make_grids(rest, C.CONFIRM_COLS, C.CONFIRM_ROWS, C.CONFIRM_TILE_W, ed / "confirm")
    payload = {
        "ep": e.ep, "duration": F.mmss(len(frames) * C.FRAME_INTERVAL),
        "span": [F.mmss(e.start), F.mmss(e.end)] if e.start is not None else None,
        "n_frames": len(frames), "n_kept": len(kept), "n_flagged": len(flagged),
        "flag_summary": pf.summary(flagged), "flag_grids": fg, "confirm_grids": cg,
        "transcript": pf.format_transcript(segs), "transcript_source": source,
    }
    (ed / "payload.json").write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    if not C.KEEP_RAW:
        if video and not shared:
            _rm(video)
        shutil.rmtree(ed / "frames", ignore_errors=True)
        if audio:
            _rm(Path(audio))
    log.info("  Tập %s: %d frame -> %d sau lọc trùng, %d gắn cờ -> %d lưới 4x4 + %d lưới 6x6, lời thoại: %s",
             e.ep, len(frames), len(kept), len(flagged), len(fg), len(cg), source)
    return payload


def prepare_episode(e, ed: Path):
    return process_episode(e, ed, fetch_episode(e, ed))


def _stop_here(man, p, on_episode):
    """Gọi on_episode(payload); nếu trả True thì cắt manifest tại tập này."""
    if on_episode and on_episode(man["row"], p):
        man["stopped_at"] = p["ep"]
        log.info("Dòng %s: tập %s đã có vi phạm -> dừng, bỏ qua %d tập sau",
                 man["row"], p["ep"], man["n_free"] - len(man["episodes"]))
        return True
    return False


def prepare_movie(row, url=None, meta=None, free=None, on_episode=None):
    """on_episode(row, payload) -> True để dừng sớm (--stop-on-first): chuẩn bị và soi
    lần lượt từng tập, không tải các tập sau tập vi phạm."""
    wd = Path(C.WORK_DIR) / f"r{row}"
    mp = wd / "manifest.json"
    if mp.exists():
        full = json.loads(mp.read_text(encoding="utf-8"))
        full.setdefault("n_free", len(full["episodes"]))
        if not on_episode:
            return full
        man = {**full, "episodes": []}
        for p in full["episodes"]:
            man["episodes"].append(p)
            if _stop_here(man, p, on_episode):
                break
        return man
    movie = R.load_manual(meta) if meta else R.resolve(url, free)
    eps = movie.episodes[:free] if free else movie.episodes
    if not eps:
        raise RuntimeError("Không lấy được tập miễn phí nào. Kiểm tra resolver hoặc dùng --meta.")
    log.info("Dòng %s: %s (%s) – %d tập miễn phí", row, movie.title, movie.platform, len(eps))
    man = {"row": row, "url": url or meta, "title": movie.title, "platform": movie.platform,
           "tags": movie.tags, "general": R.general_text(movie), "n_free": len(eps),
           "episodes": []}
    _want_translation(movie, row)
    try:
        for e in eps:
            p = prepare_episode(e, wd / f"ep{e.ep:03d}")
            man["episodes"].append(p)
            if _stop_here(man, p, on_episode):
                return man  # không ghi manifest dở dang: lần chạy đủ sau sẽ chuẩn bị nốt
    finally:
        if not C.KEEP_RAW:
            _rm(wd / "source.mp4")  # video gốc YouTube
    wd.mkdir(parents=True, exist_ok=True)
    mp.write_text(json.dumps(man, ensure_ascii=False, indent=1), encoding="utf-8")
    return man


def _resolve_movie(row, url, meta, free):
    """-> (man, việc cần làm). Đã có manifest đầy đủ thì dùng luôn payload, khỏi tải lại."""
    wd = Path(C.WORK_DIR) / f"r{row}"
    mp = wd / "manifest.json"
    if mp.exists():
        full = json.loads(mp.read_text(encoding="utf-8"))
        full.setdefault("n_free", len(full["episodes"]))
        return {**full, "episodes": []}, list(full["episodes"])
    movie = R.load_manual(meta) if meta else R.resolve(url, free)
    eps = movie.episodes[:free] if free else movie.episodes
    if not eps:
        raise RuntimeError("Không lấy được tập miễn phí nào. Kiểm tra resolver hoặc dùng --meta.")
    log.info("Dòng %s: %s (%s) – %d tập miễn phí", row, movie.title, movie.platform, len(eps))
    man = {"row": row, "url": url or meta, "title": movie.title, "platform": movie.platform,
           "tags": movie.tags, "general": R.general_text(movie), "n_free": len(eps), "episodes": []}
    _want_translation(movie, row)
    return man, list(eps)


class _PriorityPool:
    """Nhóm luồng có ưu tiên: số nhỏ chạy trước. Future bị hủy trước khi chạy thì bỏ qua."""

    def __init__(self, n, name):
        import itertools
        import queue
        self.q, self.seq = queue.PriorityQueue(), itertools.count()
        self.threads = [threading.Thread(target=self._loop, name=f"{name}{i + 1}", daemon=True)
                        for i in range(max(1, n))]
        for t in self.threads:
            t.start()

    def submit(self, prio, fn, *args):
        from concurrent.futures import Future
        fut = Future()
        self.q.put((prio, next(self.seq), fn, args, fut))
        return fut

    def _loop(self):
        while True:
            prio, _, fn, args, fut = self.q.get()
            if fn is None:
                return
            if not fut.set_running_or_notify_cancel():
                continue
            try:
                fut.set_result(fn(*args))
            except BaseException as e:
                fut.set_exception(e)

    def shutdown(self):
        for _ in self.threads:
            self.q.put(((float("inf"),), next(self.seq), None, (), None))


def _drop_video(r):
    """Xóa video của 1 tập đã tải nhưng sẽ không xử lý (không đụng file YouTube dùng chung)."""
    v = r.get("video") if isinstance(r, dict) else None
    if v and not C.KEEP_RAW and Path(v).name == "ep.mp4":
        _rm(Path(v))


def run_stream(targets, store):
    """Batch API + dừng sớm, chạy kiểu dây chuyền (không có rào chắn chung giữa các phim):
    - mỗi phim tự đi: chuẩn bị đợt -> gửi batch riêng -> chờ -> dừng hoặc sang đợt sau;
      phim này chờ batch thì máy vẫn chuẩn bị phim khác.
    - tách luồng: IO_WORKERS luồng tải (chờ mạng) và WORKERS luồng xử lý (nặng CPU),
      tập sau được tải trong lúc tập trước đang xử lý.
    - trong lúc chờ batch, chuẩn bị trước đợt sau với ưu tiên thấp (chỉ dùng phần máy rảnh);
      phim dừng thì phần chưa chạy bị hủy. Không tốn thêm token, vẫn giảm 50% của batch."""
    io = _PriorityPool(C.IO_WORKERS, "tải-")
    cpu = _PriorityPool(C.WORKERS, "xử lý-")
    gate = threading.Semaphore(C.MOVIES_IN_FLIGHT)

    def prep(item, ed, prio):
        """-> Future(payload): tải ở nhóm IO, xong thì xếp hàng xử lý ở nhóm CPU (cùng mức ưu tiên)."""
        from concurrent.futures import Future
        if isinstance(item, dict):  # đã chuẩn bị từ lần chạy trước
            f = Future(); f.set_result(item)
            return f
        out = Future()

        def relay(src):
            """Chuyển kết quả src -> out (out có thể đã bị hủy khi phim dừng: bỏ qua)."""
            if out.done():
                return
            try:
                if src.cancelled():
                    out.cancel()
                elif src.exception():
                    out.set_exception(src.exception())
                else:
                    out.set_result(src.result())
            except Exception:  # out vừa bị hủy ở luồng khác
                pass

        def fetched(g):
            if out.done() and not g.cancelled() and not g.exception():
                _drop_video(g.result())  # tập đã bị hủy (phim dừng sớm) mà video vừa tải xong -> xóa ngay
            if out.done() or g.cancelled() or g.exception():
                return relay(g)
            out._inner = cpu.submit(prio, process_episode, item, ed, g.result())
            out._inner.add_done_callback(relay)
        out._outer = io.submit(prio, fetch_episode, item, ed)
        out._outer.add_done_callback(fetched)
        return out

    def cancel(f):
        for x in (f, getattr(f, "_outer", None), getattr(f, "_inner", None)):
            if x is not None:
                x.cancel()

    def drive(t):
        row, url, meta, free = t
        threading.current_thread().name = f"dòng {row}"
        with gate:
            try:
                man, todo = _resolve_movie(row, url, meta, free)
            except Exception as e:
                log.error("Dòng %s chuẩn bị lỗi: %s", row, e)
                store.put_error(row, url or meta, f"{type(e).__name__}: {e}")
                return None
            full = not todo or isinstance(todo[0], dict)
            size = max(C.WAVE_SIZE, -(-len(todo) // max(C.MAX_WAVES, 1)))
            if size > C.WAVE_SIZE:
                log.info("Dòng %s: %d tập -> %d tập/đợt (tối đa %d đợt)", row, len(todo), size, C.MAX_WAVES)
            wd = Path(C.WORK_DIR) / f"r{row}"
            ep_of = lambda it: it["ep"] if isinstance(it, dict) else it.ep
            futs, wave = {}, 0

            def want(items, spec):
                for it in items:
                    k = ep_of(it)
                    if k not in futs:
                        futs[k] = prep(it, wd / f"ep{k:03d}", (1 if spec else 0, wave, row))

            try:
                while todo:
                    wave += 1
                    batch, todo = todo[:size], todo[size:]
                    want(batch, False)
                    try:
                        # ưu tiên tốc độ: 1 đợt chuẩn bị quá MOVIE_WAVE_TIMEOUT giây thì bỏ qua phim, tổng hợp sau
                        end = time.time() + C.MOVIE_WAVE_TIMEOUT if C.MOVIE_WAVE_TIMEOUT > 0 else None
                        payloads = [futs[ep_of(it)].result(timeout=None if end is None else max(1, end - time.time()))
                                    for it in batch]
                    except Exception as e:
                        if isinstance(e, FutTimeout):
                            e = RuntimeError(f"BỎ QUA: chuẩn bị đợt {wave} quá {C.MOVIE_WAVE_TIMEOUT}s")
                        log.error("Dòng %s chuẩn bị lỗi: %s", row, e)
                        store.put_error(row, man["url"], f"{type(e).__name__}: {e}")
                        return None
                    man["episodes"].extend(payloads)
                    if todo:  # chuẩn bị trước đợt sau trong lúc chờ batch (ưu tiên thấp)
                        want(todo[:size], True)
                    log.info("Dòng %s: đợt %d, %d tập -> gửi batch", row, wave, len(payloads))
                    try:
                        screen([{"row": row, "episodes": payloads}], store, batch=True)
                    except Exception as e:  # 1 phim lỗi gửi batch không được làm sập cả lô
                        log.error("Dòng %s gửi batch lỗi: %s", row, e)
                        store.put_error(row, man["url"], f"{type(e).__name__}: {e}")
                        return None
                    hit = [p["ep"] for p in payloads if llm.stops_movie(store.get_ep(row, p["ep"]))]
                    if hit:
                        man["stopped_at"] = payloads[-1]["ep"]
                        log.info("Dòng %s: tập %s có nội dung Sexual (risk) -> dừng, bỏ qua %d tập sau",
                                 row, hit[0], len(todo))
                        return man
                if not full:  # đã chuẩn bị đủ mọi tập -> lưu manifest cho lần sau
                    (wd / "manifest.json").write_text(json.dumps(man, ensure_ascii=False, indent=1),
                                                      encoding="utf-8")
                return man
            finally:
                for f in futs.values():
                    cancel(f)
                if not C.KEEP_RAW:
                    _rm(wd / "source.mp4")
                    for v in wd.glob("ep*/ep.mp4"):  # tập tải trước nhưng không xử lý (phim dừng sớm)
                        if not (v.parent / "payload.json").exists():
                            _rm(v)

    drivers = ThreadPoolExecutor(max_workers=max(1, min(len(targets), C.MOVIES_IN_FLIGHT)),
                                 thread_name_prefix="phim")
    try:
        mans = list(drivers.map(drive, targets))
    finally:
        drivers.shutdown()
        io.shutdown()
        cpu.shutdown()
    return [m for m in mans if m]


def run_waves(targets, store, pmap):
    """Batch API + dừng sớm: mỗi đợt chuẩn bị WAVE_SIZE tập tiếp theo của mọi phim còn chạy,
    gửi 1 batch (Haiku, rồi Sonnet cho ca chưa chắc), phim nào đã có tập vi phạm thì dừng."""
    def start(t):
        row, url, meta, free = t
        threading.current_thread().name = f"dòng {row}"
        try:
            man, todo = _resolve_movie(row, url, meta, free)
            size = max(C.WAVE_SIZE, -(-len(todo) // max(C.MAX_WAVES, 1)))
            if size > C.WAVE_SIZE:
                log.info("Dòng %s: %d tập -> %d tập/đợt (tối đa %d đợt)", row, len(todo), size, C.MAX_WAVES)
            return {"man": man, "todo": todo, "size": size,
                    "full": not todo or isinstance(todo[0], dict)}
        except Exception as e:
            log.error("Dòng %s chuẩn bị lỗi: %s", row, e)
            store.put_error(row, url or meta, f"{type(e).__name__}: {e}")

    def cleanup(st):
        if not C.KEEP_RAW:
            _rm(Path(C.WORK_DIR) / f"r{st['man']['row']}" / "source.mp4")

    states = [s for s in pmap(start, targets) if s]
    active, wave = list(states), 0
    while active:
        wave += 1
        for st in active:
            st["batch"], st["todo"] = st["todo"][:st["size"]], st["todo"][st["size"]:]

        def prep(st):
            row = st["man"]["row"]
            threading.current_thread().name = f"dòng {row}"
            try:
                for item in st["batch"]:
                    p = item if isinstance(item, dict) else \
                        prepare_episode(item, Path(C.WORK_DIR) / f"r{row}" / f"ep{item.ep:03d}")
                    st["man"]["episodes"].append(p)
                return st
            except Exception as e:
                log.error("Dòng %s chuẩn bị lỗi: %s", row, e)
                store.put_error(row, st["man"]["url"], f"{type(e).__name__}: {e}")
                cleanup(st)

        ok = [s for s in pmap(prep, active) if s]
        failed = [s for s in active if s not in ok]
        for s in failed:
            states.remove(s)
        log.info("Đợt %d: %d phim, %d tập -> gửi batch", wave, len(ok), sum(len(s["batch"]) for s in ok))
        screen([s["man"] for s in ok], store, batch=True)
        active = []
        for st in ok:
            man, row = st["man"], st["man"]["row"]
            hit = [p["ep"] for p in man["episodes"][-len(st["batch"]):]
                   if llm.stops_movie(store.get_ep(row, p["ep"]))]
            if hit:
                man["stopped_at"] = man["episodes"][-1]["ep"]
                log.info("Dòng %s: tập %s có nội dung Sexual (risk) -> dừng, bỏ qua %d tập sau",
                         row, hit[0], len(st["todo"]))
                cleanup(st)
            elif st["todo"]:
                active.append(st)
            else:
                cleanup(st)
                if not st["full"]:  # đã chuẩn bị đủ mọi tập -> lưu manifest cho lần sau
                    mp = Path(C.WORK_DIR) / f"r{row}" / "manifest.json"
                    mp.write_text(json.dumps(man, ensure_ascii=False, indent=1), encoding="utf-8")
    return [s["man"] for s in states]


def load_manifests():
    return [json.loads(p.read_text(encoding="utf-8"))
            for p in sorted(Path(C.WORK_DIR).glob("r*/manifest.json"))]


# ---------- soi bằng AI ----------
def _save(store, row, ep, res):
    prev = store.get_ep(row, ep)
    if prev and "usage" in prev:
        for k in res["usage"]:
            res["usage"][k] += prev["usage"].get(k, 0)
        # giữ lại kết quả vòng trước (Haiku) để biết vì sao phải chuyển Sonnet
        res["history"] = prev.get("history", []) + [{
            k: prev.get(k) for k in ("model", "uncertain", "uncertain_category", "uncertain_note",
                                     "stop_reason", "findings")}]
    store.put_ep(row, ep, res)


_GEN_SRC = {}  # row -> {"tags","intro"} gốc (đã bỏ HTML) chờ dịch kèm lời gọi soi tập đầu


def _want_translation(movie, row):
    if C.TRANSLATE_GENERAL:
        tags = [R.clean_html(t) for t in movie.tags or [] if R.clean_html(t)]
        intro = R.clean_html(movie.intro)
        if tags or intro:
            _GEN_SRC[row] = {"tags": tags, "intro": intro}


def _pending(mans, store):
    by_model = {}
    for m in mans:
        for p in m["episodes"]:
            r = store.get_ep(m["row"], p["ep"])
            if r and r.get("final"):
                continue
            if not r:  # lời gọi đầu tiên của phim: nhờ dịch luôn cột F (không tốn thêm lượt gọi)
                src = _GEN_SRC.pop(m["row"], None)
                if src:
                    p["general_src"] = src
            model = C.MODEL_ESCALATE if r else C.MODEL_SCREEN
            by_model.setdefault(model, []).append((m["row"], p))
    return by_model


def collect_batch(store, bid, model):
    llm.wait(bid)
    for cid, res in llm.results(bid, model):
        if res:
            row, ep = cid[1:].split("_e")
            _save(store, int(row), int(ep), res)
    store.done_batch(bid)


def screen_one(store, row, p):
    """Soi riêng 1 tập (Haiku -> Sonnet nếu cần). True = tập đã chốt và có vi phạm."""
    screen([{"row": row, "episodes": [p]}], store, batch=False)
    r = store.get_ep(row, p["ep"])
    return bool(r and r.get("final") and llm.stops_movie(r))


def screen(mans, store, batch):
    for _ in range(3):  # vòng 1 Haiku, vòng 2 Sonnet cho ca mơ hồ, vòng 3 thử lại lỗi
        pend = _pending(mans, store)
        if not pend:
            return
        for model, items in pend.items():
            # Sonnet chỉ xử lý vài % số tập: gọi trực tiếp (song song) thay vì chờ thêm 1 lượt batch
            use_batch = batch and not (model == C.MODEL_ESCALATE and C.ESCALATE_SYNC)
            log.info("Gửi %d tập cho %s (%s)", len(items), model, "batch" if use_batch else "sync")
            if not use_batch and len(items) > 1:
                def one(it):
                    row, p = it
                    try:
                        _save(store, row, p["ep"], llm.call(p, model))
                    except Exception as e:
                        log.error("Dòng %s tập %s lỗi: %s", row, p["ep"], e)
                with ThreadPoolExecutor(max_workers=4) as ex:
                    list(ex.map(one, items))
                continue
            if use_batch:
                with llm.batch_slot():  # trần số batch đang chạy của máy này
                    ids = llm.submit([(f"r{row}_e{p['ep']}", p) for row, p in items], model)
                    for bid in ids:
                        store.add_batch(bid, model)
                    for bid in ids:
                        collect_batch(store, bid, model)
            else:
                for row, p in items:
                    try:
                        _save(store, row, p["ep"], llm.call(p, model))
                    except Exception as e:
                        log.error("Dòng %s tập %s lỗi: %s", row, p["ep"], e)


# ---------- tổng hợp G/H (code ghép, không tốn token) ----------
def _secs(t):
    try:
        m, s = str(t).split(":")[-2:]
        return int(m) * 60 + int(s)
    except ValueError:
        return 0


def _merge(fs):
    """Gộp phát hiện cùng loại có thời gian chồng lấn (giữ mô tả dài hơn)."""
    out = []
    for f in sorted(fs, key=lambda f: (f["category"], _secs(f["start"]))):
        last = out[-1] if out else None
        if last and last["category"] == f["category"] and _secs(f["start"]) <= _secs(last["end"]):
            if _secs(f["end"]) > _secs(last["end"]):
                last["end"] = f["end"]
            if len(f["description"]) > len(last["description"]):
                last["description"] = f["description"]
        else:
            out.append(dict(f))
    return out


def aggregate(man, results):
    """Chỉ phát hiện severity=clear vào G/H; borderline bỏ qua (vẫn lưu trong DB)."""
    finds, unsure = [], []
    for p in man["episodes"]:
        r = results[p["ep"]]
        finds += [(p["ep"], f) for f in _merge(llm.clear_findings(r))]
        if r.get("uncertain") and llm.needs_escalation(r):  # chưa chắc về loại chưa có -> cần người xem
            unsure.append((p["ep"], r.get("uncertain_note", "")))
    sexual = any(f["category"] == "sexual" for _, f in finds)
    violent = any(f["category"] == "violent" for _, f in finds)
    # Còn tập chưa kết luận được thì không được báo NO_SIGNAL / "không phát hiện vi phạm"
    checking = ("Sexual; dangerous violent, offensive" if sexual and violent else
                "Sexual" if sexual else "dangerous violent, offensive" if violent else
                "NEED_REVIEW" if unsure else "NO_SIGNAL")
    eps = [p["ep"] for p in man["episodes"]]
    if finds:
        lines = [f"[Tập {ep}, {f['start']}–{f['end']}: {f['description'].strip().rstrip('.')}]"
                 for ep, f in sorted(finds, key=lambda x: (x[0], _secs(x[1]["start"])))]
    elif unsure:
        lines = []
    else:
        genres = ", ".join(man.get("tags") or []) or "chính kịch"
        lines = [f"[Tập mở {min(eps)}–{max(eps)}: Đã rà soát toàn diện nội dung các tập miễn phí; "
                 f"phim thuộc thể loại {genres}, không phát hiện yếu tố vi phạm 18+, gợi dục "
                 f"hay bạo lực phản cảm]"]
    lines += [f"[Tập {ep}: cần người xem lại – {note}]" for ep, note in unsure]
    stop = man.get("stopped_at")
    if stop and man.get("n_free", 0) > len(eps):
        lines.append(f"[Dừng rà soát sau tập {stop} do đã xác định nội dung Sexual (risk); "
                     f"{man['n_free'] - len(eps)} tập miễn phí còn lại chưa được rà soát]")
    return checking, "\n".join(lines)


def finalize(man, store):
    row = man["row"]
    results = {p["ep"]: store.get_ep(row, p["ep"]) for p in man["episodes"]}
    if any(r is None or not r.get("final") for r in results.values()):
        log.warning("Dòng %s chưa đủ kết quả, bỏ qua tổng hợp.", row)
        store.put_error(row, man["url"], "chưa đủ kết quả AI, chạy lại để thử tiếp")
        return None
    for r in results.values():  # bản dịch cột F trả kèm từ lời gọi soi tập đầu
        g = r.get("general_vi")
        if isinstance(g, dict) and (g.get("intro") or g.get("tags")):
            man["tags"] = [str(x).strip() for x in g.get("tags") or [] if str(x).strip()] or man.get("tags")
            man["general"] = (f"[Chủ đề / Thể loại]: {', '.join(man['tags'] or []) or 'Không có tag'}\n"
                              f"[Nội dung chính]: {str(g.get('intro') or '').strip()}")
            break
    checking, review = aggregate(man, results)
    usage = {}
    for r in results.values():
        for k, v in r.get("usage", {}).items():
            usage[k] = usage.get(k, 0) + v
    store.put_movie(row, man["url"], man["general"], checking, review, len(results), usage)
    store.clear_error(row)
    log.info("Dòng %s → %s | token: %s", row, checking, usage)
    return checking, review


def sync(store):
    if not C.SHEET_ID:
        log.warning("Chưa đặt SHEET_ID, bỏ qua đồng bộ.")
        return
    from . import sheets
    items = store.unsynced()
    sheets.write_rows(items)
    store.mark_synced([r for r, *_ in items])
    log.info("Đã ghi %d dòng lên '%s'.", len(items), C.SHEET_TAB)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="rulecheck")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    src = r.add_mutually_exclusive_group(required=True)
    src.add_argument("--rows", help="vd 5,7-9 (đọc URL ở cột D)")
    src.add_argument("--url")
    src.add_argument("--meta")
    src.add_argument("--input", help="CSV cột row,url,free")
    r.add_argument("--output", help="CSV kết quả (mặc định <tên input>_results.csv)")
    r.add_argument("--row", type=int, default=0, help="số dòng Sheet khi dùng --url/--meta")
    r.add_argument("--free", type=int, help="số tập miễn phí (cắt danh sách tập)")
    r.add_argument("--batch", action=argparse.BooleanOptionalAction, default=C.DEFAULT_BATCH,
                   help="Batch API, rẻ ~50%% (mặc định bật; --no-batch để gọi thường, có kết quả ngay)")
    r.add_argument("--no-sync", action="store_true")
    r.add_argument("--workers", type=int, default=C.WORKERS,
                   help="số luồng xử lý nặng CPU (mặc định WORKERS=5)")
    r.add_argument("--stop-on-first", action=argparse.BooleanOptionalAction,
                   default=C.DEFAULT_STOP_ON_FIRST,
                   help="gặp tập vi phạm thì dừng phim đó (mặc định bật; --no-stop-on-first để soi đủ)")
    c = sub.add_parser("collect")
    c.add_argument("--no-sync", action="store_true")
    sub.add_parser("sync")
    ex = sub.add_parser("export")
    ex.add_argument("-o", "--output", default="results.csv")
    fe = sub.add_parser("fetch", help="lấy phim từ Ethopex (campaign running, thiếu thì bù từ contents) -> CSV input")
    fe.add_argument("--policy", default="not_yet")
    fe.add_argument("--limit", type=int, default=10, help="số phim cần lấy")
    fe.add_argument("--no-contents", action="store_true",
                    help="chỉ lấy phim campaign running, không bù từ /api/v2/contents")
    fe.add_argument("--skip-file", default="known_bad_ids.txt",
                    help="file content_id bỏ qua (link xấu đã biết), mỗi dòng 1 id")
    fe.add_argument("--include-scanned", action="store_true",
                    help="lấy cả phim đã có kết quả trong DB (mặc định bỏ)")
    fe.add_argument("--id-div", type=int, help="chia việc nhiều máy: chỉ lấy content_id %% id_div == id_mod "
                                               "(chỉ từ contents, bỏ campaign running)")
    fe.add_argument("--id-mod", type=int, help="phần dư của máy này, vd PC1=1, PC2=2 với --id-div 3")
    fe.add_argument("--hl", help="ngôn ngữ phim, vd en (chỉ lấy từ contents)")
    fe.add_argument("--skip-errors", action="store_true",
                    help="bỏ cả phim đã chạy lỗi trong DB (để vòng lặp không lấy lại mãi)")
    fe.add_argument("-o", "--output", required=True)
    pu = sub.add_parser("push", help="đẩy kết quả lên policy-reviews/bulk (mặc định chỉ xem trước)")
    pu.add_argument("--input", required=True, help="CSV input có cột row,title")
    pu.add_argument("--yes", action="store_true", help="gửi thật lên production")
    a = ap.parse_args(argv)

    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)s [%(threadName)s] %(message)s")
    if a.cmd == "run":
        C.WORKERS = max(1, a.workers)  # đặt trước khi nạp model để chia lõi CPU đúng
    store = Store(C.DB_PATH)

    if a.cmd == "sync":
        return sync(store)
    if a.cmd == "export":
        return export(store, a.output)
    if a.cmd == "fetch":
        from . import ethopex as E
        scanned = set() if a.include_scanned else {
            r[0] for r in store.db.execute("SELECT row FROM rc_movie")}
        if a.skip_errors:
            scanned |= {r[0] for r in store.db.execute("SELECT row FROM rc_error")}
        movies, st = E.fetch_candidates(a.limit, a.policy, contents=not a.no_contents,
                                        skip_ids=E.load_skip_ids(a.skip_file), scanned=scanned,
                                        id_div=a.id_div, id_mod=a.id_mod, hl=a.hl)
        E.write_input(movies, a.output)
        for m in movies:
            print(f"{m['row']}\t{m['src']}\t{m['title']}\t{m['url']}")
        log.info("Bỏ qua: %s", st["skipped"])
        return log.info("Đã ghi %d phim (policy=%s; running %d, contents %d) vào %s",
                        len(movies), a.policy, st["running"], st["contents"], a.output)
    if a.cmd == "push":
        from . import ethopex as E
        items, skipped = E.build_items(a.input, store)
        print(json.dumps({"items": items}, ensure_ascii=False, indent=1))
        for row, why in skipped:
            log.warning("Bỏ qua dòng %s: %s", row, why)
        log.info("%d phim sẽ được đẩy, %d bỏ qua", len(items), len(skipped))
        if not a.yes:
            return log.info("Chỉ xem trước. Thêm --yes để gửi thật lên %s", C.MULTI_API)
        ok, failed = E.push(items)
        for x in ok:
            log.info("OK  %s -> %s (content_ids %s)", x["title"], x["policy_rate"], x["content_ids"])
        for x in failed:
            log.error("LỖI %s -> %s: %s", x["title"], x["policy_rate"], x["error"])
        return log.info("Xong: %d thành công, %d lỗi", len(ok), len(failed))

    if a.cmd == "collect":
        for bid, model in store.pending_batches():
            collect_batch(store, bid, model)
        mans = load_manifests()
        screen(mans, store, batch=True)
    else:
        if a.rows:
            from . import sheets
            targets = [(row, url, None, a.free) for row, url in sheets.read_urls(parse_rows(a.rows))]
        elif a.input:
            targets = read_input(a.input, a.free)
        else:
            targets = [(a.row, a.url, a.meta, a.free)]
        left = store.pending_batches()  # batch dở từ lần trước: lấy về trước, tránh trả tiền 2 lần
        if left:
            log.info("Lấy kết quả %d batch còn dở (chờ song song)", len(left))
            with ThreadPoolExecutor(max_workers=min(32, len(left)), thread_name_prefix="batch-dở") as ex:
                list(ex.map(lambda x: collect_batch(store, *x), left))
        on_ep = (lambda row, p: screen_one(store, row, p)) if a.stop_on_first else None

        def work(t):
            row, url, meta, free = t
            threading.current_thread().name = f"dòng {row}"
            try:
                man = prepare_movie(row, url, meta, free, on_ep)
                if not a.batch and not a.stop_on_first:
                    screen([man], store, batch=False)  # soi luôn, chồng lên lúc phim khác đang tải
                return man
            except Exception as e:
                log.error("Dòng %s chuẩn bị lỗi: %s", row, e)
                store.put_error(row, url or meta, f"{type(e).__name__}: {e}")
                return None

        log.info("Chế độ: %s, %s, %d luồng", "batch" if a.batch else "gọi thường",
                 "dừng khi gặp Sexual (risk)" if a.stop_on_first else "soi đủ mọi tập", C.WORKERS)
        pool = ThreadPoolExecutor(max_workers=C.WORKERS) if C.WORKERS > 1 and len(targets) > 1 else None
        pmap = (lambda f, xs: list(pool.map(f, xs))) if pool else (lambda f, xs: list(map(f, xs)))
        try:
            if a.batch and a.stop_on_first:
                mans = run_stream(targets, store) if C.STREAM else run_waves(targets, store, pmap)
            else:
                mans = [m for m in pmap(work, targets) if m]
        finally:
            if pool:
                pool.shutdown()
        threading.current_thread().name = "main"
        screen(mans, store, a.batch)  # batch: gửi phần còn lại; sync: thử lại tập còn lỗi

    for m in mans:
        out = finalize(m, store)
        if out and m["row"] == 0:
            print(f"\nG (Checking): {out[0]}\nH (Review):\n{out[1]}\nF (General):\n{m['general']}")
    if a.cmd == "run" and a.input:
        out = a.output or str(Path(a.input).with_name(Path(a.input).stem + "_results.csv"))
        export(store, out, {t[0] for t in targets})
    if not a.no_sync:
        sync(store)


if __name__ == "__main__":
    main()
