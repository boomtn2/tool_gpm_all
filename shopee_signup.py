"""Hỗ trợ đăng ký Shopee Malaysia trên profile GPM.

Có 2 luồng vào trang đăng ký:
- direct_signup: vào thẳng link đăng ký (mặc định SIGNUP_URL, đổi được), gặp trang xác minh thì chờ người dùng giải.
- goto_signup (qua Google):
  1. google_search    : mở google.com, gõ từ khoá, Enter. Gặp captcha Google thì chờ người dùng giải.
  2. open_shopee_result: bấm kết quả có link https://<tên miền của link đăng ký>/ (mặc định shopee.com.my)
  3. click_signup      : trên Shopee bấm "Sign Up" để ra trang đăng ký.
Sau đó điền số điện thoại / mã OTP. Mọi captcha do người dùng tự giải trong trình duyệt.
"""

import os
import random
import re
import time
from urllib.parse import urlparse

from gpm.browser import _cdp_url, _playwright_api
from gpm.client import GPMClient, GPMError
from gpm.gpm_profile import open_profile, place_window

SIGNUP_PATH = "/buyer/signup"
SIGNUP_URL = "https://shopee.com.my/buyer/signup?next=https%3A%2F%2Fshopee.com.my%2F"
GOOGLE_URL = "https://www.google.com/"
DEFAULT_QUERY = "shopee"
SEARCH_BOX = "textarea[name='q'], input[name='q']"
DEFAULT_SITE = "shopee.com.my"
SIGNUP_LINK = "a[href*='/buyer/signup']"
CAPTCHA_WAIT = 600          # tối đa 10 phút chờ người dùng giải captcha
PHONE_INPUT = "input[name='phone']"
NEXT_BUTTON = "button[aria-label='Sign up with your phone number']"
# Các kiểu ô nhập OTP thường gặp; chọn ô hiển thị đầu tiên khớp.
OTP_INPUTS = (
    "input[autocomplete='one-time-code']",
    "input[name='otp']",
    "input[name='code']",
    "input[aria-label*='OTP' i]",
    "input[aria-label*='verification' i]",
    "input[placeholder*='code' i]",
    "input[placeholder*='OTP' i]",
    "input[maxlength='6']",
    "input[maxlength='1']",
)

# ── Giảm tốc độ (chống bị Shopee chặn traffic / gắn cờ bot) ──────────────────
# Mọi thao tác nghỉ ngẫu nhiên giống người thật, nhân theo PACE.
# Chỉnh qua biến môi trường SHOPEE_PACE (1.0 = bình thường, 2.0 = chậm gấp đôi).
try:
    PACE = max(0.3, float(os.getenv("SHOPEE_PACE", "1.8")))
except (TypeError, ValueError):
    PACE = 1.8


def human_pause(lo=0.6, hi=1.4):
    """Nghỉ một khoảng ngẫu nhiên (giây) đã nhân theo PACE, giống người đang đọc/di chuột."""
    time.sleep(random.uniform(lo, hi) * PACE)


def human_type(box, text, base_ms=130):
    """Gõ từng ký tự với độ trễ ngẫu nhiên (ms) giống người thật, nhân theo PACE.

    Thỉnh thoảng dừng lâu hơn một chút như người vừa gõ vừa nghĩ.
    Ô phải đang được focus sẵn (nơi gọi đã click)."""
    for i, ch in enumerate(text):
        box.type(ch, delay=0)
        pause = random.uniform(base_ms * 0.5, base_ms * 1.5) / 1000.0
        if i and random.random() < 0.12:       # đôi lúc ngập ngừng
            pause += random.uniform(0.25, 0.6)
        time.sleep(pause * PACE)


def create_profile(name, group_id=None, raw_proxy=""):
    """Tạo profile GPM mới, trả về id."""
    return GPMClient().create_profile(name, group_id=group_id, raw_proxy=raw_proxy)["id"]


def open_browser(profile_id, slot=None, total=None):
    """Mở profile, xếp cửa sổ vào ô slot của lưới total ô (nếu có). Không điều hướng. Trả cổng CDP."""
    port = open_profile(profile_id)
    if slot is not None and total:
        try:
            place_window(port, slot, total)
        except GPMError:
            pass
    return port


def _noop(_state):
    pass


def _google_captcha(page):
    """Trang chặn của Google (/sorry/) hoặc khung reCAPTCHA đang HIỂN THỊ mà chưa có kết quả tìm kiếm.
    (Trang kết quả bình thường đôi khi có iframe reCAPTCHA ẩn, không tính.)"""
    if "/sorry/" in page.url:
        return True
    try:
        if page.locator("#rso, #search").count():
            return False
        return any(f.is_visible() for f in
                   page.locator("iframe[src*='recaptcha'], #captcha-form, form#challenge-form").all())
    except Exception:
        return False


def _wait_captcha(page, is_blocked, notify, what, timeout=CAPTCHA_WAIT):
    """Nếu đang bị captcha thì báo và chờ người dùng tự giải xong. Trả True nếu đã phải chờ."""
    if not is_blocked(page):
        return False
    notify(f"🧩 Captcha {what}: hãy tự giải trong cửa sổ")
    page.bring_to_front()
    deadline = time.monotonic() + timeout
    while is_blocked(page):
        if time.monotonic() > deadline:
            raise GPMError(f"Quá {timeout // 60} phút chưa giải captcha {what}.")
        time.sleep(1)
    notify(f"✔ Đã qua captcha {what}")
    time.sleep(1)
    return True


def _accept_google_consent(page):
    for label in ("Accept all", "I agree", "Chấp nhận tất cả", "Tôi đồng ý", "Terima semua"):
        button = page.get_by_role("button", name=label)
        try:
            if button.count() and button.first.is_visible():
                button.first.click()
                time.sleep(1)
                return
        except Exception:
            return


def google_search(port, query=DEFAULT_QUERY, notify=_noop):
    """Bước 1: mở Google, gõ từ khoá và tìm. Gặp captcha thì chờ người dùng giải."""
    api = _playwright_api()
    try:
        with _session(port, prefer="google") as page:
            notify("🔎 Đang mở Google…")
            if "google." not in page.url:
                page.goto(GOOGLE_URL, wait_until="domcontentloaded", timeout=60_000)
            _wait_captcha(page, _google_captcha, notify, "Google")
            _accept_google_consent(page)
            box = page.locator(SEARCH_BOX).first
            box.wait_for(state="visible", timeout=30_000)
            human_pause(0.5, 1.2)              # nhìn trang một nhịp trước khi gõ
            box.click()
            box.fill("")
            human_type(box, query)
            human_pause(0.4, 1.0)
            box.press("Enter")
            notify("🔎 Đang chờ kết quả tìm kiếm…")
            deadline = time.monotonic() + CAPTCHA_WAIT
            while time.monotonic() < deadline:
                if _wait_captcha(page, _google_captcha, notify, "Google"):
                    continue
                if page.locator("#search, #rso").count():
                    notify("✔ Đã có kết quả Google")
                    return True
                time.sleep(1)
    except api.Error as error:
        raise GPMError(f"Lỗi khi tìm Google: {error}") from error
    raise GPMError("Không thấy trang kết quả Google.")


_MARK_SHOPEE_RESULT_JS = """(pattern) => {
    const re = new RegExp(pattern, 'i');
    document.querySelectorAll('[data-shopee-pick]').forEach(a => a.removeAttribute('data-shopee-pick'));
    const anchors = [...document.querySelectorAll('#rso a, #search a')].filter(a => a.querySelector('h3'));
    for (const a of anchors) {
        if (a.closest('#tads, #bottomads')) continue;          // bỏ quảng cáo
        const box = a.closest('.MjjYud, .g, [data-hveid]');
        const cite = a.querySelector('cite') || (box && box.querySelector('cite'));
        const shown = (cite ? cite.textContent : '').split(' ')[0].trim();
        const real = a.getAttribute('data-href') || a.href || '';
        if (re.test(shown) || re.test(real)) {
            a.setAttribute('data-shopee-pick', '1');
            return shown || real;
        }
    }
    return null;
}"""


def _host(url):
    try:
        return (urlparse(url).hostname or "").lower()
    except ValueError:
        return ""


def _is_shopee(url):
    host = _host(url)
    return host.startswith("shopee.") or ".shopee." in host


def normalize_url(text):
    """Chuẩn hoá link người dùng nhập: thêm https:// nếu thiếu. Sai thì ném ValueError."""
    url = (text or "").strip()
    if not url:
        return SIGNUP_URL
    if "://" not in url:
        url = "https://" + url
    if urlparse(url).scheme not in {"http", "https"} or not _host(url):
        raise ValueError(f"Link không hợp lệ: {text}")
    return url


def site_of(url):
    """Tên miền Shopee của link, vd https://s.shopee.com.my/abc -> shopee.com.my (dùng để chọn kết quả Google)."""
    host = _host(url)
    if "shopee." in host:
        return host[host.index("shopee."):]
    return host[4:] if host.startswith("www.") else host or DEFAULT_SITE


def _site_pattern(site):
    return rf"^https?://([a-z0-9-]+\.)?{re.escape(site)}(/|$)"


def _shopee_pages(page):
    return [p for p in page.context.pages if _is_shopee(p.url)]


def open_shopee_result(port, notify=_noop, timeout=60, site=DEFAULT_SITE):
    """Bước 2: trên trang kết quả Google, bấm kết quả trỏ tới https://<site>/ (mặc định shopee.com.my)."""
    api = _playwright_api()
    try:
        with _session(port, prefer="google") as page:
            if "google." not in page.url:
                raise GPMError("Tab hiện tại không phải trang kết quả Google, chạy bước 'Tìm Google' trước.")
            _wait_captcha(page, _google_captcha, notify, "Google")
            # Google bọc link kết quả thành /goto?url=… nên nhận diện theo URL hiển thị (cite) của kết quả.
            found = page.evaluate(_MARK_SHOPEE_RESULT_JS, _site_pattern(site))
            if not found:
                raise GPMError(f"Không thấy kết quả https://{site}/ trên trang Google. "
                               "Thử đổi từ khoá (vd 'shopee malaysia') rồi tìm lại.")
            target = page.locator("a[data-shopee-pick='1']").first
            notify("🛒 Đang mở Shopee từ kết quả Google…")
            target.scroll_into_view_if_needed()
            human_pause(0.8, 1.8)              # dừng như người đọc kết quả rồi mới bấm
            target.click()
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                pages = _shopee_pages(page)
                if pages:
                    shop = pages[-1]
                    shop.bring_to_front()
                    shop.wait_for_load_state("domcontentloaded", timeout=60_000)
                    human_pause(1.2, 2.5)      # để trang ổn định, không thao tác tức thì
                    _choose_english(shop, timeout=5)
                    notify("🛒 Đã vào Shopee")
                    return True
                time.sleep(0.5)
    except api.Error as error:
        raise GPMError(f"Lỗi khi mở kết quả Shopee: {error}") from error
    raise GPMError(f"Đã bấm kết quả nhưng chưa vào được {site}.")


def _shopee_verify(page):
    """Trang xác minh chống bot của Shopee (đường dẫn /verify/...). Có nút Sign Up hiển thị thì không phải."""
    from urllib.parse import urlparse
    if not urlparse(page.url).path.startswith("/verify"):
        return False
    try:
        return not any(l.is_visible() for l in page.locator(SIGNUP_LINK).all())
    except Exception:
        return True


def _close_shopee_popups(page):
    _choose_english(page, timeout=0.5)
    for selector in (".shopee-popup__close-btn", "div.home-popup__close-area", "[aria-label='Close']"):
        try:
            close = page.locator(selector).first
            if close.count() and close.is_visible():
                close.click()
                time.sleep(0.5)
        except Exception:
            pass


def click_signup(port, notify=_noop, timeout=CAPTCHA_WAIT):
    """Bước 3: trên Shopee bấm 'Sign Up' để ra trang đăng ký. Gặp trang xác minh thì chờ người dùng."""
    api = _playwright_api()
    try:
        with _session(port, prefer="shopee") as page:
            if not _is_shopee(page.url):
                raise GPMError("Chưa ở Shopee, chạy bước 'Vào Shopee' hoặc 'Vào thẳng link' trước.")
            if SIGNUP_PATH in page.url:
                notify("✅ Trang đăng ký: sẵn sàng điền số")
                return True
            notify("👆 Đang tìm nút Sign Up…")
            deadline = time.monotonic() + timeout
            clicked = False
            while time.monotonic() < deadline:
                if SIGNUP_PATH in page.url:
                    _choose_english(page, timeout=3)
                    notify("✅ Trang đăng ký: sẵn sàng điền số")
                    return True
                if _wait_captcha(page, _shopee_verify, notify, "Shopee"):
                    continue
                _close_shopee_popups(page)
                if not clicked:
                    link = page.locator(SIGNUP_LINK)
                    visible = [l for l in link.all() if l.is_visible()]
                    if visible:
                        human_pause(0.8, 1.8)  # dừng trước khi bấm Sign Up
                        visible[0].click()
                        clicked = True
                        time.sleep(2 * PACE)
                        continue
                time.sleep(1)
                if clicked and SIGNUP_PATH not in page.url:
                    clicked = False     # bấm chưa ăn (popup che…), thử lại
    except api.Error as error:
        raise GPMError(f"Lỗi khi bấm Sign Up: {error}") from error
    raise GPMError("Không vào được trang đăng ký (không thấy nút Sign Up).")


def goto_signup(port, query=DEFAULT_QUERY, notify=_noop, site=DEFAULT_SITE):
    """Chạy đủ 3 bước: Google → kết quả https://<site>/ → Sign Up."""
    google_search(port, query, notify)
    open_shopee_result(port, notify, site=site)
    return click_signup(port, notify)


def direct_signup(port, notify=_noop, url=SIGNUP_URL):
    """Luồng vào thẳng: mở link (mặc định trang đăng ký Shopee MY, có thể là link rút gọn chuyển hướng về Shopee).
    Bị chuyển về trang chủ/đăng nhập thì bấm Sign Up."""
    url = normalize_url(url)
    api = _playwright_api()
    try:
        with _session(port, prefer="shopee") as page:
            notify("⇢ Đang vào thẳng link…")
            page.goto(url, wait_until="domcontentloaded", timeout=60_000)
            deadline = time.monotonic() + 20          # chờ link rút gọn / chuyển hướng về Shopee
            while not _is_shopee(page.url) and time.monotonic() < deadline:
                time.sleep(0.5)
            if not _is_shopee(page.url):
                raise GPMError(f"Link không dẫn về Shopee (đang ở {page.url[:80]}).")
    except api.Error as error:
        raise GPMError(f"Lỗi khi mở link: {error}") from error
    return click_signup(port, notify)


FLOWS = {"google": "Qua Google", "direct": "Vào thẳng link"}


def run_flow(port, flow="google", query=DEFAULT_QUERY, notify=_noop, url=SIGNUP_URL):
    """Vào trang đăng ký theo luồng đã chọn: 'google' (tìm kết quả cùng tên miền với url) hoặc 'direct' (mở url)."""
    if flow == "direct":
        return direct_signup(port, notify, url)
    return goto_signup(port, query, notify, site=site_of(normalize_url(url)))


def on_signup_page(port):
    with _session(port, prefer="shopee") as page:
        return SIGNUP_PATH in page.url


def arrange(ports):
    """Xếp lại các cửa sổ (theo thứ tự ports) thành lưới phủ màn hình chính."""
    for slot, port in enumerate(ports):
        place_window(port, slot, len(ports))


def close_profile(profile_id):
    try:
        GPMClient().stop_profile(profile_id)
    except GPMError:
        pass


def delete_profile(profile_id):
    """Đóng rồi xoá profile."""
    close_profile(profile_id)
    time.sleep(1.5)
    GPMClient().delete_profile(profile_id)


class _session:
    """Kết nối CDP tới profile, trả về tab Shopee (hoặc tab đầu tiên)."""

    def __init__(self, port, prefer="shopee"):
        self.port = port
        self.prefer = prefer

    def __enter__(self):
        self.api = _playwright_api()
        self.pw = self.api.sync_playwright().start()
        try:
            browser = self.pw.chromium.connect_over_cdp(_cdp_url(self.port), timeout=15_000)
            pages = [p for c in browser.contexts for p in c.pages if not p.url.startswith("devtools:")]
            if self.prefer == "shopee":
                preferred = [p for p in pages if _is_shopee(p.url)]
            elif self.prefer == "google":
                preferred = [p for p in pages if "google." in _host(p.url)]
            else:
                preferred = []
            if preferred:
                page = preferred[-1]
            elif pages:
                page = pages[0]
            else:
                page = browser.contexts[0].new_page()
            page.bring_to_front()
            return page
        except Exception:
            self.pw.stop()
            raise

    def __exit__(self, *exc):
        self.pw.stop()


def _choose_english(page, timeout=8):
    """Đóng popup chọn ngôn ngữ nếu có."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        button = page.locator("button.shopee-button-outline", has_text="English")
        if button.count() and button.first.is_visible():
            button.first.click()
            return True
        time.sleep(0.5)
    return False


def fill_phone(port, phone_local, click_next=False, timeout=30):
    """Điền số (không có mã 60) vào form đăng ký. Mặc định không bấm NEXT: người dùng tự bấm và giải captcha."""
    api = _playwright_api()
    try:
        with _session(port) as page:
            if SIGNUP_PATH not in page.url:
                raise GPMError("Chưa ở trang đăng ký Shopee. Chạy các bước Google → Shopee → Sign Up trước.")
            _choose_english(page, timeout=3)
            box = page.locator(PHONE_INPUT).first
            box.wait_for(state="visible", timeout=timeout * 1000)
            human_pause(0.5, 1.2)
            box.click()
            box.fill("")
            human_type(box, phone_local, base_ms=150)
            if click_next:
                button = page.locator(NEXT_BUTTON).first
                deadline = time.monotonic() + 10
                while button.is_disabled() and time.monotonic() < deadline:
                    time.sleep(0.3)
                if button.is_disabled():
                    raise GPMError("Nút NEXT vẫn bị khoá sau khi điền số, kiểm tra lại số điện thoại.")
                human_pause(0.6, 1.4)          # dừng trước khi bấm NEXT
                button.click()
    except api.TimeoutError as error:
        raise GPMError("Không thấy ô nhập số điện thoại trên trang đăng ký Shopee.") from error
    except api.Error as error:
        raise GPMError(f"Lỗi khi điền số: {error}") from error


OTHER_METHODS_TEXT = re.compile(r"^\s*Other Methods\s*$", re.I)
SMS_TEXT = re.compile(r"^\s*SMS\s*$", re.I)
# Ô OTP chắc chắn (không gồm maxlength), dùng để biết đã sang bước nhập mã.
OTP_READY = ", ".join(OTP_INPUTS[:4])


def _visible(locator):
    try:
        return [b for b in locator.all() if b.is_visible()]
    except Exception:
        return []


def choose_sms(port, notify=_noop, timeout=CAPTCHA_WAIT):
    """Chờ người dùng bấm NEXT + giải captcha. Khi Shopee hiện popup "gửi mã qua WhatsApp"
    thì bấm "Other Methods" rồi chọn "SMS". Trả True nếu đã chọn SMS, False nếu đã sang bước
    nhập mã mà không cần chọn (hoặc hết giờ)."""
    api = _playwright_api()
    deadline = time.monotonic() + timeout
    try:
        with _session(port) as page:
            while time.monotonic() < deadline:
                sms = _visible(page.locator("button", has_text=SMS_TEXT))
                if sms:
                    sms[0].click()
                    notify("✔ Đã chọn gửi mã qua SMS")
                    return True
                other = _visible(page.locator("button", has_text=OTHER_METHODS_TEXT))
                if other:
                    other[0].click()
                    notify("Đã bấm Other Methods, đang chọn SMS…")
                    time.sleep(1)
                    continue
                if _visible(page.locator(OTP_READY)):
                    return False
                time.sleep(1)
    except api.Error as error:
        raise GPMError(f"Lỗi khi chọn gửi mã qua SMS: {error}") from error
    return False


OTP_NEXT_BUTTON = "button[aria-label='Submit OTP to continue registration']"
PASSWORD_INPUT = "input[name='password']"
SIGN_UP_TEXT = re.compile(r"^\s*Sign Up\s*$", re.I)
_PASSWORD_RE = re.compile(r"^[!-~]{8,16}$")       # chữ, số và dấu câu ASCII thường dùng


def password_problem(password):
    """Kiểm tra mật khẩu theo luật Shopee. Trả câu báo lỗi, hoặc None nếu hợp lệ."""
    if not password:
        return "Chưa nhập mật khẩu đăng ký."
    if not _PASSWORD_RE.match(password):
        return "Mật khẩu phải dài 8-16 ký tự, chỉ gồm chữ, số và dấu câu thông dụng (không dấu cách, không tiếng Việt)."
    if not re.search(r"[a-z]", password) or not re.search(r"[A-Z]", password):
        return "Mật khẩu cần ít nhất 1 chữ thường và 1 chữ HOA."
    return None


def _type_password(page, box, password, notify, tries=3):
    """Gõ mật khẩu rồi đợi tới khi ô hiển thị đủ đúng mật khẩu và đứng yên (không còn phím đang xử lý)."""
    for _ in range(tries):
        box.click()
        box.fill("")
        human_type(box, password, base_ms=140)
        stable_since, last = None, None
        until = time.monotonic() + 6
        while time.monotonic() < until:
            value = box.input_value()
            if value != last:
                last, stable_since = value, time.monotonic()
            elif value == password and time.monotonic() - stable_since >= 0.8:
                notify("Đã điền đủ mật khẩu")
                return
            time.sleep(0.2)
        notify("Mật khẩu điền chưa đủ, gõ lại…")
    raise GPMError("Không điền được mật khẩu vào ô Password (ô không nhận đủ ký tự).")


def finish_signup(port, password, notify=_noop, timeout=60):
    """Sau khi đã điền OTP: bấm Next, nhập mật khẩu rồi bấm Sign Up (Shopee tự đăng nhập luôn)."""
    problem = password_problem(password)
    if problem:
        raise GPMError(problem)
    api = _playwright_api()
    deadline = time.monotonic() + timeout
    try:
        with _session(port) as page:
            # 1. Bấm Next của bước OTP (có khi Shopee tự sang bước mật khẩu thì bỏ qua).
            clicked = False
            while not _visible(page.locator(PASSWORD_INPUT)):
                if time.monotonic() > deadline:
                    raise GPMError("Không thấy nút Next sau OTP hoặc bước đặt mật khẩu.")
                buttons = _visible(page.locator(OTP_NEXT_BUTTON))
                if buttons and buttons[0].is_enabled() and not clicked:
                    buttons[0].click()
                    clicked = True
                    notify("Đã bấm Next, chờ bước đặt mật khẩu…")
                time.sleep(0.5)
            # 2. Nhập mật khẩu.
            box = _visible(page.locator(PASSWORD_INPUT))[0]
            _type_password(page, box, password, notify)
            # 3. Bấm Sign Up khi Shopee mở khoá nút VÀ ô mật khẩu vẫn đủ ký tự (không bấm lúc đang gõ dở).
            submit = page.locator("form").filter(has=page.locator(PASSWORD_INPUT)) \
                .locator("button", has_text=SIGN_UP_TEXT).first
            until = time.monotonic() + 15
            while time.monotonic() < until:
                if box.input_value() != password:
                    _type_password(page, box, password, notify)       # bị mất / thiếu ký tự: gõ lại
                    continue
                if not submit.is_disabled():
                    break
                time.sleep(0.3)
            if submit.is_disabled():
                raise GPMError("Nút Sign Up vẫn bị khoá: Shopee không nhận mật khẩu này.")
            time.sleep(0.8)                     # cho giao diện cập nhật xong rồi mới bấm
            if box.input_value() != password:
                raise GPMError("Ô mật khẩu bị thay đổi trước khi bấm Sign Up, thử lại.")
            notify("Mật khẩu đã điền xong, đang bấm Sign Up…")
            submit.click()
            # 4. Chờ rời bước mật khẩu = đăng ký + đăng nhập xong.
            while time.monotonic() < deadline + 30:
                if SIGNUP_PATH not in page.url or not _visible(page.locator(PASSWORD_INPUT)):
                    return True
                time.sleep(1)
            raise GPMError("Đã bấm Sign Up nhưng trang chưa chuyển, kiểm tra trong trình duyệt.")
    except api.Error as error:
        raise GPMError(f"Lỗi khi hoàn tất đăng ký: {error}") from error


EMAIL_PATH = "/user/account/email"
EMAIL_INPUT = "input[name='email']"
EMAIL_ERROR = "[id^='authentication-input-error']"
# Username nằm cạnh link "Edit Profile" ở cột trái trang tài khoản (class bị mã hoá nên tìm theo cấu trúc).
_USERNAME_JS = """() => {
  const link = [...document.querySelectorAll("a[href='/user/account/profile']")]
      .find(a => /edit profile/i.test(a.textContent));
  if (!link) return "";
  let box = link.parentElement;
  while (box && box.children.length < 2) box = box.parentElement;
  const first = box && box.children[0];
  return first && first !== link ? first.textContent.trim() : "";
}"""


def email_url(site=DEFAULT_SITE):
    return f"https://{site}{EMAIL_PATH}"


def read_username(page):
    try:
        return page.evaluate(_USERNAME_JS) or ""
    except Exception:
        return ""


def add_email(port, email, notify=_noop, site=DEFAULT_SITE, timeout=120):
    """Trên trang Add Email ĐANG MỞ của tài khoản Shopee (không tự mở link), lấy username, điền email rồi bấm Next
    để Shopee gửi mã OTP về email. Trả dict {"username", "submitted", "message"}.
    submitted=False nghĩa là email CHƯA được gửi đi (có thể dùng cho tài khoản khác)."""
    api = _playwright_api()
    result = {"username": "", "submitted": False, "message": ""}
    try:
        with _session(port) as page:
            # Không tự mở link: làm trên trang đang mở, chờ tới khi trang "Add Email Address" hiện đủ
            # (username ở cột trái + ô nhập email).
            notify("Chờ trang Add Email Address (ô New Email Address)…")
            deadline = time.monotonic() + timeout
            box = page.locator(EMAIL_INPUT).first
            input_since = None
            while time.monotonic() < deadline:
                result["username"] = result["username"] or read_username(page)
                if _visible(page.locator(EMAIL_INPUT)):
                    input_since = input_since or time.monotonic()
                    # Có username thì làm ngay; trang không có cột username thì đợi thêm 3 giây rồi vẫn làm.
                    if result["username"] or time.monotonic() - input_since > 3:
                        break
                else:
                    input_since = None
                time.sleep(0.5)
            if not _visible(page.locator(EMAIL_INPUT)):
                raise GPMError("Không thấy ô 'New Email Address' trên trang đang mở "
                               "(mở trang Add Email trong profile trước, hoặc tài khoản đã có email).")
            notify(f"Username: {result['username'] or '?'}; đang điền email…")
            human_pause(0.5, 1.2)
            box.click()
            box.fill("")
            human_type(box, email, base_ms=90)
            form = page.locator("form").filter(has=page.locator(EMAIL_INPUT))
            button = form.locator("button", has_text=re.compile(r"^\s*Next\s*$", re.I)).first
            until = time.monotonic() + 10
            while time.monotonic() < until:
                errors = [e.inner_text().strip() for e in _visible(page.locator(EMAIL_ERROR))]
                errors = [e for e in errors if e]
                if errors:
                    raise GPMError(f"Shopee không nhận email: {errors[0]}")
                if button.get_attribute("aria-disabled") != "true" and button.is_enabled():
                    break
                time.sleep(0.3)
            else:
                raise GPMError("Nút Next vẫn bị khoá sau khi điền email.")
            button.click()
            result["submitted"] = True
            notify("Đã bấm Next, chờ Shopee gửi OTP…")
            # Chờ rời bước nhập email (sang bước nhập OTP / xác minh) hoặc Shopee báo lỗi.
            until = time.monotonic() + 20
            while time.monotonic() < until:
                errors = [e.inner_text().strip() for e in _visible(page.locator(EMAIL_ERROR))]
                errors = [e for e in errors if e]
                if errors:
                    result["message"] = f"Shopee báo: {errors[0]}"
                    return result
                if not _visible(page.locator(EMAIL_INPUT)):
                    result["message"] = "Đã gửi, chờ nhập OTP email"
                    return result
                time.sleep(0.5)
            result["message"] = "Đã bấm Next (chưa thấy chuyển bước, kiểm tra trong trình duyệt)"
            return result
    except api.TimeoutError as error:
        raise GPMError("Trang email Shopee tải quá lâu.") from error
    except api.Error as error:
        raise GPMError(f"Lỗi khi điền email: {error}") from error


EMAIL_OTP_INPUT = "input[aria-label='Email Verification Code'], input[autocomplete='one-time-code']"


def fill_email_otp(port, code, notify=_noop, timeout=30):
    """Bước "Your verification code is sent via Email": điền mã OTP email rồi bấm Next.
    Trả câu báo kết quả; lỗi thì ném GPMError."""
    api = _playwright_api()
    try:
        with _session(port) as page:
            deadline = time.monotonic() + timeout
            boxes = []
            while time.monotonic() < deadline:
                boxes = [b for b in _visible(page.locator(EMAIL_OTP_INPUT)) if b.is_enabled()]
                if boxes:
                    break
                time.sleep(0.5)
            if not boxes:
                raise GPMError("Không thấy ô nhập mã OTP email trên trang Shopee (đã sang bước khác?).")
            box = boxes[0]
            human_pause(0.5, 1.2)
            for _ in range(3):
                box.click()
                box.fill("")
                human_type(box, code, base_ms=160)
                until = time.monotonic() + 4
                while time.monotonic() < until and box.input_value() != code:
                    time.sleep(0.2)
                if box.input_value() == code:
                    break
            else:
                raise GPMError("Ô OTP không nhận đủ mã.")
            notify("Đã điền mã OTP email, đang bấm Next…")
            button = page.locator("button", has_text=re.compile(r"^\s*Next\s*$", re.I)).first
            until = time.monotonic() + 10
            while time.monotonic() < until and (not button.is_visible() or button.is_disabled()):
                if not _visible(page.locator(EMAIL_OTP_INPUT)):
                    return "Đã xác nhận email (Shopee tự chuyển bước)"
                time.sleep(0.3)
            if button.is_visible() and not button.is_disabled():
                time.sleep(0.5)
                button.click()
            # Chờ rời bước OTP; Shopee báo sai mã thì ô vẫn còn kèm dòng lỗi.
            until = time.monotonic() + 15
            while time.monotonic() < until:
                if not _visible(page.locator(EMAIL_OTP_INPUT)):
                    return "Đã xác nhận email"
                errors = [t for t in (e.inner_text().strip() for e in
                                      _visible(page.locator(".EvuAx5, [role='alert'], [aria-live='polite']"))) if t]
                if errors and re.search(r"(?i)invalid|incorrect|wrong|expired|sai", errors[0]):
                    raise GPMError(f"Shopee báo: {errors[0]}")
                time.sleep(0.5)
            return "Đã bấm Next (chưa thấy chuyển bước, kiểm tra trong trình duyệt)"
    except api.Error as error:
        raise GPMError(f"Lỗi khi điền OTP email: {error}") from error


def fill_otp(port, code, timeout=60):
    """Đợi ô nhập OTP xuất hiện (sau khi người dùng giải captcha) rồi điền mã."""
    api = _playwright_api()
    deadline = time.monotonic() + timeout
    try:
        with _session(port) as page:
            while time.monotonic() < deadline:
                for selector in OTP_INPUTS:
                    boxes = [b for b in page.locator(selector).all() if b.is_visible() and b.is_enabled()]
                    if not boxes:
                        continue
                    human_pause(0.5, 1.2)
                    boxes[0].click()
                    if len(boxes) == 1:
                        boxes[0].fill("")
                    # Ô OTP tách từng ký tự sẽ tự nhảy ô khi gõ. Gõ từng số có nhiễu như người thật.
                    for ch in code:
                        page.keyboard.type(ch, delay=0)
                        time.sleep(random.uniform(0.09, 0.22) * PACE)
                    return True
                time.sleep(1)
    except api.Error as error:
        raise GPMError(f"Lỗi khi điền mã OTP: {error}") from error
    raise GPMError("Chưa thấy ô nhập OTP. Hãy giải captcha / chọn gửi qua SMS rồi bấm 'Điền mã'.")
