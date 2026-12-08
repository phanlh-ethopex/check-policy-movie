"""Trình duyệt chạy ngầm (Playwright/Chromium) cho nền tảng không để link video trong HTML (NetShort).

Mở trang như người xem bình thường, để trình phát của trang tự lấy video, rồi đọc link
<video>.currentSrc. KHÔNG giải mã / không gọi API riêng của nền tảng.

An toàn:
- Tối đa BROWSER_TABS tab cùng lúc, và mỗi lần mở trang cách nhau >= BROWSER_GAP giây (mọi tab).
- Gặp trang thử thách chống bot (Cloudflare "Just a moment" / challenge) -> đánh dấu bị chặn,
  mọi yêu cầu sau báo lỗi ngay; KHÔNG tìm cách vượt qua. Chạy lại sau.
- Chỉ đọc link video và bấm "tập sau"; không đăng nhập, không bấm thanh toán.

Playwright không an toàn khi gọi từ nhiều luồng -> chạy 1 vòng asyncio riêng trong 1 luồng nền,
các luồng worker gửi việc vào qua run_coroutine_threadsafe.
"""
import asyncio
import logging
import threading
import time

from . import config as C

log = logging.getLogger("browser")

_JS_SRC = """() => [...document.querySelectorAll('video')]
  .map(v => v.currentSrc || v.src).find(s => s && s.startsWith('http')) || null"""
_JS_READY = """() => { const v = document.querySelector('video');
  return v ? [v.readyState, v.duration, v.videoWidth] : null }"""
_JS_GRAB = """async ([t, w]) => { const v = document.querySelector('video');
  if (Math.abs(v.currentTime - t) > 0.01) {
    await new Promise(r => { v.addEventListener('seeked', () => r(), {once: true}); v.currentTime = t; }); }
  await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));
  const h = Math.round(v.videoHeight * w / v.videoWidth), c = document.createElement('canvas');
  c.width = w; c.height = h; c.getContext('2d').drawImage(v, 0, 0, w, h);
  return c.toDataURL('image/jpeg', 0.85).split(',')[1]; }"""
_CHALLENGE = ("just a moment", "attention required", "verify you are human", "checking your browser")


class BrowserBlocked(RuntimeError):
    pass


class _Service:
    def __init__(self):
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self.loop.run_forever, name="browser", daemon=True)
        self.thread.start()
        self.browser = None
        self.blocked = None
        self.sem = None
        self.last = 0.0
        self.gap_lock = None
        self._ready = asyncio.run_coroutine_threadsafe(self._start(), self.loop)
        self._ready.result(timeout=120)

    async def _start(self):
        from playwright.async_api import async_playwright
        self.pw = await async_playwright().start()
        self.browser = await self.pw.chromium.launch(headless=True)
        self.sem = asyncio.Semaphore(C.BROWSER_TABS)
        self.gap_lock = asyncio.Lock()

    async def _pace(self):
        async with self.gap_lock:
            wait = self.last + C.BROWSER_GAP - time.time()
            if wait > 0:
                await asyncio.sleep(wait)
            self.last = time.time()

    async def _capture(self, url, n_eps, next_selector, timeout):
        if self.blocked:
            raise BrowserBlocked(self.blocked)
        async with self.sem:
            await self._pace()
            ctx = await self.browser.new_context(viewport={"width": 1280, "height": 900})
            try:
                page = await ctx.new_page()
                await page.goto(url, wait_until="domcontentloaded", timeout=timeout * 1000)
                # Chú ý: Cloudflare chèn script "challenge-platform" vào MỌI trang -> không dùng để nhận diện.
                # Chỉ coi là bị chặn khi có trang thử thách thật (tiêu đề / form / Turnstile).
                title = (await page.title()).lower()
                widget = await page.locator(
                    "#challenge-form, #cf-chl-widget, .cf-turnstile, iframe[src*='challenges.cloudflare.com']").count()
                if any(t in title for t in _CHALLENGE) or widget:
                    self.blocked = f"{url.split('/')[2]} hiện trang thử thách chống bot -> dừng, chạy lại sau"
                    raise BrowserBlocked(self.blocked)
                try:  # banner cookie: chọn từ chối cookie không cần thiết
                    await page.get_by_role("button", name="Reject All").click(timeout=2500)
                except Exception:
                    pass
                async def wait_new(prev, secs):
                    for _ in range(int(secs / 0.5)):
                        src = await page.evaluate(_JS_SRC)
                        if src and src != prev:
                            return src
                        await asyncio.sleep(0.5)
                    return None

                srcs = []
                src = await wait_new(None, timeout)
                if not src:  # không có video: xem trang có báo phim đã bị gỡ không (chữ hiển thị thật)
                    text = (await page.evaluate("() => document.body.innerText")).lower()
                    if "short drama removed" in text or "has been removed" in text:
                        raise RuntimeError("REMOVED")
                if src:
                    srcs.append(src)
                    # link tập 1 có trước khi trình phát khởi tạo xong; bấm sớm sẽ không có tác dụng
                    await asyncio.sleep(2)
                for _ in range(1, n_eps if src else 0):
                    new = None
                    for attempt in range(3):  # bấm lại nếu trình phát chưa chuyển tập
                        try:
                            await page.locator(next_selector).first.click(timeout=8000)
                        except Exception:
                            await asyncio.sleep(1)
                            continue
                        new = await wait_new(srcs[-1], 8)
                        if new:
                            break
                    if not new:
                        break  # không sang được tập sau -> dừng ở đây (resolver ghi cảnh báo)
                    srcs.append(new)
                    await asyncio.sleep(0.5)
                return srcs
            finally:
                await ctx.close()

    async def _open(self, ctx, url, timeout):
        page = await ctx.new_page()
        await page.goto(url, wait_until="domcontentloaded", timeout=timeout * 1000)
        title = (await page.title()).lower()
        widget = await page.locator(
            "#challenge-form, #cf-chl-widget, .cf-turnstile, iframe[src*='challenges.cloudflare.com']").count()
        if any(t in title for t in _CHALLENGE) or widget:
            self.blocked = f"{url.split('/')[2]} hiện trang thử thách chống bot -> dừng, chạy lại sau"
            raise BrowserBlocked(self.blocked)
        return page

    async def _frames(self, url, out_dir, interval, width, timeout):
        """Trình phát của trang tự giải mã và hiển thị video; ta tua tới từng mốc và vẽ khung đang
        hiển thị lên canvas (giống chụp màn hình). Không đụng tới file video / lớp mã hóa."""
        import base64
        from pathlib import Path
        if self.blocked:
            raise BrowserBlocked(self.blocked)
        async with self.sem:
            await self._pace()
            ctx = await self.browser.new_context(viewport={"width": 1280, "height": 900})
            try:
                page = await self._open(ctx, url, timeout)
                st = None
                for _ in range(int(timeout / 0.5)):
                    st = await page.evaluate(_JS_READY)
                    if st and st[0] >= 2 and st[1] and st[1] == st[1] and st[2]:
                        break
                    await asyncio.sleep(0.5)
                else:
                    raise RuntimeError(f"Trình phát không sẵn sàng: {url}")
                await page.evaluate("() => { const v = document.querySelector('video'); v.muted = true; v.pause(); }")
                out = Path(out_dir)
                out.mkdir(parents=True, exist_ok=True)
                frames = []
                for i, t in enumerate(range(0, int(st[1]), interval)):
                    b64 = await page.evaluate(_JS_GRAB, [t, width])
                    p = out / f"f_{i + 1:04d}.jpg"
                    p.write_bytes(base64.b64decode(b64))
                    frames.append((str(p), t))
                return frames
            finally:
                await ctx.close()

    def frames(self, url, out_dir, interval, width, timeout=40):
        fut = asyncio.run_coroutine_threadsafe(
            self._frames(url, out_dir, interval, width, timeout), self.loop)
        return fut.result(timeout=timeout + 600)

    def capture(self, url, n_eps, next_selector, timeout=25):
        fut = asyncio.run_coroutine_threadsafe(
            self._capture(url, n_eps, next_selector, timeout), self.loop)
        return fut.result(timeout=timeout + 30 * n_eps + 120)


_svc, _svc_lock = None, threading.Lock()


def service():
    global _svc
    with _svc_lock:
        if _svc is None:
            _svc = _Service()
    return _svc


def video_frames(url, out_dir, interval, width):
    """Mở trang tập, tua tới từng mốc interval giây, lưu khung đang hiển thị. -> [(path, t)]"""
    return service().frames(url, out_dir, interval, width)


_page_sem, _page_sem_lock = {}, threading.Lock()
PAGES_PER_HOST = 3  # tối đa số trang mở cùng lúc tới 1 site (gọi dồn -> Page.goto timeout)


def episode_sources(url, n_eps, next_selector):
    """Mở trang, đọc link video của n_eps tập liên tiếp (bấm nút 'tập sau'). -> [src,...]
    Tối đa PAGES_PER_HOST trang/site cùng lúc; trang không tải kịp thì chờ 15s thử lại 1 lần."""
    import time
    from urllib.parse import urlparse
    host = urlparse(url).netloc
    with _page_sem_lock:
        sem = _page_sem.setdefault(host, threading.Semaphore(PAGES_PER_HOST))
    for i in range(2):
        with sem:
            try:
                return service().capture(url, n_eps, next_selector)
            except Exception as e:
                if i or "Timeout" not in f"{type(e).__name__} {e}":
                    raise
                log.warning("%s mở trang quá lâu, thử lại sau 15s", host)
        time.sleep(15)
