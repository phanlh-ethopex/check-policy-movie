# rulecheck – Luồng hoạt động

Tài liệu này giải thích chương trình chạy thế nào từ lúc nhận link phim đến lúc ra kết quả cột F/G/H, và **AI làm đúng những việc gì**.

---

## 1. Nhìn tổng thể

```
 movies.csv / Google Sheet (cột D)
          │  row, url, free
          ▼
 ┌─────────────────────────────┐
 │ B1. Lấy thông tin phim      │  code thường, không dùng AI
 │     (resolvers.py)          │  → tên, thể loại, tóm tắt, danh sách tập miễn phí
 └─────────────┬───────────────┘  → ra luôn CỘT F
               ▼
 ┌─────────────────────────────┐
 │ B2. Chuẩn bị từng tập        │  chạy trên máy, KHÔNG tốn token
 │     (frames.py, prefilter.py)│  tải video → cắt khung hình → lọc trùng
 │                              │  → nghe lời thoại → đánh dấu khung đáng ngờ
 └─────────────┬───────────────┘  → ghép lưới ảnh
               ▼
 ┌─────────────────────────────┐
 │ B3. Gemini soi từng tập      │  ★ PHẦN DUY NHẤT TỐN TIỀN API ★
 │     (llm.py)                 │  Vòng 1: Gemini 3.1 Flash-Lite soi mọi tập
 │                              │  Không soi lại (HAIKU_ONLY=1): chưa chắc → chọn mức nhẹ hơn
 └─────────────┬───────────────┘
               ▼
 ┌─────────────────────────────┐
 │ B4. Tổng hợp kết quả         │  code thường, không dùng AI
 │     (pipeline.aggregate)     │  → CỘT G (nhãn) và CỘT H (mô tả kèm mốc thời gian)
 └─────────────┬───────────────┘
               ▼
 SQLite (lưu vết, chạy lại không làm lại)  →  real_results.csv  /  Google Sheet F-G-H
```

---

## 2. AI làm những nhiệm vụ gì?

Chương trình có **2 loại AI** với vai trò rất khác nhau.

### 2a. AI trên máy (miễn phí, không quyết định vi phạm)

Ba model chạy trên máy. Chúng **không kết luận phim vi phạm hay không**, mà chỉ giúp tiết kiệm token bằng cách chọn khung nào cần gửi ảnh to, khung nào gửi ảnh nhỏ.

| Model | Việc làm | Kết quả |
|---|---|---|
| **NudeNet** | Tìm vùng hở hang trên từng khung (ngực, mông, bộ phận nhạy cảm…) | Gắn cờ `nude` cho khung |
| **CLIP** | So mỗi khung với các mô tả như "cảnh nóng trên giường", "vết thương chảy máu", "dí súng vào đầu"… | Gắn cờ `clip:sexual` / `clip:violent` nếu điểm ≥ 0,55 |
| **Whisper** (model `tiny`) | Nghe tiếng phim, chuyển thành lời thoại có mốc thời gian. **Chỉ chạy khi nền tảng không có phụ đề rời** | Bản lời thoại gửi kèm cho Gemini; câu nào trúng `keywords.txt` thì gắn cờ `speech` cho các khung quanh nó (±3 giây) |

Cờ có thể báo nhầm. Khung không bị gắn cờ **vẫn được gửi cho Gemini**, chỉ là ở dạng ảnh nhỏ hơn.

### 2b. Gemini (tốn tiền API, là phần ra kết luận)

Gemini chỉ làm **một việc**: xem một tập phim và báo cáo các đoạn vi phạm.

Mỗi tập được gửi thành **một lần gọi API riêng**. Các tập không biết gì về nhau, và Gemini không thấy thông tin tên hay thể loại phim.

**Gemini nhận vào:**
- Dòng mở đầu: số tập, thời lượng, tóm tắt bộ lọc trên máy (ví dụ `clip:violent×10, speech×3`).
- **Lưới 4×4:** các khung bị gắn cờ cùng 1 khung trước và 1 khung sau mỗi khung. Ảnh to, khoảng 115 token mỗi khung.
- **Lưới 6×6:** toàn bộ các khung còn lại. Ảnh nhỏ, khoảng 50 token mỗi khung.
- Mỗi ô ảnh có nhãn vàng `mm:ss` ghi thời điểm của khung đó.
- Lời thoại tự động. Dòng có `(!)` là dòng trúng từ khóa.

**Gemini phải làm:**
1. Đối chiếu với tiêu chí trong prompt:
   - **SEXUAL:** cảnh quan hệ hoặc mô phỏng; trang phục hở hang vượt ngưỡng; động chạm khiêu khích; bị chuốc thuốc kích dục; lời thoại tục tĩu, kích dục.
   - **VIOLENT:** vết thương hở rỉ máu, máu bắn, thi thể; dí súng, dao cứa cổ tay, dọa tự sát; ngược đãi người yếu thế hoặc trẻ em; lời thoại miệt thị người khuyết tật, sỉ nhục cực đoan.
   - **KHÔNG tính vi phạm:** cãi vã, tát không chảy máu, hôn khi mặc đủ quần áo, váy dạ hội hoặc đồ bơi trong bối cảnh không khiêu gợi…
   - **Cũng KHÔNG tính:** cầm hoặc rút súng mà không chĩa vào người, sẹo cũ, lời thoại chỉ nhắc lại bạo lực trong quá khứ, cảnh chỉ được ám chỉ mà không hiển thị.
2. Gộp các khung liên tiếp cùng hành vi thành một phát hiện. Mỗi phát hiện ghi mốc bắt đầu và kết thúc, cùng **mô tả tiếng Việt khách quan, tối đa 25 từ**. Không tạo hai phát hiện cùng loại có thời gian chồng lấn, tối đa 8 phát hiện mỗi tập.
3. **Ghi mức độ cho từng phát hiện:**
   - `clear`: thấy rõ và **đạt** tiêu chí.
   - `borderline`: có yếu tố liên quan nhưng **chưa tới ngưỡng**. Nếu mô tả phải dùng các cụm như "không có máu", "vừa phải", "không lộ liễu" thì phát hiện đó là `borderline`.
   - **Chỉ `clear` được tính vào cột G và H.** `borderline` vẫn lưu trong DB để kiểm tra lại khi cần.
4. Chỉ đặt `uncertain = true` khi **cả hai** điều sau đúng:
   - ảnh quá nhỏ hoặc mờ để nhìn rõ;
   - nếu đó đúng là vi phạm, nó thuộc một loại (sexual/violent) mà tập này **chưa có** phát hiện `clear` nào.

   Phân vân giữa `clear` và `borderline` thì Gemini tự quyết, không dùng `uncertain`.

**Gemini trả về** một đối tượng JSON theo schema bắt buộc (`response_json_schema`, nên luôn đúng định dạng):
```json
{
  "findings": [
    {"category": "violent", "start": "00:09", "end": "00:15",
     "severity": "clear",
     "description": "Nhân vật bị dí dao vào cổ, có vết cắt rỉ máu"}
  ],
  "uncertain": false,
  "uncertain_category": "none",
  "uncertain_note": ""
}
```

**Mặc định chỉ một vòng soi (`HAIKU_ONLY=1`):** không có vòng 2. Tập model soi nhanh còn chưa chắc thì coi như không vi phạm loại đó, tức là chọn mức nhẹ hơn: phim không có vi phạm rõ = safe; chưa chắc Sexual nhưng có Violent rõ = medium. Không có dòng "cần người xem lại". Đặt `HAIKU_ONLY=0` để bật lại vòng 2 như bảng dưới.

**Hai vòng soi (khi `HAIKU_ONLY=0`):**

| | Vòng 1: Gemini 3.1 Flash-Lite | Vòng 2: Gemini 3.5 Flash-Lite |
|---|---|---|
| Soi những tập nào | Tất cả các tập | Chỉ các tập vòng 1 chưa chắc về một loại vi phạm **chưa có** trong tập, hoặc bị từ chối, bị cắt giữa chừng, lỗi |
| Suy nghĩ (thinking) | Tối thiểu (`SCREEN_THINKING=minimal`) | Mức thấp (`ESCALATE_EFFORT=low`) |
| Giới hạn đầu ra (tính cả suy nghĩ) | 4.000 token | 8.000 token |
| Giá Batch (mỗi 1 triệu token, vào / ra) | 0,125 / 0,75 USD | 0,15 / 1,25 USD |

- **Kết quả model mạnh là chốt.** Nếu model mạnh vẫn chưa chắc thì tập đó được ghi "cần người xem lại".
- **Vòng 3:** chỉ thử lại những tập bị lỗi mạng hoặc lỗi API.
- **Giữ lại kết quả model soi nhanh:** khi model mạnh ghi đè, kết quả model soi nhanh được lưu vào trường `history` của tập trong DB, để biết vì sao tập đó phải chuyển model mạnh.
- **Xác nhận mọi phát hiện bằng model mạnh:** đặt `ESCALATE_ON_FINDINGS=1`. Mặc định tắt.

### 2c. Những việc AI **không** làm (code tự làm)
- Lấy tên phim, thể loại, tóm tắt, số tập miễn phí → cột F.
- Quyết định nhãn cột G: code đếm loại phát hiện.
- Ghép câu chữ cột H và sắp xếp theo tập và thời gian.
- Viết câu "Đã rà soát toàn diện… không phát hiện vi phạm" khi phim sạch.

---

## 3. Chi tiết từng bước

### B1. Lấy thông tin phim (`resolvers.py`)

| Nền tảng | Cách lấy |
|---|---|
| ReelShort | Mở trang `/movie/` để lấy danh sách tập và `paid_start` (tập 1 đến `paid_start-1` là miễn phí). Sau đó mở trang của từng tập miễn phí để lấy link video `.m3u8`. Nếu link cũ bị chuyển sang phim mới thì dùng link sau chuyển hướng. Mỗi trang tập đều được kiểm tra số tập, trang nào trả về sai tập thì bỏ qua. |
| DramaBox | Trang tập có sẵn `chapterList`. Chỉ lấy các tập `unlock = True`. Số tập lấy từ `indexStr` (đếm từ 1). |
| My Muse (`my-muse.ai/series/...` hoặc `/video/...`) | Mở trang `/video/<id>`. Trang có đủ danh sách tập, mỗi tập có `isFree` và link `.m3u8`. Chỉ lấy tập miễn phí. Thể loại lấy từ JSON-LD trên trang. |
| YouTube (`youtube.com/watch?v=...`) | Một video là cả phim. Dùng `yt-dlp` lấy thông tin rồi tải video gốc **một lần** (~360p, đủ cho khung 360px). **Mỗi chương (chapter) là một "tập"**; video không có chương, hoặc chương dài hơn 6 phút, thì cắt thành đoạn tối đa 5 phút. Mốc thời gian ở cột H là **thời gian thật trong video gốc**, mở YouTube tua tới là thấy. Video gốc bị xóa sau khi xử lý xong. |
| NetShort | Trang có thông tin phim và danh sách tập (`isLock`) nhưng không có link video (link chỉ có qua API mã hóa, **không giải mã**). **Trình duyệt chạy ngầm** (Playwright, 3 tab, cách nhau ≥1,5 giây) mở trang như người xem, đọc link MP4 mà trình phát đang dùng, bấm "Later" để đi qua các tập miễn phí. Link có hạn khoảng 8 ngày. Gặp trang thử thách chống bot thì dừng. Chưa nhận link dạng `full-episodes/…`. |
| FlickReels | Trang `/movie/` có danh sách tập (`is_lock`); link `.m3u8` nằm trong JSON-LD của trang từng tập, **hết hạn sau vài phút** nên được lấy lại ngay trước khi tải. |
| GoodShort | `__INITIAL_STATE__` có `m3u8Path` của mọi tập miễn phí (`price = 0`). |
| Dailymotion | Như YouTube (`yt-dlp`). |
| ShortTV | Video **bị mã hóa riêng** nên **không tải file**. Trình duyệt mở trang từng tập, để trình phát tự hiển thị, rồi **tua tới từng mốc 3 giây và chụp khung** đang hiển thị (khoảng 10 giây cho một tập 3 phút). **Không có âm thanh**: lời thoại chỉ đến từ phụ đề in trên hình. Thể loại lấy `displayName` (tiếng Anh). |
| My Drama (`my-drama.com/<ngôn ngữ>/video/<id>`) | Cùng hệ với My Muse. Trang chỉ có JSON-LD của tập 1; danh sách tập (`isFree`, link `.m3u8`, phụ đề `.vtt`) lấy từ dữ liệu Next.js của chính trang (`?from=cover`). Dùng phụ đề có sẵn, không cần Whisper. |
| Pocket FM (`pocketfm.com/<vùng>/show/…`) | Một số show có bản **video** (`story_type = video`). Tập miễn phí: `coins_required = 0`. Không tải file: chụp khung từ trình phát như ShortTV (video không dùng DRM qua EME nên chụp được). Không có âm thanh. Show chỉ có audio thì không soi được. |
| DramaDunyam | ❌ Cloudflare chặn **mọi** truy cập tự động (`403`, thử thách). Không vượt qua, cần người xem tay. |
| JoyReels (`joyreels.com/play/<slug>-<id>-ep-N`) | `__NUXT_DATA__` có thông tin phim + danh sách tập (`price = 0` → miễn phí). Link `.m3u8` có `auth_key` chỉ xuất hiện khi trình phát chạy → ngay trước khi tải, trình duyệt ngầm mở trang tập và đọc `<video>.currentSrc` (giống NetShort). Video không mã hóa, có âm thanh. |
| DramaWave (`m.mydramawave.com/share/episode/<id>`) | ⚠️ Không có trình phát web. API chia sẻ công khai (`series_info`) chỉ trả các tập phát được trên link chia sẻ (thường **chỉ tập 1**); các tập sau phải dùng app → chỉ soi được những tập đó. |
| Link chết / private / phim bị gỡ | Báo lỗi `DeadLinkError`. Khi đẩy lên production **tính là `risk`** (quy tắc của đội). |
| File `meta.json` | Tự khai báo danh sách tập, dùng để thử hoặc khi resolver hỏng. |

`--free N` (hoặc cột `free` trong CSV) chỉ để **giới hạn thêm** số tập. Mặc định lấy hết số tập miễn phí của nền tảng.

**Cột F** = `[Chủ đề / Thể loại]: <tags>` + `[Nội dung chính]: <tóm tắt>`.

### B2. Chuẩn bị từng tập (chạy trên máy)

Thứ tự xử lý mỗi tập:
1. **Tải video** bằng ffmpeg. Chỉ sao chép luồng, không mã hóa lại.
2. **Cắt khung hình:** cứ 3 giây lấy 1 khung, rộng 360px.
3. **Tách âm thanh** ra file wav 16kHz để Whisper nghe.
4. **Lọc trùng bằng pHash:** khung giống khung trước (khoảng cách ≤ 12) thì bỏ. Đo trên phim thật, ≤ 12 là cùng cảnh, chỉ khác phụ đề. Phim ngắn đổi cảnh liên tục nên bước này chỉ bỏ được khoảng 5% số khung.
5. **Lời thoại:** dùng **phụ đề có sẵn** của nền tảng nếu có; không có thì mới chạy Whisper.

   | Nền tảng | Nguồn lời thoại | Đo được |
   |---|---|---|
   | My Muse | File `.vtt` của từng tập (cùng ngôn ngữ với tiếng phim, không có thì lấy tiếng Anh) | Nhanh hơn ~30%; lời thoại đầy đủ hơn (55 dòng so với 21 dòng của Whisper) |
   | YouTube | Phụ đề YouTube, ưu tiên phụ đề gốc rồi đến phụ đề tự động; tải **một lần cho cả video** (~4 giây) | Cả phim nhanh hơn **62%** (32,6 giây còn 12,4 giây cho 7 phần) |
   | ReelShort, DramaBox | Phụ đề in thẳng vào hình, không có file rời → **Whisper** | Không đổi |

   Tải phụ đề lỗi thì tự chuyển sang Whisper. Whisper chỉ được nạp khi có tập cần dùng, nên lô toàn My Muse/YouTube không mất ~35 giây nạp model. `payload.json` có trường `transcript_source` (`subs` hoặc `whisper`) để biết lời thoại lấy từ đâu.
6. **NudeNet, CLIP và từ khóa** gắn cờ khung.
7. **Chia khung thành hai nhóm:** khung bị gắn cờ cộng 1 khung trước và 1 khung sau → lưới 4×4. Các khung còn lại → lưới 6×6.
8. **Lưu kết quả:** ghi `work/r<row>/ep<NNN>/payload.json` cùng các ảnh lưới, rồi xóa video và khung gốc.

Tập nào đã có `payload.json` thì lần chạy sau dùng lại, không tải lại.

### B3. Gemini soi (`llm.py`, `pipeline.screen`)

**Mặc định: Batch API + dừng khi đã chắc chắn là `risk` (có cảnh Sexual).**

| Chế độ | Cách bật | Cách chạy |
|---|---|---|
| **Batch + dừng sớm** (mặc định) | không cần cờ | Chạy **theo đợt, kiểu dây chuyền theo từng phim** (`STREAM=1`): mỗi phim tự chuẩn bị đợt của mình (5 tập, `WAVE_SIZE`) rồi gửi **batch riêng** cho model soi nhanh; phim này chờ batch thì máy vẫn chuẩn bị phim khác (không phải đợi cả lô). Luồng **tải** (`IO_WORKERS`, chờ mạng) tách khỏi luồng **xử lý** (`--workers`, nặng CPU) nên tập sau được tải trong lúc tập trước đang xử lý. Trong lúc chờ batch, đợt sau được **chuẩn bị trước với ưu tiên thấp** (chỉ dùng phần máy rảnh; phim dừng thì phần chưa chạy bị hủy) — không tốn thêm token, vẫn giảm 50% của batch. (`STREAM=0` = cách cũ: mọi phim chung một đợt.) Số ít tập (~3%) cần model mạnh soi lại thì được **gọi trực tiếp** (4 lượt song song), không phải chờ thêm một lượt batch. Phim có phát hiện **Sexual** mức `clear` thì dừng; các phim còn lại (kể cả phim mới có bạo lực) sang đợt sau. Mỗi phim xong trong **tối đa 3 đợt** (`MAX_WAVES`): phim ≤15 tập đi 5 tập/đợt, phim dài hơn thì mỗi đợt nhiều tập hơn (48 tập → 16 tập/đợt). |
| Batch, soi đủ | `--no-stop-on-first` | Chuẩn bị hết các tập rồi gửi một batch. |
| Gọi thường + dừng sớm | `--no-batch` | Từng tập một: chuẩn bị, soi, có cảnh Sexual thì dừng. Có kết quả ngay. |
| Gọi thường, soi đủ | `--no-batch --no-stop-on-first` | Chuẩn bị và soi từng phim, có kết quả ngay. |

- **Batch:** giá rẻ hơn khoảng 50% nhưng phải chờ Google xử lý, thường vài phút mỗi batch.
  - **Tắt máy giữa chừng:** lần chạy sau sẽ **tự lấy kết quả batch còn dở** trước khi gửi gì mới, nên không bị trả tiền 2 lần. Cũng có thể chạy `collect` để lấy riêng.
- **Lưu kết quả:** kết quả từng tập được lưu vào bảng `rc_episode` ngay khi có. Tập đã có kết quả cuối thì lần sau bỏ qua.

#### Dừng sớm: chỉ dừng khi đã chắc chắn là `risk`
- **Vì sao chỉ dừng ở Sexual:** `risk` là mức cao nhất, đã thấy Sexual thì soi thêm cũng không đổi kết luận. Còn phim mới có bạo lực (`medium`) có thể có cảnh Sexual ở tập sau, tức là `risk`, nên phải soi tiếp. Trước khi sửa, có 2 phim bị dừng sớm vì bạo lực và ra `medium`, trong khi soi đủ thì thấy cảnh Sexual (201691, 201916).
- **Độ tin cậy của kết quả:**
  - `risk`: chắc chắn.
  - `medium` và `safe`: phim đã được soi **hết** các tập miễn phí.
- **Lợi:** phim `risk` tiết kiệm phần lớn thời gian và tiền.
- **Thiệt:** phim `risk` bị dừng thì cột H chỉ ghi các tập đã soi. Cảnh bạo lực ở các tập sau có thể không được ghi, nhưng không đổi kết luận `risk`. Cột H có thêm dòng `[Dừng rà soát sau tập N do đã xác định nội dung Sexual (risk); K tập miễn phí còn lại chưa được rà soát]`.
- **Batch dừng theo đợt, không theo từng tập:** cả 5 tập trong một đợt được soi cùng lúc. Vì vậy phim có cảnh Sexual ở tập 1 vẫn được soi tập 2–5.
- **Tập chỉ bị ghi "cần người xem lại":** không tính là vi phạm, vẫn soi tiếp.
- **Muốn soi đủ sau này:** chạy lại cùng dòng với `--no-stop-on-first`. Các tập đã soi được dùng lại.

### B4. Tổng hợp (`pipeline.aggregate`)

**Cột G:**

| Điều kiện | Giá trị |
|---|---|
| Có cả phát hiện sexual và violent | `Sexual; dangerous violent, offensive` |
| Chỉ có sexual | `Sexual` |
| Chỉ có violent | `dangerous violent, offensive` |
| Không có phát hiện nhưng còn tập chưa kết luận | `NEED_REVIEW` |
| Sạch | `NO_SIGNAL` |

**Cột H:**
- **Có phát hiện:** mỗi phát hiện một dòng `[Tập N, mm:ss–mm:ss: mô tả]`.
- **Sạch:** `[Tập mở 1–N: Đã rà soát toàn diện… không phát hiện yếu tố vi phạm…]`.
- **Còn tập chưa chắc:** thêm dòng `[Tập N: cần người xem lại – lý do]`.

---

## 4. Đầu vào và đầu ra

**Input:** `movies.csv`
```csv
row,url,free
11,https://www.reelshort.com/es/episodes/episode-1-...,
12,https://www.dramabox.com/es/video/...,5
13,samples/meta_m3.json,3
```

**Output:** `movies_results.csv`. File ghi UTF-8 có BOM nên Excel mở đúng tiếng Việt.

| Cột | Ý nghĩa |
|---|---|
| `general` / `checking` / `review` | = cột F / G / H trên Sheet |
| `n_eps` | Số tập đã soi |
| `tokens_in` / `tokens_out` | Token thực tế đã dùng |
| `status` | `done` / `NEED_REVIEW` / `error: …` |

**Lưu trữ:** file SQLite `trangtinh2_pipeline.db`, gồm các bảng:
- `rc_episode`: kết quả từng tập.
- `rc_movie`: kết quả tổng hợp từng phim.
- `rc_error`: phim bị lỗi.
- `rc_batch`: các batch đang chờ.

---

## 5. Lệnh thường dùng

```bash
# chạy thật (cần GEMINI_API_KEY trong .env) – mặc định: Batch + dừng khi gặp Sexual (risk)
PATH="$PWD/.venv/ffbin:$PATH" .venv/bin/python -m rulecheck run --input movies.csv --workers 5 --no-sync

# soi đủ mọi tập (G/H đầy đủ nhất)
... -m rulecheck run --input movies.csv --workers 5 --no-stop-on-first --no-sync

# cần kết quả ngay, không chờ batch
... -m rulecheck run --input movies.csv --workers 5 --no-batch --no-sync

... -m rulecheck collect            # lấy riêng kết quả batch còn dở

# xuất lại toàn bộ kết quả trong DB
... -m rulecheck export -o results.csv

# chạy thử KHÔNG tốn tiền (Gemini giả lập)
... samples/run_mock.py run --input samples/real.csv --free 3 --no-sync
```

---

## 6. Chi phí và thời gian (ước tính từ 6 phim thử)

| Hạng mục | Con số |
|---|---|
| Token đầu vào mỗi tập | ~4.300 (ảnh ~3.100 + prompt ~700 + lời thoại ~300) |
| Tiền API mỗi phim (~10 tập) | chưa đo lại với Gemini (số cũ với Claude: ~0,02 USD; Batch ~0,01 USD) |
| Thời gian chuẩn bị trên máy | ~11 giây mỗi tập (~2 phút mỗi phim) khi chạy 1 luồng |
| Số phim trong 5 tiếng | ~150 phim (1 luồng), ~250 phim (`--workers 5`); giới hạn là tốc độ máy, không phải tiền |

**Chạy song song `--workers N`:** N phim được xử lý cùng lúc, mỗi phim một luồng. Các model chỉ nạp một lần rồi dùng chung, và lõi CPU được chia đều giữa các luồng. Đo trên 6 phim × 3 tập (Gemini giả lập):

| Số luồng | Thời gian | Nhanh hơn |
|---|---|---|
| 1 | 206 giây | – |
| 3 | 133 giây | 1,5 lần |
| 5 | 121 giây | 1,7 lần |

Không nhanh gấp N lần vì Whisper và CLIP vốn đã dùng nhiều lõi CPU. Phần lợi chủ yếu đến từ việc tải video và chờ Gemini trả lời chồng lên nhau. Với Gemini thật, mỗi lần gọi phải chờ vài giây, nên mức lợi có thể cao hơn. `--workers` dùng được cùng `--stop-on-first` và `--batch`.

Tiền API tính riêng ở Google AI Studio, **không dùng quota của gói Gemini của công ty**.

---

## 7. Các ngưỡng có thể chỉnh (`.env`)

| Biến | Mặc định | Tác dụng |
|---|---|---|
| `CLIP_THRESHOLD` | 0.55 | Giảm thì gắn cờ nhiều hơn: an toàn hơn nhưng tốn hơn |
| `PHASH_THRESHOLD` | 12 | Tăng thì bỏ nhiều khung trùng hơn, nhưng có thể mất cảnh thật |
| `NEIGHBORS` | 1 | Số khung trước và sau khung bị gắn cờ được gửi kèm ảnh to |
| `USE_PLATFORM_SUBS` | 1 | Dùng phụ đề có sẵn của nền tảng thay Whisper (0 = luôn dùng Whisper) |
| `YT_SUB_LANGS` | `en-orig,en,.*-orig` | Thứ tự ưu tiên ngôn ngữ phụ đề YouTube |
| `WHISPER_BEAM` | 1 | Giải mã nhanh: nhanh hơn ~40% so với 5, lời thoại giống ~99% (đo trên ReelShort/DramaBox) |
| `WHISPER_DEVICE` | cpu | `mps` = GPU Mac (thử nghiệm), chỉ nhanh thêm ~4% khi chạy 5 luồng |
| `HAIKU_ONLY` | 1 | Chỉ dùng model soi nhanh, không soi lại; tập chưa chắc chọn mức nhẹ hơn (0 = bật vòng 2 bằng model mạnh) |
| `ESCALATE_SYNC` | 0 | Chế độ batch: model mạnh gọi trực tiếp thay vì chờ thêm một lượt batch (mất giảm giá 50% cho vài % số tập) |
| `WHISPER_MODEL` | tiny | Nhanh hơn `base` ~1,8 lần (đo trên tập thật); tiếng Anh nghe gần như base, chỉ sai vài tên riêng/từ hiếm. `base`/`small` chính xác hơn nhưng chậm hơn |
| `ESCALATE_EFFORT` | low | Mức suy nghĩ của model mạnh |
| `DEFAULT_BATCH` | 1 | Mặc định dùng Batch API (`--no-batch` để tắt cho một lần chạy) |
| `DEFAULT_STOP_ON_FIRST` | 1 | Mặc định dừng khi gặp Sexual mức clear (`--no-stop-on-first` để soi đủ) |
| `WAVE_SIZE` | 5 | Batch + dừng sớm: số tập **tối thiểu** mỗi phim trong một đợt. Nhỏ hơn thì tiết kiệm hơn nhưng nhiều đợt hơn, chờ lâu hơn |
| `MAX_WAVES` | 3 | Số đợt tối đa mỗi phim; cỡ đợt = max(`WAVE_SIZE`, ⌈số tập / `MAX_WAVES`⌉) |
| `MAX_TOKENS` | 4000 | Giới hạn đầu ra của model soi nhanh |
| `ESCALATE_ON_FINDINGS` | 0 | Bật = cho model mạnh xác nhận lại mọi phát hiện của model soi nhanh |
| `WORKERS` | 5 | Số luồng xử lý nặng CPU: trích khung, Whisper, NudeNet/CLIP, ghép lưới (giống `--workers`). 5 nhanh hơn 1 khoảng 1,75 lần |
| `STREAM` | 1 | Batch + dừng sớm chạy dây chuyền theo từng phim (0 = đợt chung kiểu cũ) |
| `IO_WORKERS` | 8 | Số luồng tải video/phụ đề cùng lúc (chờ mạng, gần như không tốn CPU) |
| `MOVIES_IN_FLIGHT` | 150 | Số phim đang chạy dở cùng lúc (mỗi phim có batch riêng). Đặt cao để khi batch chậm máy vẫn có phim khác để xử lý, không đứng chờ. Máy đầy tải xử lý ~30 tập/phút ≈ 350 phim/giờ (lô NetShort/ReelShort ~5 tập/phim nhờ dừng sớm) |
| `BATCH_POLL_SEC` | 20 | Bao lâu hỏi trạng thái batch một lần. Một luồng chung hỏi mọi batch đang chờ bằng `batches.list` (1 request thấy tới 100 batch), nên chờ nhiều batch cùng lúc vẫn ít request |
| `API_POLL_RPM` | 30 | Trần số request hỏi trạng thái / tải kết quả batch mỗi phút; bị 429 thì luồng hỏi tự chờ rồi thử lại |
| `YT_RES` | 360 | YouTube/Dailymotion: tải bản ~360p |
| `CLIP_DEVICE` | auto | CLIP chạy GPU Mac (`mps`) nếu có |
| `NUDE_COREML` | 1 | NudeNet chạy qua Core ML |
| `WHISPER_BACKEND` | faster | `faster` = faster-whisper CPU; `mlx` = GPU Apple (mlx-whisper, model `MLX_WHISPER_MODEL`, mặc định small: chính xác hơn base, cùng tốc độ khi chạy 1 luồng nhưng các luồng phải xếp hàng GPU → chậm hơn khi chạy nhiều luồng); `hybrid` = GPU rảnh thì GPU, không thì CPU |
| `FFMPEG_HWACCEL` | (tắt) | `videotoolbox` = giải mã video bằng phần cứng: CPU ~¼ nhưng chậm hơn, đo thực tế không nhanh hơn |
| `KEEP_RAW` | 0 | Bật = giữ lại video và khung gốc để kiểm tra |

---

## 8. Hạn chế hiện tại
- **Chưa chạy với Gemini thật:** các lần thử đều dùng Gemini giả lập, nên chất lượng phát hiện và số token thực tế **chưa được kiểm chứng**.
- **NetShort chưa có resolver.**
- **YouTube cần `yt-dlp` mới:** YouTube hay đổi cơ chế chặn. Khi tải video bị lỗi 403, chạy `brew upgrade yt-dlp`. Video khung ngang tốn nhiều token hơn phim dọc: video 20 phút khoảng 31.000 token ảnh, tương đương khoảng 10 tập ReelShort.
- **Bản chuẩn bị lưu theo `row`:** nếu đổi link của một dòng đã chạy, cần xóa `work/r<row>/` trước khi chạy lại.
- **CLIP dễ gắn cờ cảnh tối:** phim kiểu người sói hoặc nhiều cảnh tối bị gắn cờ khoảng 70% khung, nên tốn hơn phim thường.
- **Gemini có thể từ chối:** những tập này được ghi `NEED_REVIEW` để người xem lại.
