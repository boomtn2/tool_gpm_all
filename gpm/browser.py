"""Kiểm tra CDP và kết nối với profile Chromium."""

import json
import sys
from urllib.error import URLError
from urllib.request import ProxyHandler, build_opener

from . import config
from .client import GPMError
from .setting import DEFAULT_CDP_PORT as PROFILE_CDP_PORT, GPM_BASE_URL

from pathlib import Path
import random
import threading
import time

CDP_CONNECT_TIMEOUT_MS = 15_000


def _ui_timeout(seconds=None):
    """Thời gian đợi phần tử (giây): mặc định lấy config.UI_READY_TIMEOUT_SECONDS lúc gọi."""
    return config.UI_READY_TIMEOUT_SECONDS if seconds is None else seconds


def step_pause(reason=None):
    """Nghỉ ngẫu nhiên STEP_DELAY_MIN..MAX giây giữa các bước thao tác."""
    seconds = random.uniform(config.STEP_DELAY_MIN_SECONDS, config.STEP_DELAY_MAX_SECONDS)
    if reason:
        print(f"Nghỉ {seconds:.1f}s {reason}...", flush=True)
    time.sleep(seconds)


def _cdp_url(port):
    return f"{GPM_BASE_URL}:{port}"


def _browser_tabs(browser):
    return [page for context in browser.contexts for page in context.pages]


def _get_tab(playwright, port, tab_index):
    browser = playwright.chromium.connect_over_cdp(
        _cdp_url(port), timeout=CDP_CONNECT_TIMEOUT_MS
    )
    tabs = _browser_tabs(browser)
    if not 0 <= tab_index < len(tabs):
        raise GPMError(f"Tab {tab_index} không tồn tại. Số tab đang mở: {len(tabs)}.")
    return tabs[tab_index]


def _playwright_api():
    try:
        from playwright import sync_api
    except ImportError as error:
        raise GPMError("Cài Playwright bằng lệnh: python -m pip install playwright") from error
    return sync_api


def test_cdp(port):
    opener = build_opener(ProxyHandler({}))
    try:
        with opener.open(f"{_cdp_url(port)}/json/version", timeout=5) as response:
            info = json.load(response)
    except (URLError, TimeoutError, ValueError) as error:
        raise GPMError(f"Không đọc được thông tin CDP ở cổng {port}: {error}") from error
    if not info.get("webSocketDebuggerUrl"):
        raise GPMError(f"Cổng {port} không trả về địa chỉ WebSocket CDP.")
    print(f"CDP {port}: {info.get('Browser', 'Chromium')} · giao thức {info.get('Protocol-Version')}")


class ViewportKeeper:
    """Giữ khung nhìn cỡ desktop cho một tab khi cửa sổ bị thu nhỏ để xếp nhiều profile.

    Trang luôn thấy bề rộng `width` px (bố cục desktop không đổi), hình hiển thị được thu nhỏ
    cho vừa cửa sổ. Chrome chỉ giữ giả lập khi phiên CDP còn mở, nên lớp này giữ một kết nối
    riêng trong luồng nền; gọi stop() (hoặc đóng trình duyệt) là trang trở lại kích thước thật.
    """

    def __init__(self, port, tab_index=0, width=None):
        self.port, self.tab_index = port, tab_index
        self.width = config.VIEWPORT_WIDTH if width is None else width
        self._stop = threading.Event()
        self._ready = threading.Event()
        self._thread = None
        self.error = None
        self.applied = None  # (bề rộng, cao giả lập, tỉ lệ) sau khi áp dụng

    def start(self, timeout=30):
        """Áp dụng giả lập, trả về self.applied (None nếu tắt hoặc cửa sổ đủ rộng). Lỗi thì ném GPMError."""
        if not self.width:
            return None
        self._thread = threading.Thread(target=self._run, daemon=True, name=f"viewport:{self.port}")
        self._thread.start()
        if not self._ready.wait(timeout):
            self._stop.set()
            raise GPMError(f"Hết {timeout}s chờ áp dụng khung nhìn ở cổng {self.port}.")
        if self.error:
            raise GPMError(f"Không áp dụng được khung nhìn ở cổng {self.port}: {self.error}")
        return self.applied

    def _run(self):
        api = _playwright_api()
        try:
            with api.sync_playwright() as playwright:
                page = _get_tab(playwright, self.port, self.tab_index)
                real_w, real_h = page.evaluate("[window.innerWidth, window.innerHeight]")
                if real_w >= self.width:
                    self._ready.set()  # cửa sổ đã đủ rộng, không cần thu nhỏ
                    return
                scale = real_w / self.width
                height = int(real_h / scale)
                session = page.context.new_cdp_session(page)
                session.send("Emulation.setDeviceMetricsOverride", {
                    "width": self.width, "height": height, "deviceScaleFactor": 0,
                    "mobile": False, "scale": scale,
                })
                self.applied = (self.width, height, scale)
                self._ready.set()
                while not self._stop.wait(0.5):
                    pass
                try:  # trả trang về kích thước thật của cửa sổ
                    session.send("Emulation.clearDeviceMetricsOverride")
                except api.Error:
                    pass
        except Exception as error:  # trình duyệt bị đóng giữa chừng cũng rơi vào đây
            self.error = error
            self._ready.set()

    def stop(self):
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=10)


def evaluate_js(code, *, port=PROFILE_CDP_PORT, tab_index=0, argument=None):
    """Chạy một biểu thức hoặc hàm JavaScript trong tab và trả về kết quả."""
    api = _playwright_api()
    try:
        with api.sync_playwright() as playwright:
            return _get_tab(playwright, port, tab_index).evaluate(code, argument)
    except api.Error as error:
        raise GPMError(f"Không chạy được JavaScript trên cổng CDP {port}: {error}") from error


def get_active_tab_index(*, port=PROFILE_CDP_PORT):
    """Trả về chỉ số tab đang được chọn trong profile."""
    api = _playwright_api()
    visible_tabs = []
    try:
        with api.sync_playwright() as playwright:
            browser = playwright.chromium.connect_over_cdp(
                _cdp_url(port), timeout=CDP_CONNECT_TIMEOUT_MS
            )
            for index, page in enumerate(_browser_tabs(browser)):
                if page.url.startswith("devtools:"):
                    continue
                visible, focused = page.evaluate(
                    "() => [document.visibilityState === 'visible', document.hasFocus()]"
                )
                if visible and focused:
                    return index
                if visible:
                    visible_tabs.append(index)
    except api.Error as error:
        raise GPMError(f"Không xác định được tab đang mở trên cổng CDP {port}: {error}") from error

    if len(visible_tabs) == 1:
        return visible_tabs[0]
    raise GPMError("Không xác định được tab đang chọn. Hãy đưa tab GPM cần dùng ra trước hoặc truyền --tab.")


def open_url(url, *, port=PROFILE_CDP_PORT, tab_index=0, timeout_ms=None, ready_selector=None,
             wait_until="domcontentloaded"):
    """Mở URL, đợi HTML tải xong (domcontentloaded) và đợi phần tử hiển thị nếu được yêu cầu.

    Facebook tải thêm tài nguyên liên tục nên sự kiện "load" có thể rất chậm hoặc không tới;
    các bước sau tự đợi phần tử giao diện cần dùng (wait_for_any / ready_selector).
    """
    if timeout_ms is None:
        timeout_ms = _ui_timeout() * 1000
    if timeout_ms <= 0:
        raise GPMError("timeout_ms phải lớn hơn 0.")

    api = _playwright_api()
    try:
        with api.sync_playwright() as playwright:
            page = _get_tab(playwright, port, tab_index)
            response = page.goto(url, wait_until=wait_until, timeout=timeout_ms)
            if response is not None and response.status >= 400:
                raise GPMError(f"URL tải xong nhưng trả HTTP {response.status}: {page.url}")
            if ready_selector is not None:
                page.locator(ready_selector).first.wait_for(state="visible", timeout=timeout_ms)
            url_loaded = page.url
    except api.TimeoutError as error:
        raise GPMError(f"Hết thời gian chờ tải trang hoặc hiển thị phần tử: {url}") from error
    except api.Error as error:
        raise GPMError(f"Không mở được URL trong tab {tab_index}: {error}") from error
    step_pause("sau khi tải trang")
    return url_loaded


def connect_profiles(client, profile_ids):
    api = _playwright_api()
    failed = False
    with api.sync_playwright() as playwright:
        for profile_id in dict.fromkeys(profile_ids):
            try:
                info = client.start_profile(profile_id)
                endpoint = info.get("websocket_debugging_url")
                port = info.get("remote_debugging_port")
                if not endpoint and port:
                    endpoint = _cdp_url(port)
                if not endpoint:
                    raise GPMError("GPMLogin không trả về địa chỉ CDP.")

                browser = playwright.chromium.connect_over_cdp(
                    endpoint, timeout=CDP_CONNECT_TIMEOUT_MS
                )
                print(f"{profile_id}: Đã kết nối, {len(_browser_tabs(browser))} tab đang mở.")
            except (GPMError, api.Error) as error:
                print(f"{profile_id}: {error}", file=sys.stderr)
                failed = True
    return int(failed)



#comment 
LEXICAL_XPATH = '//div[@role="textbox" and @contenteditable="true" and @data-lexical-editor="true"]'

def insert_lexical_text(text, *, xpath=LEXICAL_XPATH, port=PROFILE_CDP_PORT, tab_index=0):
    """Chèn chữ vào cuối ô Lexical (tìm theo xpath) đang hiển thị."""
    js = """({xpath, text}) => {
        const matches = document.evaluate(
            xpath, document, null, XPathResult.ORDERED_NODE_SNAPSHOT_TYPE, null
        );
        const editors = Array.from(
            {length: matches.snapshotLength}, (_, i) => matches.snapshotItem(i)
        ).filter(el => el.getClientRects().length && el.checkVisibility());
        if (editors.length !== 1) {
            throw new Error('Cần đúng một ô Lexical đang hiển thị, tìm thấy ' + editors.length);
        }
        const editor = editors[0];
        editor.scrollIntoView({block: 'center'});
        editor.focus();
        const selection = window.getSelection();
        selection.collapse(editor, editor.childNodes.length);
        selection.modify('move', 'backward', 'character');
        selection.modify('move', 'forward', 'lineboundary');
        return document.execCommand('insertText', false, text);
    }"""
    inserted = evaluate_js(
        js, port=port, tab_index=tab_index, argument={"xpath": xpath, "text": text}
    )
    if not inserted:
        raise GPMError("Trình duyệt không chèn được chữ vào ô Lexical.")
    return inserted


#button submit
SUBMIT_XPATH = '//div[@id="focused-state-composer-submit"]//div[@role="button"]'

def click_comment_submit(*, port=PROFILE_CDP_PORT, tab_index=0, xpath=SUBMIT_XPATH, wait_seconds=0):
    """Bấm phần tử đầu tiên khớp xpath đang hiển thị và không bị khoá (aria-disabled).

    wait_seconds > 0: thử lại mỗi 0,5s cho tới khi bấm được hoặc hết thời gian.
    """
    js = """(xpath) => {
  const found = document.evaluate(xpath, document, null,
      XPathResult.ORDERED_NODE_SNAPSHOT_TYPE, null);
  let seen = 0, disabled = 0;
  for (let i = 0; i < found.snapshotLength; i++) {
    const el = found.snapshotItem(i);
    if (!el.getClientRects().length || el.closest('[aria-hidden="true"]')) continue;
    seen++;
    const button = el.closest('[role="button"]') || el;
    if (button.getAttribute('aria-disabled') === 'true') { disabled++; continue; }
    button.scrollIntoView({block: 'center'});
    for (const t of ['pointerdown','mousedown','pointerup','mouseup','click'])
      button.dispatchEvent(new MouseEvent(t, {bubbles: true, cancelable: true, view: window}));
    return {clicked: true, label: (button.getAttribute('aria-label') || button.innerText || '').trim().slice(0, 40)};
  }
  return {clicked: false, total: found.snapshotLength, visible: seen, disabled};
}"""
    deadline = time.monotonic() + wait_seconds
    while True:
        result = evaluate_js(js, port=port, tab_index=tab_index, argument=xpath)
        if result["clicked"]:
            print(f"Đã bấm nút: {result['label']}")
            return True
        if time.monotonic() >= deadline:
            raise GPMError(
                f"Không bấm được nút (khớp {result['total']}, đang hiển thị {result['visible']}, "
                f"bị khoá {result['disabled']}) sau {wait_seconds}s. XPath: {xpath}"
            )
        time.sleep(0.5)


VideoBulk_XPATH = '//input[@type="file" and contains(@accept,"video") and @multiple]'
VIDEO_INPUT_XPATH = '//div[@role="dialog"]//input[@type="file"][contains(@accept,"video")]'
ADD_VIDEO_XPATH = '//div[@role="button"][.//span[text()="Add video" or text()="Add Video" or text()="Thêm video"]]'

VIDEO_INPUT = 'input[type="file"][accept*="video"]'

def _set_local_file(page, element, path):
    """Đưa đường dẫn file trên máy cho input, không gửi nội dung (không giới hạn 50MB)."""
    element.evaluate("e => e.setAttribute('data-gpm-upload', '1')")
    cdp = page.context.new_cdp_session(page)
    try:
        res = cdp.send("Runtime.evaluate", {
            "expression": "document.querySelector('[data-gpm-upload]')"})
        cdp.send("DOM.setFileInputFiles", {
            "files": [str(path)], "objectId": res["result"]["objectId"]})
    finally:
        element.evaluate("e => e.removeAttribute('data-gpm-upload')")
        cdp.detach()

def upload_video(file_path, *, port=PROFILE_CDP_PORT, tab_index=0, timeout_ms=None):
    if timeout_ms is None:
        timeout_ms = _ui_timeout() * 1000
    path = Path(file_path).resolve()
    if not path.is_file():
        raise GPMError(f"Không thấy file: {path}")
    api = _playwright_api()
    try:
        with api.sync_playwright() as playwright:
            page = _get_tab(playwright, port, tab_index)
            page.bring_to_front()
            inp = page.locator(VIDEO_INPUT).last
            try:
                inp.wait_for(state="attached", timeout=timeout_ms)
                el = inp.element_handle()
            except api.TimeoutError:
                with page.expect_file_chooser(timeout=timeout_ms) as fc:
                    page.locator(f"xpath={VideoBulk_XPATH}").first.click(timeout=timeout_ms)
                el = fc.value.element
            _set_local_file(page, el, path)
            return str(path)
    except api.TimeoutError as error:
        raise GPMError(f"Không thấy ô upload video trên tab {tab_index}") from error
    except api.Error as error:
        raise GPMError(f"Không upload được video: {error}") from error



REPLACE_VIDEO_XPATH = (
    '//span[normalize-space(.)="Replace Video" or normalize-space(.)="Replace media"'
    ' or normalize-space(.)="Thay video" or normalize-space(.)="Thay file phương tiện"]'
)

def wait_replace_video(
    *,
    port=PROFILE_CDP_PORT,
    tab_index=0,
    timeout_ms=600_000
):
    """Đợi Replace Video xuất hiện."""
    api = _playwright_api()

    try:
        with api.sync_playwright() as playwright:
            page = _get_tab(playwright, port, tab_index)

            el = page.locator(
                f"xpath={REPLACE_VIDEO_XPATH} >> visible=true"
            ).first

            el.wait_for(
                state="visible",
                timeout=timeout_ms
            )

            return True

    except api.TimeoutError as error:
        raise GPMError(
            "Hết thời gian chờ Replace Video xuất hiện."
        ) from error

    except api.Error as error:
        raise GPMError(
            f"Lỗi kiểm tra trạng thái video: {error}"
        ) from error



def wait_upload_complete(
    *,
    port=PROFILE_CDP_PORT,
    tab_index=0,
    timeout_ms=None,
    interval_ms=1000,
    expected_videos=1,
):
    """Theo dõi % upload và hoàn tất ngay khi danh sách uploading rỗng."""
    if timeout_ms is None:
        timeout_ms = config.UPLOAD_TIMEOUT_SECONDS * 1000

    api = _playwright_api()
    deadline = time.monotonic() + timeout_ms / 1000
    last_state = None

    js = """() => {
        const visible = el => {
            const s = getComputedStyle(el);

            return el.getClientRects().length > 0
                && s.visibility !== 'hidden'
                && s.display !== 'none'
                && !el.closest('[aria-hidden="true"]');
        };

        const spans = [...document.querySelectorAll('span')]
            .filter(el => visible(el) && el.children.length === 0);

        const uploading = spans
            .map(el => el.textContent.trim())
            .filter(text => /^(Uploading|Đang tải lên|Đang tải)\\s*\\d+\\s*%$/i.test(text))
            .map(text => parseInt(text.match(/\\d+/)[0], 10));

        return {
            uploading: uploading
        };
    }"""

    try:
        with api.sync_playwright() as playwright:
            page = _get_tab(playwright, port, tab_index)

            while time.monotonic() < deadline:
                state = page.evaluate(js)

                if state != last_state:
                    print(f"Uploading: {state['uploading']}")
                    last_state = state

                # Khi uploading == [] -> hoàn tất
                if not state["uploading"]:
                    print("UPLOAD COMPLETE")
                    return True

                page.wait_for_timeout(interval_ms)

            raise GPMError(
                f"Upload timeout. Last state: {last_state}"
            )

    except api.Error as error:
        raise GPMError(
            f"Lỗi theo dõi upload: {error}"
        ) from error

def scanReel(expand_see_more=True, *, port=PROFILE_CDP_PORT, tab_index=0):
    """Lấy Title và URL của bài đăng có chứa video ([data-video-id]) đầu tiên trên trang."""
    js = """({expandSeeMore}) => {
        // 1. Chỉ tìm đúng khối trình phát video thực tế trên bài đăng (bỏ qua lưới thumbnail Reel tile preview)
        const videoEl = Array.from(document.querySelectorAll('[data-video-id]'))
            .find(el => el.getAttribute('data-video-id') && el.querySelector('video'));

        if (!videoEl) return null;

        const videoId = videoEl.getAttribute('data-video-id');

        // 2. Khoanh vùng chính xác khung bài viết chứa video này (không leo nhầm sang bài khác)
        let cur = videoEl.parentElement;
        let postContainer = null;
        while (cur && cur !== document.body) {
            const videoCount = cur.querySelectorAll('[data-video-id]').length;
            if (videoCount > 1) break; // Chạm khung cha chung của nhiều bài -> dừng

            const hasHeaderOrActions = cur.querySelector(
                '[data-ad-rendering-role="profile_name"], [data-ad-rendering-role="like_button"], [role="article"]'
            );
            if (videoCount === 1 && hasHeaderOrActions) {
                postContainer = cur;
                break;
            }
            cur = cur.parentElement;
        }

        // 3. Lấy URL video sạch (ưu tiên thẻ <a> trong bài nếu có, mặc định ghép từ data-video-id)
        const linkEl = postContainer?.querySelector('a[href*="/reel/"], a[href*="/videos/"]');
        const url = (linkEl && linkEl.href)
            ? linkEl.href.split('?')[0]
            : `https://www.facebook.com/reel/${videoId}/`;

        // 4. Lấy nội dung mô tả/Title trong đúng khung bài viết này (nếu bài không có caption sẽ trả về '')
        let title = '';
        const msgEl = postContainer?.querySelector('[data-ad-rendering-role="story_message"]');
        if (msgEl) {
            if (expandSeeMore) {
                msgEl.querySelectorAll('[role="button"]').forEach(btn => btn.click());
            }
            const clone = msgEl.cloneNode(true);
            clone.querySelectorAll('[role="button"]').forEach(btn => btn.remove());
            title = clone.textContent.replace(/\\s+/g, ' ').replace(/…\\s*$/, '').trim();
        }

        return { video_id: videoId, title, url };
    }"""

    result = evaluate_js(
        js,
        port=port,
        tab_index=tab_index,
        argument={"expandSeeMore": expand_see_more},
    )
    if not result or not result.get("url"):
        raise GPMError("Không tìm thấy bài đăng có video nào trên trang.")
    return result

SHORTS_NOTIFICATIONS_JS = r"""() => [...document.querySelectorAll('a[href*="notif_t=fb_shorts_video_processed"]')].map(a => {
    const p = new URL(a.href).searchParams;
    const c = p.get('content_id');
    const d = c ? atob(c).split(':') : [];
    return {
        notif_id: p.get('notif_id'),
        content_id: c,
        ownerId: (d[1] || '').replace('_I', ''),
        postId: d[2] || '',
        text: a.innerText.replace(/^(Chưa đọc|Unread)\s*/, '').split('\n')[0],
        unread: /^(Chưa đọc|Unread)/.test(a.innerText),
        time: a.querySelector('abbr')?.getAttribute('aria-label'),
        href: a.href,
    };
})"""


def get_shorts_notifications(*, port=PROFILE_CDP_PORT, tab_index=0):
    """Đọc các thông báo "video shorts đã xử lý xong" đang hiển thị trên trang thông báo."""
    return evaluate_js(SHORTS_NOTIFICATIONS_JS, port=port, tab_index=tab_index) or []


LATEST_PAGE_REEL_JS = r"""async () => {
    const v = document.querySelector('[data-video-id]');
    if (!v) return null;
    const post = v.closest('[aria-posinset], [role="article"]')
        || v.closest('div:has([data-ad-rendering-role="story_message"])');
    const getMsg = () => post?.querySelector('[data-ad-rendering-role="story_message"], [data-ad-preview="message"]');
    const more = getMsg()?.querySelector('div[role="button"]:not([aria-hidden="true"])');
    if (more) {
        more.click();
        for (let i = 0; i < 20 && getMsg()?.querySelector('div[role="button"]:not([aria-hidden="true"])') === more; i++)
            await new Promise(r => setTimeout(r, 150));
    }
    const text = (getMsg()?.innerText || '').trim();
    const boost = post?.querySelector('a[href*="target_id="]');
    return {
        page: post?.querySelector('[data-ad-rendering-role="profile_name"]')?.innerText.trim() || null,
        title: text.split('\n')[0],
        fullText: text,
        videoId: v.dataset.videoId,
        reelUrl: `https://www.facebook.com/reel/${v.dataset.videoId}`,
        postId: boost ? new URL(boost.href, location.origin).searchParams.get('target_id') : null,
    };
}"""


def page_profile_url(page_id):
    return f"https://www.facebook.com/profile.php?id={page_id}"


def get_latest_page_reel(page_id, *, port=PROFILE_CDP_PORT, tab_index=0, timeout=None):
    """Mở trang cá nhân của Page và đọc Reel đầu tiên (title, fullText, reelUrl, postId). None nếu không thấy."""
    open_url(page_profile_url(page_id), port=port, tab_index=tab_index)
    try:
        wait_for_any('[data-video-id]', timeout=_ui_timeout(timeout), check_visible=False,
                     description="Reel trên trang Page", port=port, tab_index=tab_index)
    except GPMError as error:
        print(f"{error} → coi như chưa có Reel nào.", flush=True)
        return None
    return evaluate_js(LATEST_PAGE_REEL_JS, port=port, tab_index=tab_index)


YOUR_PAGES_URL ="https://www.facebook.com/pages/?category=your_pages&ref=bookmarks"

YOUR_PAGES_JS = r"""() => {
    const pages = [...document.querySelectorAll('a[href*="facebook.com/"] svg[role="img"][aria-label]')]
        .filter(svg => svg.querySelector('image'))
        .map(svg => {
            const a = svg.closest('a');
            const u = new URL(a.href, location.origin);
            const qid = u.searchParams.get('id');
            const id = qid || u.pathname.split('/').filter(Boolean)[0];
            return {
                name: svg.getAttribute('aria-label').trim(),
                id,
                url: qid ? `https://www.facebook.com/profile.php?id=${id}` : `https://www.facebook.com/${id}`,
            };
        })
        .filter(p => p.name && p.id && !/^(photo|watch|reel|groups|stories)$/.test(p.id));
    return [...new Map(pages.map(p => [p.id, p])).values()];
}"""


def get_your_pages(*, port=PROFILE_CDP_PORT, tab_index=0, timeout=None):
    """Mở trang "Trang của bạn" và trả về [{name, id, url}] của các Page đang quản lý."""
    open_url(YOUR_PAGES_URL, port=port, tab_index=tab_index)
    # Đợi tới khi đọc được ít nhất một Page, rồi đọc lại tới khi số Page đứng yên 1,5s (danh sách hiện dần).
    timeout = _ui_timeout(timeout)
    deadline = time.monotonic() + timeout
    pages = []
    while not pages:
        pages = evaluate_js(YOUR_PAGES_JS, port=port, tab_index=tab_index) or []
        if not pages:
            if time.monotonic() >= deadline:
                print(f"Sau {timeout}s vẫn chưa thấy Page nào trên {YOUR_PAGES_URL}.")
                return []
            time.sleep(0.5)
    stable_since = time.monotonic()
    while time.monotonic() - stable_since < 1.5:
        time.sleep(0.5)
        current = evaluate_js(YOUR_PAGES_JS, port=port, tab_index=tab_index) or []
        if len(current) != len(pages):
            pages, stable_since = current, time.monotonic()
    return pages


def checkPathExists(
    path: str,
    check_visible: bool = True,
    *,
    port=PROFILE_CDP_PORT,
    tab_index=0,
) -> bool:
    """Kiểm tra phần tử (XPath hoặc CSS Selector) có tồn tại trên tab hiện tại hay không."""
    js = """({path, checkVisible}) => {
        const cleanPath = path.trim();
        const isXpath = cleanPath.startsWith('/') || cleanPath.startsWith('(');
        let elements = [];

        if (isXpath) {
            const snap = document.evaluate(
                cleanPath, document, null, XPathResult.ORDERED_NODE_SNAPSHOT_TYPE, null
            );
            elements = Array.from({length: snap.snapshotLength}, (_, i) => snap.snapshotItem(i));
        } else {
            elements = Array.from(document.querySelectorAll(cleanPath));
        }

        if (!checkVisible) return elements.length > 0;
        return elements.some(
            el => el && el.getClientRects().length > 0 && el.checkVisibility()
        );
    }"""

    return bool(
        evaluate_js(
            js,
            port=port,
            tab_index=tab_index,
            argument={"path": path, "checkVisible": check_visible},
        )
    )


def wait_for_any(paths, timeout=None, *, check_visible=True, interval=0.5, description=None,
                 port=PROFILE_CDP_PORT, tab_index=0):
    """Đợi tới khi một trong các XPath/CSS xuất hiện, trả về chỉ số của cái xuất hiện đầu tiên.

    Dùng thay cho time.sleep cố định: đi tiếp ngay khi giao diện đã sẵn sàng,
    hết timeout thì báo lỗi nêu rõ đang đợi gì và URL hiện tại.
    """
    timeout = _ui_timeout(timeout)
    if isinstance(paths, str):
        paths = [paths]
    js = """({paths, checkVisible}) => {
        if (document.readyState === 'loading') return -1;
        for (let i = 0; i < paths.length; i++) {
            const path = paths[i].trim();
            let elements;
            if (path.startsWith('/') || path.startsWith('(')) {
                const snap = document.evaluate(path, document, null, XPathResult.ORDERED_NODE_SNAPSHOT_TYPE, null);
                elements = Array.from({length: snap.snapshotLength}, (_, k) => snap.snapshotItem(k));
            } else {
                elements = Array.from(document.querySelectorAll(path));
            }
            const ok = checkVisible
                ? elements.some(el => el.getClientRects().length > 0 && el.checkVisibility())
                : elements.length > 0;
            if (ok) return i;
        }
        return -1;
    }"""
    deadline = time.monotonic() + timeout
    while True:
        try:
            index = evaluate_js(js, port=port, tab_index=tab_index,
                                argument={"paths": list(paths), "checkVisible": check_visible})
        except GPMError as error:
            # Trang đang chuyển hướng giữa chừng (context bị huỷ): thử lại.
            if "context was destroyed" not in str(error) and "navigation" not in str(error).lower():
                raise
            index = -1
        if index is not None and index >= 0:
            return index
        if time.monotonic() >= deadline:
            try:
                url = evaluate_js("() => location.href", port=port, tab_index=tab_index)
            except GPMError:
                url = "?"
            what = description or " | ".join(paths)
            raise GPMError(f"Hết {timeout:.0f}s chờ giao diện: {what}. URL hiện tại: {url}")
        time.sleep(interval)


def switchPageByName(
    page_name: str,
    timeout: float | None = None,
    *,
    port=PROFILE_CDP_PORT,
    tab_index=0,
) -> bool:
    """Mở menu Profile -> See all profiles -> Chuyển sang Page theo tên."""
    timeout = _ui_timeout(timeout)

    js_click_profile = """() => {
        const profile = document.querySelector(
            'svg[aria-label="Your profile"], svg[aria-label="Trang cá nhân của bạn"]'
        );
        if (!profile) return false;
        const target = profile.closest('[role="button"]') || profile;
        target.click();
        return true;
    }"""

    js_click_see_all = """() => {
        const btn = [...document.querySelectorAll('span')]
            .find(el => ['See all profiles', 'Xem tất cả trang cá nhân'].includes(el.textContent.trim()));
        if (!btn) return false;
        (btn.closest('[role="button"]') || btn).click();
        return true;
    }"""

    js_select_page = """({pageName}) => {
        const pages = document.querySelectorAll('[role="listitem"] [role="button"]');
        const target = [...pages].find(el => {
            const name = el.getAttribute('aria-label')?.trim().replace(/^(Chuyển sang|Switch to)\\s+/, '');
            return name === pageName || name?.startsWith(pageName + ',');
        });
        if (!target) return false;
        target.click();
        return true;
    }"""

    def wait_and_run(js_code: str, argument: dict | None = None, step_timeout: float = 5.0) -> bool:
        deadline = time.monotonic() + step_timeout
        while time.monotonic() < deadline:
            ok = evaluate_js(
                js_code,
                port=port,
                tab_index=tab_index,
                argument=argument or {},
            )
            if ok:
                return True
            time.sleep(0.5)
        return False

    profile_button = 'svg[aria-label="Your profile"], svg[aria-label="Trang cá nhân của bạn"]'
    menu_items = (
        '//span[normalize-space()="See all profiles" or normalize-space()="Xem tất cả trang cá nhân"]'
        ' | //*[@role="listitem"]//*[@role="button"][@aria-label]'
    )

    # Bước 1: Đợi thanh trên cùng của Facebook hiện nút "Your profile" rồi bấm
    wait_for_any(profile_button, timeout=timeout, description="nút 'Trang cá nhân của bạn'",
                 port=port, tab_index=tab_index)
    step_pause("trước khi mở menu trang cá nhân")
    if not wait_and_run(js_click_profile, step_timeout=timeout):
        raise GPMError("Không tìm thấy nút 'Your profile' / 'Trang cá nhân của bạn'.")
    step_pause("sau khi mở menu")

    # Bước 2: Đợi menu mở; nếu chưa thấy Page cần chuyển thì bấm "See all profiles"
    wait_for_any(menu_items, timeout=timeout, description="menu danh sách trang cá nhân",
                 port=port, tab_index=tab_index)
    if not wait_and_run(js_select_page, argument={"pageName": page_name}, step_timeout=2.0):
        if not wait_and_run(js_click_see_all, step_timeout=timeout):
            raise GPMError("Không tìm thấy nút 'See all profiles' / 'Xem tất cả trang cá nhân'.")
        step_pause("sau khi mở danh sách Page")
        # Bước 3: Đợi danh sách tất cả Page rồi bấm Page theo tên
        if not wait_and_run(js_select_page, argument={"pageName": page_name}, step_timeout=timeout):
            raise GPMError(f"Không tìm thấy Page: {page_name}")

    print(f"Đang chuyển sang Page: {page_name}")

    # Bước 4: Facebook tải lại trang sau khi chuyển: đợi trang mới hiện lại thanh trên cùng
    time.sleep(2)
    wait_for_any(profile_button, timeout=timeout, description="Facebook tải xong sau khi chuyển Page",
                 port=port, tab_index=tab_index)
    print(f"Đã chuyển sang Page: {page_name}")
    step_pause("sau khi chuyển Page")
    return True
