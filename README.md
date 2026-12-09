# rulecheck – Check rule phim (Sexual / dangerous violent, offensive) tiết kiệm token

> **Nhánh `gemini-api`:** bản này gọi **Gemini API** (thư viện `google-genai`) thay cho Claude API. Cần `GEMINI_API_KEY` trong `.env`.
> Mặc định chọn cấu hình **rẻ nhất**: `MODEL_SCREEN=gemini-3.1-flash-lite` (suy nghĩ `minimal`), `MODEL_ESCALATE=gemini-3.5-flash-lite`, mọi lời gọi đi qua Batch (giảm 50%), ảnh lưới ở độ phân giải `medium` (560 token/ảnh). Chỉ soi **một vòng** (`HAIKU_ONLY=1` mặc định): không soi lại ca mơ hồ, chưa chắc thì chọn mức nhẹ hơn (chưa chắc → safe; có violent rõ, chưa chắc sexual → medium). Muốn soi lại bằng model mạnh: `HAIKU_ONLY=0`, `MODEL_ESCALATE=gemini-3.8-flash`. Muốn ảnh nét hơn: `MEDIA_RESOLUTION=high`.
> **Gói miễn phí (không bật thanh toán):** không dùng được Batch API (lỗi 400 FAILED_PRECONDITION) và giới hạn 15 lần gọi/phút cho mỗi model. Đặt trong `.env`: `DEFAULT_BATCH=0` và `GEMINI_RPM=14`. Muốn nhanh gấp đôi: `MODEL_SCREEN=gemini-3.1-flash-lite,gemini-3.5-flash-lite` (mỗi model có hạn mức riêng → 28 lần gọi/phút).
> Nhãn risk/medium/safe, cột F/G/H, DB và file CSV giữ nguyên định dạng như nhánh `main`. Kiểm tra key: `python samples/check_key.py`.

## Cài đặt
```bash
# cần Python 3.10+ và ffmpeg trong PATH
pip install -r requirements.txt
cp .env.example .env        # điền GEMINI_API_KEY, SHEET_ID, đường dẫn service_account.json
```
Nhớ share Google Sheet cho email của Service Account (quyền Editor).

Hỗ trợ: ReelShort, DramaBox, My Muse, YouTube (NetShort cần `netshort_client.py`).
YouTube cần `yt-dlp` bản mới và Node.js: `brew install yt-dlp`. Gặp lỗi 403 thì chạy `brew upgrade yt-dlp`.

## Chạy
```bash
# Thử 1 phim, in kết quả ra màn hình, không ghi Sheet
python -m rulecheck run --url "https://www.reelshort.com/..." --free 10 --no-sync

# Chạy theo dòng Sheet (đọc URL ở cột D, ghi F/G/H)
python -m rulecheck run --rows 5,7-20 --free 10

# Mặc định: Batch API (~50% giá) + dừng khi gặp Sexual (risk), chạy theo đợt 5 tập/phim (≤15 tập → ≤3 đợt)
python -m rulecheck run --rows 5-200 --workers 5
#   --no-batch: gọi thường, có kết quả ngay   |   --no-stop-on-first: soi đủ mọi tập
python -m rulecheck collect     # lấy riêng kết quả batch còn dở (lần run sau cũng tự lấy)
python -m rulecheck sync        # đẩy lại các dòng chưa ghi được lên Sheet
```
### Chạy từ file CSV (không cần Sheet)
```bash
# movies.csv: cột row,url,free — url là link nền tảng hoặc file meta .json; free để trống = lấy theo nền tảng
python -m rulecheck run --input movies.csv --no-sync     # -> movies_results.csv
python -m rulecheck export -o results.csv                # xuất lại toàn bộ kết quả trong DB
```
File kết quả có cột `row,url,general,checking,review,n_eps,tokens_in,tokens_out,status` (general/checking/review = F/G/H), UTF-8 có BOM để Excel mở đúng tiếng Việt. `status` = `done` / `NEED_REVIEW` / `error: ...`.
`--workers 5`: xử lý 5 phim song song, dùng chung model (trên M4 nhanh hơn ~1,7 lần so với 1 luồng).
Phát hiện có mức độ `clear`/`borderline`; chỉ `clear` vào cột G/H.
Thử không tốn API: `python samples/run_mock.py run --input samples/real.csv --free 3 --no-sync` (Gemini giả lập).

### Lấy phim từ Ethopex và đẩy kết quả
```bash
# 300 phim not_yet: ưu tiên campaign movie-running, thiếu thì bù từ /api/v2/contents
python -m rulecheck fetch --limit 300 -o runs/batch.csv
#   tự bỏ: phim trùng, phim đã có kết quả trong DB (--include-scanned để lấy lại),
#   id trong known_bad_ids.txt (--skip-file), nền tảng chưa hỗ trợ;  --no-contents: chỉ lấy campaign
# Chia việc nhiều máy (không trùng phim): chỉ lấy từ contents, content_id % 3 == phần dư của máy
python -m rulecheck fetch --limit 300 --id-div 3 --id-mod 1 -o runs/batch.csv   # PC1 (PC2: --id-mod 2)
python -m rulecheck run --input runs/batch.csv --no-sync
python -m rulecheck push --input runs/batch.csv          # xem trước; thêm --yes để gửi thật
```

`--free N` là số tập miễn phí tối đa. ReelShort/DramaBox đã tự lấy đúng số tập mở khóa, `--free` chỉ dùng để giới hạn thêm. Nên truyền tham số này, vì không phải nền tảng nào cũng trả cờ khóa tập.

## 8 bước nằm ở đâu
| # | Bước | File |
|---|------|------|
| 1 | Gọi API độc lập cho từng tập, không làm trong chat | `llm.call` / `pipeline.screen` |
| 2 | Cột F lấy từ backend, ghép bằng code | `resolvers.py` |
| 3 | Trích 3s/frame + lọc trùng pHash (giữ mốc thời gian gốc) | `frames.extract_frames`, `frames.dedup` |
| 4 | Lọc sơ bộ trên máy: NudeNet + CLIP + Whisper + `keywords.txt` | `prefilter.py` |
| 5 | Lưới 4×4 cho frame bị gắn cờ, 6×6 cho frame còn lại (vẫn đủ 100%) | `frames.make_grids` |
| 6 | model soi nhanh soi trước, model mạnh chỉ xử lý ca `uncertain`; Gemini tự cache ngầm phần system prompt | `llm.py`, `pipeline._pending` |
| 7 | Batch API (mặc định), chạy theo đợt khi dừng sớm, có lưu batch id để chạy tiếp | `llm.submit/wait/results` |
| 8 | Model trả JSON theo schema bắt buộc (`response_json_schema`); code ghép chuỗi G/H | `llm.TOOL`, `pipeline.aggregate` |

Kết quả lưu ở các bảng `rc_episode`, `rc_movie`, `rc_batch` trong `trangtinh2_pipeline.db`. Các bảng này tách riêng, không đụng schema cũ. Khi chạy lại, những tập đã có kết quả sẽ được bỏ qua.

## Cần kiểm tra / tinh chỉnh khi chạy thật
- **Resolver:** ReelShort và DramaBox đọc `__NEXT_DATA__` rồi tìm khóa theo kiểu đệ quy. Nếu link video không có sẵn trong payload trang (phải gọi thêm API theo từng tập), hãy bổ sung vào `resolvers.py`, hoặc dùng `--meta meta.json`.
- **NetShort:** đặt hàm handshake RSA/AES hiện có vào `netshort_client.py` với tên `episode_info(short_play_id) -> dict`.
- **Ngưỡng lọc:** `CLIP_THRESHOLD`, `NUDE_CLASSES`, `PHASH_THRESHOLD`. Nên chạy trên vài phim đã biết kết quả để chỉnh. Ngưỡng thấp thì an toàn hơn nhưng tốn hơn.
- **Cache:** Gemini tự cache ngầm (implicit caching) khi phần đầu yêu cầu giống nhau và đủ dài; system prompt hiện ~700 token nên có thể chưa đủ ngưỡng.
- **Thiếu model cục bộ:** nếu NudeNet/CLIP không cài được, mọi frame (đã lọc trùng) sẽ đi vào lưới 4×4. Vẫn chạy đúng, chỉ tốn hơn.
- **Ca còn mơ hồ sau model mạnh:** được ghi `[Tập N: cần người xem lại – ...]` trong cột H.
