"""Sửa cột F (general) trong file kết quả cũ: bỏ HTML và dịch sang tiếng Việt.

    python samples/fix_general.py <in.csv> <out.csv>

Dùng GEMINI_API_KEY, MODEL_SCREEN, GEMINI_RPM trong .env (giống lúc chạy lô).
Dòng dịch lỗi thì giữ bản đã bỏ HTML.
"""
import csv
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from rulecheck import llm  # noqa: E402
from rulecheck import resolvers as R  # noqa: E402


def fix(general):
    if not (general or "").strip():
        return general
    return llm.translate_vi(R.clean_html(general))


def main(src, dst):
    with open(src, encoding="utf-8-sig", newline="") as f:
        rd = csv.DictReader(f)
        cols, rows = rd.fieldnames, list(rd)
    with ThreadPoolExecutor(6) as ex:  # GEMINI_RPM giới hạn tốc độ thật
        fixed = list(ex.map(lambda r: fix(r.get("general", "")), rows))
    for i, (r, g) in enumerate(zip(rows, fixed), 1):
        r["general"] = g
        print(f"{i}/{len(rows)} dòng {r.get('row')}")
    with open(dst, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        w.writerows(rows)
    print(f"Đã ghi {len(rows)} dòng vào {dst}")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    main(sys.argv[1], sys.argv[2])
