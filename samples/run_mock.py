"""Chạy CLI rulecheck nhưng thay lời gọi Gemini bằng kết quả giả lập (không cần API key).

  python samples/run_mock.py run --input samples/movies.csv --free 3 --no-sync
Chạy thật thì bỏ wrapper:  python -m rulecheck run --input samples/movies.csv --free 3
"""
import json, os, re, sys
from pathlib import Path

ROOT = Path(__file__).parent
os.environ.setdefault("DB_PATH", str(ROOT / "test.db"))
os.environ.setdefault("WORK_DIR", str(ROOT / "work"))
os.environ["SHEET_ID"] = ""
sys.path.insert(0, str(ROOT.parent))

from rulecheck import config as C, llm, pipeline  # noqa: E402

# (row, ep, model) -> kết quả giả lập
SCENARIO = {
    (1, 2, "screen"): {"findings": [{"category": "sexual", "start": "00:03", "end": "00:06", "severity": "borderline",
                       "description": "Váy hở vai, không lộ liễu"}], "uncertain": False},
    (2, 2, "screen"): {"findings": [{"category": "violent", "start": "00:09", "end": "00:15",
                       "description": "Nhân vật bị dí dao vào cổ, có vết cắt rỉ máu"}], "uncertain": False},
    (3, 1, "screen"): {"findings": [], "uncertain": True, "uncertain_note": "00:12 khung mờ, nghi cảnh cởi áo"},
    (3, 1, "escalate"): {"findings": [], "uncertain": False},
    (4, 1, "screen"): {"findings": [{"category": "sexual", "start": "00:03", "end": "00:12",
                       "description": "Cặp đôi hôn trên giường, nữ mặc đồ lót ren"}], "uncertain": False},
    (4, 3, "screen"): {"findings": [{"category": "violent", "start": "00:21", "end": "00:27",
                       "description": "Bóp cổ nhân vật nữ đến ngạt thở"}], "uncertain": False},
    (5, 2, "screen"): {"findings": [], "uncertain": True, "uncertain_note": "00:18 trẻ sơ sinh bị bế ra ngoài trời mưa"},
    (5, 2, "escalate"): {"findings": [], "uncertain": True, "uncertain_note": "00:18 không rõ có ý định bỏ rơi trẻ"},
}
CALLS = []


def fake_call(p, model):
    params = llm.build_params(p, model)  # kiểm tra payload dựng được (ảnh base64 hợp lệ)
    n_img = sum(1 for b in params["contents"][0]["parts"] if "inline_data" in b)
    llm._rest_request(params)  # kiểm tra dựng được dòng JSONL cho batch
    row = int(re.search(r"/r(\d+)/", (p["flag_grids"] + p["confirm_grids"])[0]).group(1))
    kind = "escalate" if model == C.MODEL_ESCALATE else "screen"
    CALLS.append((row, p["ep"], model, n_img))
    out = json.loads(json.dumps(SCENARIO.get((row, p["ep"], kind), {"findings": [], "uncertain": False})))
    out["usage"] = {"in": 900 + 1500 * n_img, "out": 120, "cache_read": 0, "cache_write": 0}
    out["model"] = model
    out["final"] = model == C.MODEL_ESCALATE or not llm.needs_escalation(out)
    return out


_BATCHES = {}


def fake_submit(items, model):
    bid = f"fake_{len(_BATCHES)}"
    _BATCHES[bid] = items
    return [bid]


def fake_results(bid, model):
    for cid, p in _BATCHES[bid]:
        yield cid, fake_call(p, model)


if __name__ == "__main__":
    # Dùng y hệt CLI thật, chỉ thay lời gọi Gemini (thường + Batch) bằng kết quả giả lập:
    #   python samples/run_mock.py run --input samples/movies.csv --free 3 --no-sync
    llm.call = fake_call
    llm.submit, llm.wait, llm.results = fake_submit, (lambda bid: None), fake_results
    pipeline.main(sys.argv[1:])
    print("\nLời gọi LLM:", *("dòng %d tập %d → %s (%d ảnh)" % c for c in CALLS), sep="\n  ")
