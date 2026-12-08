"""Lưu vết SQLite (bảng riêng rc_*, không đụng schema cũ trong trangtinh2_pipeline.db)."""
import json
import functools
import sqlite3
import threading
import time


class Store:
    def __init__(self, path):
        # check_same_thread=False + self._lock: nhiều luồng (--workers) dùng chung 1 kết nối
        self.db = sqlite3.connect(path, check_same_thread=False, timeout=30)
        self._lock = threading.RLock()
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS rc_episode(row INTEGER, ep INTEGER, model TEXT, result TEXT,
            updated_at REAL, PRIMARY KEY(row, ep));
        CREATE TABLE IF NOT EXISTS rc_movie(row INTEGER PRIMARY KEY, url TEXT, general TEXT,
            checking TEXT, review TEXT, n_eps INTEGER, usage TEXT, synced INTEGER DEFAULT 0,
            updated_at REAL);
        CREATE TABLE IF NOT EXISTS rc_batch(id TEXT PRIMARY KEY, model TEXT, status TEXT, created REAL);
        CREATE TABLE IF NOT EXISTS rc_error(row INTEGER PRIMARY KEY, url TEXT, error TEXT, updated_at REAL);
        """)

    def get_ep(self, row, ep):
        r = self.db.execute("SELECT result FROM rc_episode WHERE row=? AND ep=?", (row, ep)).fetchone()
        return json.loads(r[0]) if r else None

    def put_ep(self, row, ep, res):
        self.db.execute("INSERT OR REPLACE INTO rc_episode VALUES(?,?,?,?,?)",
                        (row, ep, res.get("model"), json.dumps(res, ensure_ascii=False), time.time()))
        self.db.commit()

    def put_movie(self, row, url, general, checking, review, n_eps, usage):
        self.db.execute("INSERT OR REPLACE INTO rc_movie VALUES(?,?,?,?,?,?,?,0,?)",
                        (row, url, general, checking, review, n_eps, json.dumps(usage), time.time()))
        self.db.commit()

    def put_error(self, row, url, err):
        self.db.execute("INSERT OR REPLACE INTO rc_error VALUES(?,?,?,?)", (row, url, str(err)[:500], time.time()))
        self.db.commit()

    def clear_error(self, row):
        self.db.execute("DELETE FROM rc_error WHERE row=?", (row,))
        self.db.commit()

    def export_rows(self, rows=None):
        """[(row, url, general, checking, review, n_eps, usage_json, error)] – phim đã xong + phim lỗi."""
        q = ("SELECT row, url, general, checking, review, n_eps, usage, NULL FROM rc_movie "
             "UNION ALL SELECT row, url, NULL, NULL, NULL, NULL, NULL, error FROM rc_error "
             "WHERE row NOT IN (SELECT row FROM rc_movie) ORDER BY 1")
        out = self.db.execute(q).fetchall()
        return [r for r in out if rows is None or r[0] in rows]

    def unsynced(self):
        return self.db.execute("SELECT row, general, checking, review FROM rc_movie "
                               "WHERE synced=0 AND row>0").fetchall()

    def mark_synced(self, rows):
        self.db.executemany("UPDATE rc_movie SET synced=1 WHERE row=?", [(r,) for r in rows])
        self.db.commit()

    def add_batch(self, bid, model):
        self.db.execute("INSERT OR REPLACE INTO rc_batch VALUES(?,?,?,?)", (bid, model, "pending", time.time()))
        self.db.commit()

    def pending_batches(self):
        return self.db.execute("SELECT id, model FROM rc_batch WHERE status='pending'").fetchall()

    def done_batch(self, bid):
        self.db.execute("UPDATE rc_batch SET status='done' WHERE id=?", (bid,))
        self.db.commit()


def _locked(fn):
    @functools.wraps(fn)
    def wrap(self, *a, **kw):
        with self._lock:
            return fn(self, *a, **kw)
    return wrap


for _n, _f in list(vars(Store).items()):
    if callable(_f) and not _n.startswith("__"):
        setattr(Store, _n, _locked(_f))
