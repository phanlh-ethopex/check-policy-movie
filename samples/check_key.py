"""Kiểm tra Gemini API key trong .env mà không tốn token (chỉ hỏi thông tin model)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from rulecheck import config as C  # noqa: E402  (nạp .env)
from google import genai  # noqa: E402
from google.genai import errors  # noqa: E402

if not C.GEMINI_API_KEY:
    sys.exit("Chưa có API key: thêm GEMINI_API_KEY=... vào .env")
try:
    cl = genai.Client(api_key=C.GEMINI_API_KEY)
    for m in {x.strip() for x in f"{C.MODEL_SCREEN},{C.MODEL_ESCALATE}".split(",") if x.strip()}:
        info = cl.models.get(model=m)
        print(f"OK  {info.name} ({info.display_name})")
    print("API key hợp lệ, dùng được cả 2 model.")
except errors.ClientError as e:
    if e.code in (400, 401, 403):
        sys.exit(f"Key sai, bị thu hồi hoặc chưa bật Gemini API: {e.message}")
    if e.code == 404:
        sys.exit(f"Key đúng nhưng không truy cập được model: {e.message}")
    raise
except Exception as e:  # lỗi mạng
    sys.exit(f"Không kết nối được tới API (kiểm tra mạng): {e}")
