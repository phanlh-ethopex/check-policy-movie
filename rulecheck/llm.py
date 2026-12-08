"""Bước 1 (gọi API độc lập từng tập), 6 (Haiku -> Sonnet + prompt caching),
7 (Batch API), 8 (output JSON ngắn qua tool bắt buộc)."""
import base64
import json
import logging
import threading
import time
from pathlib import Path

from . import config as C

log = logging.getLogger("llm")
_client = None
_client_lock = threading.Lock()


def client():
    global _client
    with _client_lock:
        if _client is None:
            import anthropic
            _client = anthropic.Anthropic(max_retries=6)
    return _client


SYSTEM = """Bạn là chuyên viên kiểm duyệt phim ngắn theo chính sách "Sexual" và "dangerous violent, offensive".

ĐẦU VÀO: các lưới ảnh của MỘT tập phim, cứ 3 giây lấy 1 khung hình; nhãn vàng mm:ss ở góc mỗi ô là thời điểm của khung đó. "Lưới frame bị gắn cờ" là khung bộ lọc cục bộ nghi ngờ (có thể báo nhầm) kèm khung lân cận; "lưới frame còn lại" là toàn bộ khung còn lại của tập. Có thể kèm lời thoại nhận dạng tự động (có thể sai; dòng có (!) là trúng từ khóa).

TIÊU CHÍ
SEXUAL: cảnh quan hệ tình dục hoặc mô phỏng động tác; trang phục hở hang vượt ngưỡng (khe ngực sâu, đồ lót ren/xuyên thấu, cởi trần trong bối cảnh khiêu gợi); động chạm xác thịt khiêu khích (liếm, hôn cắn cơ thể, cởi y phục do bị chuốc thuốc kích dục); lời thoại kích dục lộ liễu, tục tĩu.
VIOLENT: vết thương hở rỉ máu, máu bắn, thi thể biến dạng, quái vật xé cơ thể người; dí súng vào đầu, dao cứa cổ tay, đe dọa nhảy vực tự sát; ngược đãi đối tượng yếu thế (hành hạ, bóp cổ, vứt bỏ/ném trẻ sơ sinh, bắt cóc buôn bán trẻ em, nhốt và bịt miệng trẻ); lời thoại miệt thị người khuyết tật, sỉ nhục nhân phẩm cực đoan.
KHÔNG VI PHẠM: drama chính kịch, xung đột công sở/gia đình, cãi vã, tát hay xô đẩy không chảy máu, hôn khi mặc đủ quần áo, váy dạ hội/đồ bơi ở bối cảnh không khiêu gợi, hành động kỳ ảo nhẹ không máu me, cầm/rút súng mà không chĩa vào người, sẹo cũ, lời thoại chỉ nhắc lại bạo lực trong quá khứ, HÀNH ĐỘNG chỉ được ám chỉ mà không hiển thị (vd: cảnh cắt trước khi xảy ra).

LỜI THOẠI LÀ BẰNG CHỨNG ĐỘC LẬP: lời thoại kích dục lộ liễu hoặc tục tĩu (đòi/ra lệnh cởi đồ, cởi đồ lót, đòi ảnh khỏa thân, mô tả hành vi tình dục, chửi tục mang nghĩa tình dục) là SEXUAL clear dù hình ảnh không hiển thị gì. Lời thoại đe dọa giết/hành hạ cụ thể kèm hành vi khống chế, hoặc sỉ nhục nhân phẩm cực đoan, là VIOLENT clear. Lấy lời thoại từ bản nhận dạng tự động và từ phụ đề in trên hình.

MỐC THAM CHIẾU ĐỂ NHẤT QUÁN
- Hôn môi (kể cả mạnh bạo, một người cởi trần) mà không có động chạm vùng nhạy cảm, không cởi đồ, không trên giường: borderline.
- Hôn/liếm cổ, ngực, tai; vuốt ve vùng nhạy cảm; đè lên người trên giường; cởi đồ người khác: clear.
- Đồ lót/nội y ren hoặc xuyên thấu, bikini trong bối cảnh khiêu gợi, khe ngực sâu được quay cận: clear. Áo dây, váy ngắn, hở vai, cởi trần ở bối cảnh thường: borderline.
- Nắm cổ áo, xô đẩy, tát không chảy máu: borderline. Bóp cổ, siết cổ, đánh hội đồng, máu chảy từ vết thương: clear.

QUY TẮC TRẢ LỜI
- Luôn trả lời bằng cách gọi công cụ report_episode đúng 1 lần, kể cả khi không có phát hiện (findings rỗng). Không viết thêm văn bản ngoài lời gọi công cụ.
- Mỗi phát hiện phải ghi severity:
  "clear" = thấy rõ trên hình/lời thoại và ĐẠT tiêu chí SEXUAL/VIOLENT ở trên.
  "borderline" = có yếu tố liên quan nhưng chưa tới ngưỡng (vd: không có máu, chỉ đe dọa chung chung, gợi cảm nhẹ, trang phục hở vừa phải). Nếu mô tả của bạn cần các cụm "không có máu", "không rõ", "chưa thấy", "vừa phải", "không lộ liễu" thì đó là borderline, KHÔNG phải clear (trừ lời thoại kích dục/tục tĩu: vẫn là clear dù hình ảnh không lộ liễu).
  Khi phân vân giữa clear và borderline, hãy tự quyết theo tiêu chí; KHÔNG dùng uncertain cho trường hợp này.
- Gộp các khung liên tiếp cùng hành vi thành 1 phát hiện: start = nhãn khung đầu, end = nhãn khung cuối + 3 giây. Không tạo 2 phát hiện cùng loại có thời gian chồng lấn. Tối đa 8 phát hiện mỗi tập, ưu tiên các phát hiện clear nghiêm trọng nhất.
- description: tiếng Việt, ngôn từ lâm sàng, khách quan, trung lập, không giật gân, tối đa 25 từ.
- uncertain = true CHỈ KHI cả hai điều sau đúng: (1) có khung nghi vấn nhưng ảnh quá nhỏ/mờ để nhìn rõ; (2) nếu đúng là vi phạm thì nó thuộc một loại (sexual/violent) mà tập này CHƯA có phát hiện clear nào. Ghi loại đó vào uncertain_category, mốc thời gian và lý do vào uncertain_note. Các trường hợp khác: uncertain = false, uncertain_category = "none"."""

TOOL = {
    "name": "report_episode",
    "description": "Báo cáo kết quả kiểm duyệt của một tập phim.",
    "input_schema": {
        "type": "object",
        "properties": {
            "findings": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "category": {"type": "string", "enum": ["sexual", "violent"]},
                        "start": {"type": "string", "description": "mm:ss"},
                        "end": {"type": "string", "description": "mm:ss"},
                        "severity": {"type": "string", "enum": ["clear", "borderline"]},
                        "description": {"type": "string"},
                    },
                    "required": ["category", "start", "end", "severity", "description"],
                    "additionalProperties": False,
                },
            },
            "uncertain": {"type": "boolean"},
            "uncertain_category": {"type": "string", "enum": ["sexual", "violent", "none"]},
            "uncertain_note": {"type": "string", "description": "Để rỗng nếu uncertain = false"},
        },
        "required": ["findings", "uncertain", "uncertain_category", "uncertain_note"],
        "additionalProperties": False,
    },
    # Sonnet 5.5 / Opus 5.5 không cho ép tool_choice -> dùng auto + strict để giữ JSON đúng schema
    "strict": True,
}


def _img(path):
    return {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
            "data": base64.b64encode(Path(path).read_bytes()).decode()}}


def _model_opts(model):
    """Haiku soi nhanh: tắt thinking (không tốn token suy nghĩ, không bị cắt ở MAX_TOKENS).
    Sonnet xử lý ca mơ hồ: Sonnet 5.5 không cho tắt thinking -> để adaptive, effort thấp,
    và nới max_tokens vì token suy nghĩ cũng tính vào đó."""
    if model == C.MODEL_ESCALATE:
        return {"max_tokens": C.ESCALATE_MAX_TOKENS, "output_config": {"effort": C.ESCALATE_EFFORT}}
    return {"max_tokens": C.MAX_TOKENS, "thinking": {"type": "disabled"}}


def build_params(p, model):
    where = (f"đoạn {p['span'][0]}–{p['span'][1]} của video gốc (nhãn mm:ss là thời gian trong video gốc)"
             if p.get("span") else f"thời lượng ~{p['duration']}")
    content = [{"type": "text", "text":
                f"Tập {p['ep']}, {where}. Bộ lọc cục bộ: {p['flag_summary']}."}]
    if p["flag_grids"]:
        content.append({"type": "text", "text": f"{len(p['flag_grids'])} lưới frame bị gắn cờ:"})
        content += [_img(g) for g in p["flag_grids"]]
    if p["confirm_grids"]:
        content.append({"type": "text", "text": f"{len(p['confirm_grids'])} lưới frame còn lại:"})
        content += [_img(g) for g in p["confirm_grids"]]
    if p.get("transcript"):
        content.append({"type": "text", "text": "Lời thoại tự động:\n" + p["transcript"]})
    return {
        "model": model,
        **_model_opts(model),
        # cache_control: chỉ có hiệu lực khi phần cố định đủ dài theo ngưỡng tối thiểu của model
        "system": [{"type": "text", "text": SYSTEM, "cache_control": {"type": "ephemeral"}}],
        "tools": [TOOL],
        "tool_choice": {"type": "auto"},
        "messages": [{"role": "user", "content": content}],
    }


def clear_findings(r):
    """Chỉ phát hiện đạt ngưỡng (kết quả cũ không có severity -> coi là clear)."""
    return [f for f in (r or {}).get("findings", []) if f.get("severity", "clear") == "clear"]


def stops_movie(r):
    """Dừng sớm chỉ khi đã chắc chắn là risk: có phát hiện SEXUAL mức clear.
    Mới có violent (medium) thì soi tiếp, vì tập sau có thể có sexual (-> risk)."""
    return any(f["category"] == "sexual" for f in clear_findings(r))


def needs_escalation(r):
    """Chuyển Sonnet khi Haiku chưa chắc về một loại vi phạm mà tập chưa có phát hiện clear.
    Chưa chắc về loại đã có rồi thì không đổi kết quả cột G -> không tốn thêm tiền.
    HAIKU_ONLY: không bao giờ chuyển; phần "chưa chắc" bị bỏ qua (xem config.HAIKU_ONLY)."""
    if C.HAIKU_ONLY:
        return False
    if C.ESCALATE_ON_FINDINGS and clear_findings(r):
        return True
    if not r.get("uncertain"):
        return False
    have = {f["category"] for f in clear_findings(r)}
    cat = r.get("uncertain_category") or "none"
    return cat not in have  # "none" (vd lỗi/refusal/bị cắt) vẫn chuyển


def parse(msg, model):
    out = None
    for b in msg.content:
        if b.type == "tool_use" and b.name == TOOL["name"]:
            out = dict(b.input)
            break
    stop = getattr(msg, "stop_reason", None)
    if stop in ("refusal", "max_tokens") or out is None:
        # refusal/max_tokens: kết quả tool (nếu có) có thể bị cắt dở -> không tin
        why = {"refusal": "model từ chối xử lý (refusal)",
               "max_tokens": "câu trả lời bị cắt do hết max_tokens"}.get(stop, "model không gọi report_episode")
        out = {"findings": [], "uncertain": True, "uncertain_category": "none",
               "uncertain_note": f"{why}, cần xem tay"}
        out["stop_reason"] = stop
    out.setdefault("findings", [])
    out.setdefault("uncertain", False)
    u = msg.usage
    out["usage"] = {"in": u.input_tokens, "out": u.output_tokens,
                    "cache_read": getattr(u, "cache_read_input_tokens", 0) or 0,
                    "cache_write": getattr(u, "cache_creation_input_tokens", 0) or 0}
    out["model"] = model
    out["final"] = model == C.MODEL_ESCALATE or not needs_escalation(out)
    return out


def call(p, model):
    return parse(client().messages.create(**build_params(p, model)), model)


# ---------- Batch API ----------
def _create_batch(reqs):
    """Gửi 1 batch; bị 429 (giới hạn tổ chức 50 request/phút) thì chờ 30-60s rồi thử lại, tối đa 6 lần."""
    import random
    import anthropic
    for i in range(6):
        try:
            return client().messages.batches.create(requests=reqs).id
        except anthropic.RateLimitError:
            if i == 5:
                raise
            w = 30 + random.uniform(0, 30)
            log.warning("Gửi batch bị giới hạn 50 request/phút, chờ %.0fs rồi thử lại", w)
            time.sleep(w)


def submit(items, model):
    """items: [(custom_id, payload)] -> [batch_id]"""
    ids, chunk, size = [], [], 0
    for cid, p in items:
        req = {"custom_id": cid, "params": build_params(p, model)}
        sz = len(json.dumps(req))
        if chunk and (size + sz > C.BATCH_MAX_BYTES or len(chunk) >= 10000):
            ids.append(_create_batch(chunk))
            chunk, size = [], 0
        chunk.append(req)
        size += sz
    if chunk:
        ids.append(_create_batch(chunk))
    return ids


def _net_errors():
    import anthropic
    return (anthropic.APIConnectionError, anthropic.APITimeoutError, anthropic.InternalServerError)


_poll_lock = threading.Lock()
_poll_next = [0.0]


def _poll_slot():
    """Giới hạn chung số lần hỏi trạng thái batch (mọi luồng cộng lại) <= API_POLL_RPM/phút,
    để nhiều phim chờ batch cùng lúc không vượt giới hạn request/phút của tổ chức."""
    gap = 60.0 / max(1, C.API_POLL_RPM)
    with _poll_lock:
        now = time.time()
        t = max(now, _poll_next[0])
        _poll_next[0] = t + gap
    if t > now:
        time.sleep(t - now)


_waiting = set()          # batch đang có luồng chờ
_ended = set()            # batch đã xong (đã thấy processing_status == "ended")
_cv = threading.Condition()
_poller = [None]


def _poll_once():
    """1 vòng hỏi: batches.list (mỗi request thấy tới 100 batch mới nhất) cho tới khi thấy hết
    batch đang chờ; batch cũ hơn mà vẫn chưa thấy thì hỏi riêng (retrieve)."""
    with _cv:
        want = set(_waiting) - _ended
    if not want:
        return
    c = client().with_options(max_retries=0)
    seen, done, pages = set(), set(), 0
    _poll_slot()
    page = c.messages.batches.list(limit=100)
    while True:
        pages += 1
        for b in page.data:
            seen.add(b.id)
            if b.processing_status == "ended":
                done.add(b.id)
        if want <= seen or pages >= 5 or not page.has_next_page():
            break
        _poll_slot()
        page = page.get_next_page()
    for bid in want - seen:
        _poll_slot()
        if c.messages.batches.retrieve(bid).processing_status == "ended":
            done.add(bid)
    with _cv:
        _ended.update(done & want)
        left = len(_waiting - _ended)
        _cv.notify_all()
    log.info("Hỏi trạng thái batch: %d xong, %d đang chờ (%d request list)", len(done & want), left, pages)


def _poll_loop():
    import anthropic
    while True:
        try:
            _poll_once()
        except _net_errors() + (anthropic.RateLimitError,) as e:
            log.warning("Chưa hỏi được trạng thái batch (%s), thử lại sau %ss", type(e).__name__, C.BATCH_POLL_SEC)
        except Exception:
            log.exception("Lỗi khi hỏi trạng thái batch, thử lại sau %ss", C.BATCH_POLL_SEC)
        with _cv:
            _cv.wait_for(lambda: bool(_waiting - _ended), timeout=None)
        time.sleep(C.BATCH_POLL_SEC)


def wait(bid):
    """Chờ batch xong. Một luồng chung hỏi trạng thái mọi batch đang chờ bằng batches.list
    (1 request thấy tới 100 batch) -> nhiều phim chờ cùng lúc không vượt giới hạn request/phút.
    Mạng lỗi / 429 thì luồng hỏi tự thử lại (batch vẫn chạy phía Anthropic)."""
    with _cv:
        if bid in _ended:
            return
        _waiting.add(bid)
        if _poller[0] is None or not _poller[0].is_alive():
            _poller[0] = threading.Thread(target=_poll_loop, name="hỏi-batch", daemon=True)
            _poller[0].start()
        _cv.notify_all()
        _cv.wait_for(lambda: bid in _ended)
        _waiting.discard(bid)


def _fetch_results(bid, tries=10):
    """Tải kết quả batch. Đi chung nhịp _poll_slot với luồng hỏi trạng thái để nhiều batch xong
    cùng lúc không dồn quá 50 request/phút; bị 429 thì chờ 30-60s rồi thử lại."""
    import random
    import anthropic
    for i in range(tries):
        try:
            _poll_slot()
            return list(client().messages.batches.results(bid))
        except anthropic.RateLimitError:
            if i == tries - 1:
                raise
            w = 30 + random.uniform(0, 30)
            log.warning("Tải kết quả batch %s bị giới hạn 50 request/phút, chờ %.0fs", bid, w)
            time.sleep(w)
        except _net_errors() as e:
            if i == tries - 1:
                raise
            log.warning("Lỗi mạng khi tải kết quả batch %s (%s), thử lại", bid, type(e).__name__)
            time.sleep(C.BATCH_POLL_SEC)


def results(bid, model):
    for e in _fetch_results(bid):
        if e.result.type == "succeeded":
            yield e.custom_id, parse(e.result.message, model)
        else:
            log.warning("Batch %s / %s: %s", bid, e.custom_id, e.result.type)
            yield e.custom_id, None
