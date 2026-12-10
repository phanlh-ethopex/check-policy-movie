"""Dọn kho file Gemini (trần 20 GB/project, dùng chung mọi máy): xoá file JSONL đầu vào của các batch
DO MÁY NÀY GỬI (rc_batch trong DB của máy) đã kết thúc. Không đụng batch của máy khác.

    python samples/cleanup_files.py          # chỉ đếm
    python samples/cleanup_files.py --yes    # xoá thật
"""
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from rulecheck import config as C, llm  # noqa: E402

ids = [r[0] for r in sqlite3.connect(C.DB_PATH).execute("SELECT id FROM rc_batch")]
n, b = llm.cleanup_finished(ids, dry_run="--yes" not in sys.argv)
print(f"{'Đã xoá' if '--yes' in sys.argv else 'Sẽ xoá'} {n} file, {b / 1e9:.2f} GB (batch của máy này: {len(ids)})")
