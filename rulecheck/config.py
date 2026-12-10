"""Cấu hình chung. Mọi giá trị có thể ghi đè bằng biến môi trường hoặc file .env."""
import os

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass


def _i(k, d): return int(os.getenv(k, d))
def _f(k, d): return float(os.getenv(k, d))
def _b(k, d): return str(os.getenv(k, d)).lower() in ("1", "true", "yes")


# --- Ethopex ---
ETHOPEX_TOKEN = os.getenv("ETHOPEX_TOKEN", "")
ETHOPEX_API = os.getenv("ETHOPEX_API", "https://api.ethopex.dev")          # danh sách phim campaign
MULTI_API = os.getenv("MULTI_API", "https://api-multi-be.ethopex.dev")     # đẩy policy review

# --- Google Sheets / lưu trữ ---
SHEET_ID = os.getenv("SHEET_ID", "")
SHEET_TAB = os.getenv("SHEET_TAB", "Trang tính2")
GOOGLE_SA_JSON = os.getenv("GOOGLE_SA_JSON", "service_account.json")
DB_PATH = os.getenv("DB_PATH", "trangtinh2_pipeline.db")
WORK_DIR = os.getenv("WORK_DIR", "work")
YTDLP_COOKIES = os.getenv("YTDLP_COOKIES", "secrets/yt_cookies.txt")  # cookie YouTube của chính người dùng (xuất từ Chrome); không có file thì bỏ qua
KEEP_RAW = _b("KEEP_RAW", False)          # giữ lại mp4/frame gốc sau khi đã tạo lưới
DEFAULT_BATCH = _b("DEFAULT_BATCH", True)                  # mặc định dùng Batch API
DEFAULT_STOP_ON_FIRST = _b("DEFAULT_STOP_ON_FIRST", True)  # mặc định dừng ở tập vi phạm đầu tiên
WAVE_SIZE = _i("WAVE_SIZE", 5)             # batch + dừng sớm: số tập TỐI THIỂU mỗi phim/đợt
MAX_WAVES = _i("MAX_WAVES", 3)             # mỗi phim tối đa bấy nhiêu đợt: phim dài -> mỗi đợt nhiều tập hơn
                                           # (cỡ đợt = max(WAVE_SIZE, ceil(số tập / MAX_WAVES)); 48 tập -> 16/đợt)
WORKERS = _i("WORKERS", 5)                 # số luồng xử lý nặng CPU (ghi đè bằng --workers); 5 nhanh hơn 1 ~1,75 lần
STREAM = _b("STREAM", True)                # batch + dừng sớm: chạy dây chuyền theo từng phim (False = đợt chung kiểu cũ)
IO_WORKERS = _i("IO_WORKERS", 8)           # số luồng tải video/phụ đề cùng lúc (chờ mạng, không tốn CPU)
MOVIES_IN_FLIGHT = _i("MOVIES_IN_FLIGHT", 150)  # số phim đang chạy dở cùng lúc (mỗi phim có batch riêng); nhiều -> batch chậm thì máy vẫn có phim khác để xử lý


def threads_per_worker():
    """Chia lõi CPU cho Whisper/CLIP để các luồng không giành nhau."""
    # tối đa 4: M4 chỉ có 4 lõi hiệu năng cao, dùng thêm lõi tiết kiệm điện lại chậm hơn
    return max(1, min(4, (os.cpu_count() or 4) // max(1, WORKERS)))

# --- Bước 3: trích frame & lọc trùng ---
FRAME_INTERVAL = 3                         # đúng quy định: 3 giây / 1 frame
FRAME_WIDTH = _i("FRAME_WIDTH", 360)
FFMPEG_HWACCEL = os.getenv("FFMPEG_HWACCEL", "")   # "videotoolbox" = giải mã bằng phần cứng Mac: CPU ~1/4
                                                   # nhưng chậm hơn ~5 lần -> đo thực tế không nhanh hơn, mặc định tắt
DOWNLOAD_TIMEOUT = _i("DOWNLOAD_TIMEOUT", 240)  # giây tối đa để tải 1 tập (stream)
MOVIE_WAVE_TIMEOUT = _i("MOVIE_WAVE_TIMEOUT", 0)  # 0 = tắt: tính cả thời gian xếp hàng CPU nên loại nhầm phim bình thường (lô 0712b); chống treo đã có DOWNLOAD_TIMEOUT + timeout trình duyệt
YT_MAX_MIN = _i("YT_MAX_MIN", 60)  # video YouTube dài hơn -> bỏ qua (tốn CPU), tổng hợp sau
YT_RES = _i("YT_RES", 360)                         # YouTube/Dailymotion: tải bản ~360p (đủ cho khung 360px)
PHASH_THRESHOLD = _i("PHASH_THRESHOLD", 12)  # <=12: cùng cảnh, chỉ khác phụ đề; >=16 đã là cảnh khác (đo trên phim thật)

# --- Trình duyệt chạy ngầm (NetShort) ---
BROWSER_TABS = _i("BROWSER_TABS", 3)      # số tab mở cùng lúc
BROWSER_GAP = _f("BROWSER_GAP", 1.5)      # giây tối thiểu giữa 2 lần mở trang (mọi tab)

# --- Bước 4: lọc sơ bộ cục bộ ---
USE_PLATFORM_SUBS = _b("USE_PLATFORM_SUBS", True)  # có phụ đề rời (My Muse, YouTube) thì khỏi Whisper
YT_SUB_LANGS = os.getenv("YT_SUB_LANGS", "en-orig,en,.*-orig")  # thứ tự ưu tiên phụ đề YouTube
DISABLE_PREFILTER = _b("DISABLE_PREFILTER", False)
CLIP_MODEL = os.getenv("CLIP_MODEL", "openai/clip-vit-base-patch32")
CLIP_THRESHOLD = _f("CLIP_THRESHOLD", 0.55)  # 0.30 gắn cờ ~50% frame phim thường; 0.55 ~15%
CLIP_DEVICE = os.getenv("CLIP_DEVICE", "auto")      # auto = GPU Mac (mps) nếu có, không thì cpu
                                                    # ov:GPU / ov:CPU = qua OpenVINO (máy Intel, cần pip install openvino)
CLIP_OV_PRECISION = os.getenv("CLIP_OV_PRECISION", "")  # "f32" để khớp torch tuyệt đối; trống = mặc định thiết bị
NUDE_COREML = _b("NUDE_COREML", True)               # NudeNet chạy qua Core ML (Neural Engine/GPU), đỡ CPU
WHISPER_BACKEND = os.getenv("WHISPER_BACKEND", "faster")  # faster = CPU | mlx = GPU Apple | hybrid = GPU rảnh thì GPU, không thì CPU
MLX_WHISPER_MODEL = os.getenv("MLX_WHISPER_MODEL", "mlx-community/whisper-small-mlx")
WHISPER_BEAM = _i("WHISPER_BEAM", 1)       # 1 = giải mã nhanh: ~40% nhanh hơn beam 5, lời thoại giống ~99%
WHISPER_DEVICE = os.getenv("WHISPER_DEVICE", "cpu")  # "mps" = GPU Mac (thử nghiệm, nhanh thêm ~15%)
WHISPER_MODEL = os.getenv("WHISPER_MODEL", "tiny")  # tiny: nhanh nhất, nghe kém hơn base (đổi lấy tốc độ); base/small chính xác hơn
WHISPER_LANG = os.getenv("WHISPER_LANG") or None
NEIGHBORS = _i("NEIGHBORS", 1)             # gửi kèm ±N frame quanh frame bị gắn cờ
KEYWORDS_FILE = os.getenv("KEYWORDS_FILE", "keywords.txt")
TRANSCRIPT_MAX_CHARS = _i("TRANSCRIPT_MAX_CHARS", 1000)  # dài hơn thì chỉ gửi câu trúng từ khóa + câu xung quanh
TRANSCRIPT_CONTEXT = _i("TRANSCRIPT_CONTEXT", 1)        # số câu thoại kèm trước/sau mỗi câu trúng từ khóa

# --- Bước 5: lưới ảnh (ô dọc 9:16, cạnh dài <= 1568px để không bị resize) ---
FLAG_COLS, FLAG_ROWS, FLAG_TILE_W = 4, 4, _i("FLAG_TILE_W", 220)            # ~115 token/frame
CONFIRM_COLS, CONFIRM_ROWS, CONFIRM_TILE_W = 6, 6, _i("CONFIRM_TILE_W", 146)  # ~50 token/frame

# --- Bước 6–8: model (Gemini API) ---
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY", "")
MODEL_SCREEN = os.getenv("MODEL_SCREEN", "gemini-3.1-flash-lite")   # soi mọi tập (vai trò Haiku cũ), model rẻ nhất
MODEL_ESCALATE = os.getenv("MODEL_ESCALATE", "gemini-3.5-flash-lite")  # soi lại ca mơ hồ (vai trò Sonnet cũ); mạnh hơn: gemini-3.8-flash
ESCALATE_SYNC = _b("ESCALATE_SYNC", False)  # True = chế độ batch nhưng model mạnh gọi trực tiếp (nhanh hơn, giá gấp đôi)
HAIKU_ONLY = _b("HAIKU_ONLY", True)   # (mặc định bật, quyết định của người dùng 2026-12-09) True = chỉ dùng MODEL_SCREEN, không chuyển MODEL_ESCALATE, không ra NEED_REVIEW:
                                      # tập "chưa chắc" coi như không vi phạm -> phim không có vi phạm rõ = safe;
                                      # chưa chắc Sexual nhưng có violent rõ -> medium (chọn mức nhẹ hơn)
                                      # (giữ tên cũ để .env trên các máy không phải sửa)
ESCALATE_ON_FINDINGS =_b("ESCALATE_ON_FINDINGS", False)  # True = cho model mạnh xác nhận mọi phát hiện
SCREEN_THINKING = os.getenv("SCREEN_THINKING", "minimal")  # thinking_level của MODEL_SCREEN: minimal | low | medium | high (rỗng = mặc định model)
MAX_TOKENS = _i("MAX_TOKENS", 4000)                     # MODEL_SCREEN; Gemini tính cả token suy nghĩ
ESCALATE_MAX_TOKENS = _i("ESCALATE_MAX_TOKENS", 8000)   # MODEL_ESCALATE, gồm cả token suy nghĩ
ESCALATE_EFFORT = os.getenv("ESCALATE_EFFORT", "low")   # thinking_level của MODEL_ESCALATE: low | medium | high
MEDIA_RESOLUTION = os.getenv("MEDIA_RESOLUTION", "medium")  # token mỗi ảnh lưới: low 280 | medium 560 | high 1120 (rỗng = mặc định model)
API_TIMEOUT_SEC = _i("API_TIMEOUT_SEC", 300)
TRANSLATE_GENERAL = _b("TRANSLATE_GENERAL", True)  # dịch cột F (thể loại + tóm tắt) sang tiếng Việt
TRANSLATE_MODEL = os.getenv("TRANSLATE_MODEL", "")  # rỗng = dùng chung MODEL_SCREEN (gemini-3.5-flash miễn phí chỉ 5 lần/phút)
CONTEXT_CACHE = _b("CONTEXT_CACHE", True)  # lưu sẵn hướng dẫn kiểm duyệt ở Google: phần lặp lại chỉ tính ~10% giá (cần >= 1024 token)
CACHE_TTL_SEC = _i("CACHE_TTL_SEC", 3 * 3600)  # cache sống bao lâu; còn < 2/3 thời gian thì tạo cache mới
GEMINI_RPM = _i("GEMINI_RPM", 0)  # trần số lần gọi trực tiếp/phút cho mỗi model (gói miễn phí: 15/phút -> đặt 14, kèm DEFAULT_BATCH=0)
BATCH_POLL_SEC = _i("BATCH_POLL_SEC", 20)
API_POLL_RPM = _i("API_POLL_RPM", 30)  # trần số request hỏi trạng thái / tải kết quả batch mỗi phút
# Gemini giới hạn 100 batch đang chạy cùng lúc cho MỖI KEY (quota generate_content_batch_active_concurrent_batches),
# 4 máy dùng chung key -> mỗi máy tối đa 20 batch đang chạy (để dư 20 cho lúc gửi lại / máy khác).
GEMINI_MAX_ACTIVE_BATCHES = _i("GEMINI_MAX_ACTIVE_BATCHES", 20)
BATCH_MAX_BYTES = _i("BATCH_MAX_BYTES", 500 * 1024 * 1024)  # mỗi file JSONL batch (Gemini cho tới 2 GB)
