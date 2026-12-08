"""Kiểm tra API key trong .env mà không tốn token (chỉ hỏi thông tin model)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from rulecheck import config as C  # noqa: E402  (nạp .env)
import anthropic  # noqa: E402

try:
    cl = anthropic.Anthropic()
    for m in (C.MODEL_SCREEN, C.MODEL_ESCALATE):
        info = cl.models.retrieve(m)
        print(f"OK  {info.id} ({info.display_name})")
    print("API key hợp lệ, dùng được cả 2 model.")
except anthropic.AuthenticationError:
    sys.exit("Key sai hoặc đã bị thu hồi. Kiểm tra lại ANTHROPIC_API_KEY trong .env")
except anthropic.NotFoundError as e:
    sys.exit(f"Key đúng nhưng không truy cập được model: {e.message}")
except anthropic.APIConnectionError:
    sys.exit("Không kết nối được tới API (kiểm tra mạng)")
except TypeError as e:
    sys.exit(f"Chưa có API key: {e}")
