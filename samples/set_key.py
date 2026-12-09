"""Form nhỏ trên máy này để nhập GEMINI_API_KEY vào .env (key không đi qua chat).

    python samples/set_key.py     # rồi mở http://127.0.0.1:8765

Chỉ nghe trên 127.0.0.1. Key được thử với 2 model trong MODEL_SCREEN rồi mới ghi vào .env (quyền 600).
Tự tắt sau khi lưu thành công.
"""
import html
import os
import re
import sys
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ENV = ROOT / ".env"

PAGE = """<!doctype html><meta charset="utf-8"><title>Nhập key Gemini</title>
<style>body{{font:16px system-ui;max-width:520px;margin:60px auto;padding:0 16px}}
input{{width:100%;padding:10px;font:inherit;box-sizing:border-box}}button{{margin-top:12px;padding:10px 18px;font:inherit}}
.msg{{margin-top:16px;padding:10px;border-radius:6px;background:#f2f2f2;white-space:pre-wrap}}</style>
<h2>Nhập key Gemini (trả phí)</h2>
<p>Key được lưu vào <code>{env}</code> trên máy này, không gửi đi đâu khác ngoài Google để kiểm tra.</p>
<form method="post"><input type="password" name="key" placeholder="GEMINI_API_KEY" autofocus required>
<button>Kiểm tra và lưu</button></form>{msg}"""


def test_key(key):
    from google import genai
    c = genai.Client(api_key=key)
    models = [m.strip() for m in os.getenv("MODEL_SCREEN", "gemini-3.1-flash-lite").split(",") if m.strip()]
    out = []
    for m in models:
        try:
            c.models.generate_content(model=m, contents="Trả lời: OK",
                                      config={"max_output_tokens": 20})
            out.append(f"OK  {m}")
        except Exception as e:
            out.append(f"LỖI {m}: {str(e)[:160]}")
    return all(x.startswith("OK") for x in out), "\n".join(out)


def save_key(key):
    text = ENV.read_text(encoding="utf-8") if ENV.exists() else ""
    line = f"GEMINI_API_KEY={key}"
    text = re.sub(r"(?m)^GEMINI_API_KEY=.*$", line, text) if "GEMINI_API_KEY=" in text else line + "\n" + text
    ENV.write_text(text, encoding="utf-8")
    os.chmod(ENV, 0o600)


class H(BaseHTTPRequestHandler):
    def _send(self, msg=""):
        body = PAGE.format(env=html.escape(str(ENV)), msg=msg).encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self._send()

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        key = urllib.parse.parse_qs(self.rfile.read(n).decode()).get("key", [""])[0].strip()
        if not re.fullmatch(r"[A-Za-z0-9._\-]{20,200}", key):
            return self._send('<div class="msg">Key không đúng định dạng.</div>')
        ok, report = test_key(key)
        if not ok:
            return self._send(f'<div class="msg">Key chưa dùng được, chưa lưu:\n{html.escape(report)}</div>')
        save_key(key)
        self._send(f'<div class="msg">Đã lưu key vào .env.\n{html.escape(report)}\nCó thể đóng trang này.</div>')
        print("Đã lưu key mới vào .env", flush=True)
        threading.Thread(target=self.server.shutdown, daemon=True).start()

    def log_message(self, *a):  # không ghi log request (tránh lộ dữ liệu form)
        pass


if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))
    from rulecheck import config  # noqa: F401  (nạp .env -> MODEL_SCREEN)
    srv = HTTPServer(("127.0.0.1", 8765), H)
    print("Mở http://127.0.0.1:8765 để nhập key", flush=True)
    srv.serve_forever()
