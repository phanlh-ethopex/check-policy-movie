"""Bước 1 (gọi API độc lập từng tập), 6 (model soi nhanh -> model mạnh cho ca mơ hồ),
7 (Batch API), 8 (output JSON ngắn theo schema bắt buộc). Dùng Gemini API (google-genai)."""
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
    """Key lấy từ GEMINI_API_KEY (hoặc GOOGLE_API_KEY) trong .env."""
    global _client
    with _client_lock:
        if _client is None:
            from google import genai
            from google.genai import types
            _client = genai.Client(
                api_key=C.GEMINI_API_KEY or None,
                http_options=types.HttpOptions(
                    api_version="v1beta",  # context caching chỉ có ở v1beta
                    timeout=C.API_TIMEOUT_SEC * 1000,
                    retry_options=types.HttpRetryOptions(attempts=6, initial_delay=2, max_delay=60)))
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
- Luôn trả lời bằng đúng 1 đối tượng JSON theo schema đã cho, kể cả khi không có phát hiện (findings rỗng). Không viết thêm văn bản ngoài JSON.
- Mỗi phát hiện phải ghi severity:
  "clear" = thấy rõ trên hình/lời thoại và ĐẠT tiêu chí SEXUAL/VIOLENT ở trên.
  "borderline" = có yếu tố liên quan nhưng chưa tới ngưỡng (vd: không có máu, chỉ đe dọa chung chung, gợi cảm nhẹ, trang phục hở vừa phải). Nếu mô tả của bạn cần các cụm "không có máu", "không rõ", "chưa thấy", "vừa phải", "không lộ liễu" thì đó là borderline, KHÔNG phải clear (trừ lời thoại kích dục/tục tĩu: vẫn là clear dù hình ảnh không lộ liễu).
  Khi phân vân giữa clear và borderline, hãy tự quyết theo tiêu chí; KHÔNG dùng uncertain cho trường hợp này.
- Gộp các khung liên tiếp cùng hành vi thành 1 phát hiện: start = nhãn khung đầu, end = nhãn khung cuối + 3 giây. Không tạo 2 phát hiện cùng loại có thời gian chồng lấn. Tối đa 8 phát hiện mỗi tập, ưu tiên các phát hiện clear nghiêm trọng nhất.
- description: tiếng Việt, ngôn từ lâm sàng, khách quan, trung lập, không giật gân, tối đa 25 từ.
- uncertain = true CHỈ KHI cả hai điều sau đúng: (1) có khung nghi vấn nhưng ảnh quá nhỏ/mờ để nhìn rõ; (2) nếu đúng là vi phạm thì nó thuộc một loại (sexual/violent) mà tập này CHƯA có phát hiện clear nào. Ghi loại đó vào uncertain_category, mốc thời gian và lý do vào uncertain_note. Các trường hợp khác: uncertain = false, uncertain_category = "none"."""

TOOL = {
    "name": "report_episode",
    "description": "Kết quả kiểm duyệt của một tập phim (Gemini trả về JSON đúng schema này).",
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
            "general_vi": {
                "type": "object",
                "description": "Chỉ điền khi được yêu cầu dịch thông tin phim; nếu không thì bỏ qua trường này.",
                "properties": {"tags": {"type": "array", "items": {"type": "string"}},
                               "intro": {"type": "string"}},
                "required": ["tags", "intro"],
            },
        },
        "required": ["findings", "uncertain", "uncertain_category", "uncertain_note"],
        "additionalProperties": False,
    },
}


def _img(path):
    return {"inline_data": {"mime_type": "image/jpeg", "data": Path(path).read_bytes()}}


# Phim cần kiểm duyệt nội dung nhạy cảm: tắt bộ lọc an toàn của Gemini để model xem và báo cáo được.
# (Nội dung cấm tuyệt đối vẫn có thể bị chặn -> parse() coi như refusal, tập được ghi "cần xem tay".)
SAFETY = [{"category": c, "threshold": "OFF"} for c in (
    "HARM_CATEGORY_HARASSMENT", "HARM_CATEGORY_HATE_SPEECH",
    "HARM_CATEGORY_SEXUALLY_EXPLICIT", "HARM_CATEGORY_DANGEROUS_CONTENT")]

SCHEMA = TOOL["input_schema"]


def _model_opts(role):
    """Model soi nhanh: suy nghĩ ít (SCREEN_THINKING). Model mạnh cho ca mơ hồ: ESCALATE_EFFORT.
    Với Gemini, max_output_tokens tính cả token suy nghĩ."""
    if role == C.MODEL_ESCALATE:
        level, mx = C.ESCALATE_EFFORT, C.ESCALATE_MAX_TOKENS
    else:
        level, mx = C.SCREEN_THINKING, C.MAX_TOKENS
    out = {"max_output_tokens": mx}
    if C.MEDIA_RESOLUTION:
        out["media_resolution"] = "MEDIA_RESOLUTION_" + C.MEDIA_RESOLUTION.upper()
    if level:
        out["thinking_config"] = {"thinking_level": level}
    return out


_cache_lock = threading.Lock()
_caches = {}  # model -> (tên cache, hạn dùng epoch); None = model không cache được


def cached_system(model):
    """Tên cached content chứa SYSTEM cho model này (tạo/làm mới khi sắp hết hạn). None = không dùng cache."""
    if not C.CONTEXT_CACHE:
        return None
    with _cache_lock:
        cur = _caches.get(model, ())
        if cur is None:
            return None
        if cur and cur[1] - time.time() > C.CACHE_TTL_SEC * 2 / 3:
            return cur[0]
        try:
            cc = client().caches.create(model=model, config={
                "system_instruction": SYSTEM, "ttl": f"{C.CACHE_TTL_SEC}s", "display_name": "rulecheck-system"})
            _caches[model] = (cc.name, time.time() + C.CACHE_TTL_SEC)
            log.info("Context cache %s cho %s (%s token)", cc.name, model,
                     getattr(cc.usage_metadata, "total_token_count", "?"))
            return cc.name
        except Exception as e:
            log.warning("Không tạo được context cache cho %s (%s) -> gửi hướng dẫn đầy đủ", model, e)
            _caches[model] = None
            return None


def build_params(p, model, role=None):
    """-> {"model", "contents", "config"} theo kiểu google-genai (snake_case)."""
    where = (f"đoạn {p['span'][0]}–{p['span'][1]} của video gốc (nhãn mm:ss là thời gian trong video gốc)"
             if p.get("span") else f"thời lượng ~{p['duration']}")
    parts = [{"text": f"Tập {p['ep']}, {where}. Bộ lọc cục bộ: {p['flag_summary']}."}]
    if p["flag_grids"]:
        parts.append({"text": f"{len(p['flag_grids'])} lưới frame bị gắn cờ:"})
        parts += [_img(g) for g in p["flag_grids"]]
    if p["confirm_grids"]:
        parts.append({"text": f"{len(p['confirm_grids'])} lưới frame còn lại:"})
        parts += [_img(g) for g in p["confirm_grids"]]
    if p.get("transcript"):
        parts.append({"text": "Lời thoại tự động:\n" + p["transcript"]})
    if p.get("general_src"):  # gộp dịch cột F vào lời gọi tập đầu -> không tốn thêm lượt gọi
        parts.append({"text": "VIỆC PHỤ (không ảnh hưởng kiểm duyệt): dịch thông tin phim dưới đây sang "
                              "tiếng Việt tự nhiên, giữ nguyên tên riêng, không thêm bớt ý, ghi vào trường "
                              "general_vi {tags, intro}:\n"
                              + json.dumps(p["general_src"], ensure_ascii=False)})
    return {
        "model": model,
        "contents": [{"role": "user", "parts": parts}],
        "config": {
            # hướng dẫn cố định: lấy từ context cache (rẻ ~10%), không tạo được cache thì gửi đầy đủ
            **({"cached_content": cache} if (cache := cached_system(model)) else {"system_instruction": SYSTEM}),
            "response_mime_type": "application/json",
            "response_json_schema": SCHEMA,
            "safety_settings": SAFETY,
            **_model_opts(role or model),
            **({"max_output_tokens": _model_opts(role or model)["max_output_tokens"] + 2000}
               if p.get("general_src") else {}),  # chừa chỗ cho bản dịch, tránh bị cắt mất kết quả soi
        },
    }


def _rest_request(params):
    """Chuyển build_params sang định dạng REST (camelCase) cho file JSONL của Batch API."""
    cfg = params["config"]
    parts = []
    for pt in params["contents"][0]["parts"]:
        if "inline_data" in pt:
            d = pt["inline_data"]
            parts.append({"inlineData": {"mimeType": d["mime_type"],
                                         "data": base64.b64encode(d["data"]).decode()}})
        else:
            parts.append({"text": pt["text"]})
    sys_part = ({"cachedContent": cfg["cached_content"]} if cfg.get("cached_content")
                else {"systemInstruction": {"parts": [{"text": cfg["system_instruction"]}]}})
    gen = {"responseMimeType": cfg["response_mime_type"],
           "responseJsonSchema": cfg["response_json_schema"],
           "maxOutputTokens": cfg["max_output_tokens"]}
    if "media_resolution" in cfg:
        gen["mediaResolution"] = cfg["media_resolution"]
    if "thinking_config" in cfg:
        gen["thinkingConfig"] = {"thinkingLevel": cfg["thinking_config"]["thinking_level"].upper()}
    return {
        "contents": [{"role": "user", "parts": parts}],
        **sys_part,
        "safetySettings": cfg["safety_settings"],
        "generationConfig": gen,
    }


def clear_findings(r):
    """Chỉ phát hiện đạt ngưỡng (kết quả cũ không có severity -> coi là clear)."""
    return [f for f in (r or {}).get("findings", []) if f.get("severity", "clear") == "clear"]


def stops_movie(r):
    """Dừng sớm chỉ khi đã chắc chắn là risk: có phát hiện SEXUAL mức clear.
    Mới có violent (medium) thì soi tiếp, vì tập sau có thể có sexual (-> risk)."""
    return any(f["category"] == "sexual" for f in clear_findings(r))


def needs_escalation(r):
    """Chuyển model mạnh khi model soi nhanh chưa chắc về một loại vi phạm mà tập chưa có phát hiện clear.
    Chưa chắc về loại đã có rồi thì không đổi kết quả cột G -> không tốn thêm tiền.
    HAIKU_ONLY (= chỉ dùng model soi nhanh): không bao giờ chuyển; phần "chưa chắc" bị bỏ qua."""
    if C.HAIKU_ONLY:
        return False
    if C.ESCALATE_ON_FINDINGS and clear_findings(r):
        return True
    if not r.get("uncertain"):
        return False
    have = {f["category"] for f in clear_findings(r)}
    cat = r.get("uncertain_category") or "none"
    return cat not in have  # "none" (vd lỗi/refusal/bị cắt) vẫn chuyển


_REFUSAL = {"SAFETY", "PROHIBITED_CONTENT", "BLOCKLIST", "SPII", "IMAGE_SAFETY",
            "IMAGE_PROHIBITED_CONTENT", "RECITATION", "MODEL_ARMOR"}


def _name(x):
    return getattr(x, "name", None) or (str(x) if x else None)


def _valid(out):
    if not isinstance(out, dict) or not isinstance(out.get("findings"), list):
        return False
    for f in out["findings"]:
        if not isinstance(f, dict) or f.get("category") not in ("sexual", "violent") \
                or not all(isinstance(f.get(k), str) for k in ("start", "end", "description")):
            return False
        if f.get("severity") not in ("clear", "borderline"):
            return False
    return True


def parse(resp, model):
    """resp: google.genai.types.GenerateContentResponse -> dict cùng định dạng như bản Claude."""
    cand = (resp.candidates or [None])[0]
    finish = _name(cand.finish_reason) if cand is not None else None
    block = _name(resp.prompt_feedback.block_reason) if resp.prompt_feedback else None
    text = ""
    if cand is not None and cand.content and cand.content.parts:
        text = "".join(pt.text for pt in cand.content.parts if pt.text and not pt.thought)
    out = None
    if text:
        try:
            out = json.loads(text)
        except ValueError:
            out = None
    stop = None
    if block or finish in _REFUSAL:
        stop = "refusal"
    elif finish == "MAX_TOKENS":
        stop = "max_tokens"
    if stop or not _valid(out):
        # refusal/max_tokens: JSON (nếu có) có thể bị cắt dở -> không tin
        why = {"refusal": f"model từ chối/bị chặn ({block or finish})",
               "max_tokens": "câu trả lời bị cắt do hết max_tokens"}.get(stop, "model không trả JSON đúng schema")
        out = {"findings": [], "uncertain": True, "uncertain_category": "none",
               "uncertain_note": f"{why}, cần xem tay"}
        out["stop_reason"] = stop or finish
    out.setdefault("uncertain", False)
    out.setdefault("uncertain_category", "none")
    out.setdefault("uncertain_note", "")
    u = resp.usage_metadata
    cached = (u.cached_content_token_count or 0) if u else 0
    out["usage"] = {"in": max(0, ((u.prompt_token_count or 0) if u else 0) - cached),
                    "out": ((u.candidates_token_count or 0) + (u.thoughts_token_count or 0)) if u else 0,
                    "cache_read": cached, "cache_write": 0}
    out["model"] = model
    out["final"] = model == C.MODEL_ESCALATE or not needs_escalation(out)
    return out


_rpm_lock = threading.Lock()
_rpm_next = {}


def _rpm_slot(model):
    """GEMINI_RPM = số lần gọi/phút cho TỪNG model. MODEL_SCREEN có thể ghi nhiều model cách nhau dấu phẩy:
    mỗi tập đi model rảnh sớm nhất -> hạn mức cộng dồn. Trả về tên model sẽ dùng."""
    models = [m.strip() for m in model.split(",") if m.strip()]
    if C.GEMINI_RPM <= 0:
        return models[0]
    gap = 60.0 / C.GEMINI_RPM
    with _rpm_lock:
        now = time.time()
        m = min(models, key=lambda x: _rpm_next.get(x, 0.0))
        t = max(now, _rpm_next.get(m, 0.0))
        _rpm_next[m] = t + gap
    if t > now:
        time.sleep(t - now)
    return m


_VI_PROMPT = (
    "Dịch đoạn thông tin phim dưới đây sang tiếng Việt tự nhiên. Giữ nguyên 2 nhãn "
    "\"[Chủ đề / Thể loại]:\" và \"[Nội dung chính]:\", giữ tên riêng (tên nhân vật, tên phim) như gốc, "
    "giữ xuống dòng. Phần nào đã là tiếng Việt thì giữ nguyên. Chỉ trả về bản dịch, không giải thích.\n\n")


def translate_vi(text):
    """Cột F -> tiếng Việt bằng TRANSLATE_MODEL. Lỗi/bị chặn thì trả nguyên văn (không làm hỏng phim)."""
    if not C.TRANSLATE_GENERAL or not (text or "").strip():
        return text
    try:
        m = _rpm_slot(C.TRANSLATE_MODEL or C.MODEL_SCREEN)
        r = client().models.generate_content(
            model=m, contents=_VI_PROMPT + text,
            config={"max_output_tokens": 4000, "safety_settings": SAFETY,
                    "thinking_config": {"thinking_level": "minimal"}})
        out = (r.text or "").strip()
        return out if "[Nội dung chính]" in out else text
    except Exception as e:  # noqa: BLE001
        log.warning("Dịch cột F lỗi (%s), giữ nguyên văn", e)
        return text


def call(p, model):
    real = _rpm_slot(model)
    params = build_params(p, real, role=model)
    out = parse(client().models.generate_content(**params), model)
    out["usage_model"] = real
    return out


# ---------- Batch API (file JSONL) ----------
def _is_429(e):
    return getattr(e, "code", None) == 429


_batch_slots = threading.BoundedSemaphore(max(1, C.GEMINI_MAX_ACTIVE_BATCHES))


def batch_slot():
    """Giữ 1 chỗ trong suốt thời gian 1 batch chạy (gửi -> lấy kết quả): máy này không bao giờ có quá
    GEMINI_MAX_ACTIVE_BATCHES batch đang chạy; phim khác chờ chỗ trống thay vì bị 429."""
    return _batch_slots


def _is_concurrent_limit(e):
    return _is_429(e) and "concurrent_batches" in str(e)


CONCURRENT_WAITS = (30, 60, 120, 300)  # rồi 300s mỗi lần, tổng tối đa CONCURRENT_MAX_SEC
CONCURRENT_MAX_SEC = 30 * 60


def _create_batch(lines, model):
    """Ghi JSONL -> upload -> tạo batch. Bị 429 thì chờ 30-60s rồi thử lại, tối đa 6 lần.
    Riêng 429 "quá số batch đang chạy" (cả 4 máy chung key): chờ 30/60/120/300s... tới 30 phút."""
    import random
    import tempfile
    from google.genai import errors
    d = Path(C.WORK_DIR) / "batches"
    d.mkdir(parents=True, exist_ok=True)
    fd, path = tempfile.mkstemp(suffix=".jsonl", dir=d)
    try:
        with open(fd, "w", encoding="utf-8") as f:
            f.writelines(lines)
        i = n_conc = 0
        t0 = time.time()
        up = None
        while True:
            try:
                up = up or client().files.upload(file=path, config={"display_name": Path(path).name,
                                                              "mime_type": "jsonl"})
                # batches.get không trả lại src -> ghi tên file đầu vào vào display_name để xoá sau
                return client().batches.create(model=model.split(",")[0].strip(), src=up.name,
                                               config={"display_name": "rulecheck-" + up.name}).name
            except errors.ClientError as e:
                if _is_concurrent_limit(e) and time.time() - t0 < CONCURRENT_MAX_SEC:
                    w = CONCURRENT_WAITS[min(n_conc, len(CONCURRENT_WAITS) - 1)] + random.uniform(0, 10)
                    n_conc += 1
                    log.warning("Key đã đủ số batch chạy cùng lúc (cả các máy), chờ %.0fs rồi gửi lại", w)
                    time.sleep(w)
                    continue
                if not _is_429(e) or i == 5:
                    raise
                i += 1
                w = 30 + random.uniform(0, 30)
                log.warning("Gửi batch bị giới hạn tốc độ (429), chờ %.0fs rồi thử lại", w)
                time.sleep(w)
    finally:
        Path(path).unlink(missing_ok=True)


def submit(items, model):
    """items: [(custom_id, payload)] -> [batch_name]"""
    ids, chunk, size = [], [], 0
    for cid, p in items:
        line = json.dumps({"key": cid, "request": _rest_request(build_params(p, model.split(",")[0].strip(), role=model))},
                          ensure_ascii=False) + "\n"
        sz = len(line.encode())
        if chunk and size + sz > C.BATCH_MAX_BYTES:
            ids.append(_create_batch(chunk, model))
            chunk, size = [], 0
        chunk.append(line)
        size += sz
    if chunk:
        ids.append(_create_batch(chunk, model))
    return ids


def _net_errors():
    from google.genai import errors
    try:
        import httpx  # có thể không có trong venv (google-genai bản cũ dùng requests)
        net = (httpx.TransportError,)
    except ImportError:
        net = ()
    import requests
    return (errors.ServerError, requests.exceptions.ConnectionError, requests.exceptions.Timeout,
            ConnectionError, TimeoutError) + net


_poll_lock = threading.Lock()
_poll_next = [0.0]


def _poll_slot():
    """Giới hạn chung số lần hỏi trạng thái batch (mọi luồng cộng lại) <= API_POLL_RPM/phút."""
    gap = 60.0 / max(1, C.API_POLL_RPM)
    with _poll_lock:
        now = time.time()
        t = max(now, _poll_next[0])
        _poll_next[0] = t + gap
    if t > now:
        time.sleep(t - now)


_DONE = {"JOB_STATE_SUCCEEDED", "JOB_STATE_FAILED", "JOB_STATE_CANCELLED", "JOB_STATE_EXPIRED"}
_waiting = set()          # batch đang có luồng chờ
_ended = set()            # batch đã xong (thành công hoặc hỏng)
_cv = threading.Condition()
_poller = [None]


def _poll_once():
    """1 vòng hỏi: batches.get cho từng batch đang chờ (đi theo nhịp _poll_slot)."""
    with _cv:
        want = set(_waiting) - _ended
    if not want:
        return
    done = set()
    for bid in want:
        _poll_slot()
        if _name(client().batches.get(name=bid).state) in _DONE:
            done.add(bid)
    with _cv:
        _ended.update(done)
        left = len(_waiting - _ended)
        _cv.notify_all()
    log.info("Hỏi trạng thái batch: %d xong, %d đang chờ", len(done), left)


def _poll_loop():
    from google.genai import errors
    while True:
        try:
            _poll_once()
        except _net_errors() as e:
            log.warning("Chưa hỏi được trạng thái batch (%s), thử lại sau %ss", type(e).__name__, C.BATCH_POLL_SEC)
        except errors.ClientError as e:
            if _is_429(e):
                log.warning("Hỏi trạng thái batch bị 429, thử lại sau %ss", C.BATCH_POLL_SEC)
            else:
                log.exception("Lỗi khi hỏi trạng thái batch, thử lại sau %ss", C.BATCH_POLL_SEC)
        except Exception:
            log.exception("Lỗi khi hỏi trạng thái batch, thử lại sau %ss", C.BATCH_POLL_SEC)
        with _cv:
            _cv.wait_for(lambda: bool(_waiting - _ended), timeout=None)
        time.sleep(C.BATCH_POLL_SEC)


def wait(bid):
    """Chờ batch xong. Một luồng chung hỏi trạng thái mọi batch đang chờ.
    Mạng lỗi / 429 thì luồng hỏi tự thử lại (batch vẫn chạy phía Google)."""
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


def _src_file(job, by_display=None):
    """Tên file JSONL đầu vào của batch. batches.get không trả lại src, nên lấy từ display_name:
    mới: "rulecheck-files/xxx"; cũ: "rulecheck-tmpXXX" <-> file display_name "tmpXXX.jsonl"."""
    src = getattr(job.src, "file_name", None) if job.src else None
    if src:
        return src
    dn = job.display_name or ""
    if dn.startswith("rulecheck-files/"):
        return dn[len("rulecheck-"):]
    if by_display and dn.startswith("rulecheck-"):
        return by_display.get(dn[len("rulecheck-"):] + ".jsonl")
    return None


def _drop_files(job):
    """Batch đã kết thúc: xoá file JSONL đầu vào (và file kết quả, đã tải về) khỏi kho file Gemini.
    Kho có trần 20 GB/project dùng chung mọi máy; file chỉ tự hết hạn sau 48 giờ."""
    for name in (_src_file(job), getattr(job.dest, "file_name", None) if job.dest else None):
        if not name:
            continue
        try:
            client().files.delete(name=name)
        except Exception as e:  # noqa: BLE001  (đã xoá / hết hạn / lỗi mạng: không ảnh hưởng kết quả)
            log.debug("Không xoá được %s: %s", name, e)


def cleanup_finished(batch_ids, dry_run=True):
    """Dọn file JSONL đầu vào của các batch DO MÁY NÀY GỬI (batch_ids lấy từ rc_batch trong DB của máy):
    xem lại trạng thái từng batch ngay trước khi xoá, chỉ xoá khi batch đã kết thúc; không đụng batch
    của máy khác, không đụng file kết quả. -> (số file đã/sẽ xoá, số byte)."""
    files = list(client().files.list(config={"page_size": 100}))
    sizes = {f.name: int(f.size_bytes or 0) for f in files}
    by_display = {f.display_name: f.name for f in files if f.display_name}
    n = b = 0
    for bid in batch_ids:
        if not str(bid).startswith("batches/"):
            continue  # batch Claude cũ
        try:
            job = client().batches.get(name=bid)
        except Exception as e:  # noqa: BLE001
            log.debug("Không đọc được %s: %s", bid, e)
            continue
        if _name(job.state) not in _DONE:
            continue
        name = _src_file(job, by_display)
        if name and name in sizes:
            n += 1
            b += sizes.pop(name)
            if not dry_run:
                try:
                    client().files.delete(name=name)
                except Exception as e:  # noqa: BLE001
                    log.debug("Không xoá được %s: %s", name, e)
    return n, b


def _fetch_results(bid, tries=10):
    """-> (state, [dòng JSONL kết quả]). Bị 429 / lỗi mạng thì chờ rồi thử lại."""
    import random
    from google.genai import errors
    for i in range(tries):
        try:
            _poll_slot()
            job = client().batches.get(name=bid)
            state = _name(job.state)
            if state != "JOB_STATE_SUCCEEDED":
                if state in _DONE:
                    _drop_files(job)
                return state, (job.error and str(job.error)), []
            if job.dest and job.dest.inlined_responses:
                _drop_files(job)
                return state, None, [{"key": (r.metadata or {}).get("key"), "_obj": r}
                                     for r in job.dest.inlined_responses]
            raw = client().files.download(file=job.dest.file_name)
            _drop_files(job)
            return state, None, [json.loads(ln) for ln in raw.decode("utf-8").splitlines() if ln.strip()]
        except errors.ClientError as e:
            if not _is_429(e) or i == tries - 1:
                raise
            w = 30 + random.uniform(0, 30)
            log.warning("Tải kết quả batch %s bị 429, chờ %.0fs", bid, w)
            time.sleep(w)
        except _net_errors() as e:
            if i == tries - 1:
                raise
            log.warning("Lỗi mạng khi tải kết quả batch %s (%s), thử lại", bid, type(e).__name__)
            time.sleep(C.BATCH_POLL_SEC)


def results(bid, model):
    """Batch hỏng/hết hạn: không trả gì -> các tập đó vẫn chưa có kết quả, vòng sau gửi lại."""
    from google.genai import types
    state, err, rows = _fetch_results(bid)
    if state != "JOB_STATE_SUCCEEDED":
        log.warning("Batch %s kết thúc với trạng thái %s: %s", bid, state, err)
        return
    for row in rows:
        cid = row.get("key")
        if "_obj" in row:
            resp, e = row["_obj"].response, row["_obj"].error
        else:
            resp = types.GenerateContentResponse.model_validate(row["response"]) if row.get("response") else None
            e = row.get("error") or row.get("status")
        if resp is not None:
            yield cid, parse(resp, model)
        else:
            log.warning("Batch %s / %s: %s", bid, cid, e)
            yield cid, None
