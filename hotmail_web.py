"""Log Hotmail / Outlook accounts in on the web inside the GPM profile "Hotmail".

Every account gets its own window with an isolated browser context (separate cookies), so many
accounts can be signed in at the same time inside one GPM profile. The windows are moved to a
Windows virtual desktop (default name "Hotmail") so they do not cover the main screen.
"""
import os
import re
import subprocess
import sys
import threading
import time

from gpm.browser import CDP_CONNECT_TIMEOUT_MS, _cdp_url, _playwright_api
from gpm.client import GPMClient, GPMError
from gpm.gpm_profile import _primary_work_area, grid_shape, open_profile

PROFILE_NAME = "Hotmail"
DESKTOP_NAME = "Hotmail"
LOGIN_URL = "https://login.live.com/login.srf?wa=wsignin1.0&wreply=https%3A%2F%2Foutlook.live.com%2Fmail%2F0%2F"
MAIL_URL = "https://outlook.live.com/mail/0/"
VDESK_SCRIPT = "vdesk.ps1"

EMAIL_INPUT = "input#usernameEntry, input[name='loginfmt'], input[type='email']"
PASSWORD_INPUT = "input[name='passwd'], input[type='password']"
PRIMARY = ("button[data-testid='primaryButton'], #idSIButton9, input[type='submit']#idSIButton9, "
           "#acceptButton")
SECONDARY = "button[data-testid='secondaryButton'], #idBtn_Back, #declineButton"


def _noop(_msg):
    pass


def _script_path(name):
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, name)


# ---------------------------------------------------------------- virtual desktop
def vdesk(action, name=DESKTOP_NAME, pids=None, hwnds=None, timeout=30):
    """Run vdesk.ps1. Returns its output lines; raises GPMError on failure."""
    args = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
            _script_path(VDESK_SCRIPT), action, "-Name", name or "main"]
    if pids:
        args += ["-Pids", ",".join(str(p) for p in pids)]
    if hwnds:
        args += ["-Hwnds", ",".join(str(h) for h in hwnds)]
    try:
        out = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", errors="replace",
                             timeout=timeout, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
    except (OSError, subprocess.TimeoutExpired) as error:
        raise GPMError(f"Không điều khiển được màn hình ảo: {error}") from error
    lines = [l.strip() for l in out.splitlines() if l.strip()]
    result = next((l for l in reversed(lines) if l.startswith("RESULT:")), "RESULT: FAIL không có kết quả")
    if not result.startswith("RESULT: OK"):
        raise GPMError("Màn hình ảo: " + result[len("RESULT: FAIL"):].strip())
    return lines


def switch_desktop(name=DESKTOP_NAME, hwnds=None):
    """Go to the desktop (creating it if needed); hwnds (e.g. the tool window) go along."""
    if hwnds:
        vdesk("move", name, hwnds=hwnds)
    vdesk("switch", name)


def browser_pids(profile_id):
    """PIDs of the chrome processes of a GPM profile."""
    command = (
        "Get-CimInstance Win32_Process -Filter \"Name='chrome.exe'\" | "
        f"Where-Object {{ $_.CommandLine -like '*{profile_id}*' }} | ForEach-Object {{ $_.ProcessId }}"
    )
    try:
        out = subprocess.run(["powershell", "-NoProfile", "-Command", command], capture_output=True,
                             text=True, timeout=20,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
    except (OSError, subprocess.TimeoutExpired):
        return []
    return [int(x) for x in out.split() if x.isdigit()]


def move_profile_windows(profile_id, name=DESKTOP_NAME):
    pids = browser_pids(profile_id)
    if pids:
        vdesk("movepid", name, pids=pids)


# ---------------------------------------------------------------- GPM profile / windows
def find_profile_id(name=PROFILE_NAME):
    matches = [p for p in GPMClient().list_profiles(search=name) if p["name"].casefold() == name.casefold()]
    if not matches:
        raise GPMError(f"Không có profile GPM tên {name!r}.")
    if len(matches) > 1:
        raise GPMError(f"Có {len(matches)} profile GPM cùng tên {name!r}.")
    return matches[0]["id"]


def slot_bounds(slot, total):
    area = _primary_work_area()
    cols, rows = grid_shape(total)
    row, col = divmod(slot % (cols * rows), cols)
    xs = [area.left + (area.right - area.left) * i // cols for i in range(cols + 1)]
    ys = [area.top + (area.bottom - area.top) * i // rows for i in range(rows + 1)]
    return {"left": xs[col], "top": ys[row], "width": xs[col + 1] - xs[col], "height": ys[row + 1] - ys[row]}


def _connect(pw, port):
    return pw.chromium.connect_over_cdp(_cdp_url(port), timeout=CDP_CONNECT_TIMEOUT_MS)


def new_window(port, bounds=None, url=LOGIN_URL):
    """Open a window with its own isolated context. Returns (context_id, target_id).
    The context is created with disposeOnDetach=False so it survives after we disconnect."""
    api = _playwright_api()
    try:
        with api.sync_playwright() as pw:
            browser = _connect(pw, port)
            cdp = browser.new_browser_cdp_session()
            ctx = cdp.send("Target.createBrowserContext", {"disposeOnDetach": False})["browserContextId"]
            target = cdp.send("Target.createTarget", {"url": url, "browserContextId": ctx,
                                                      "newWindow": True})["targetId"]
            if bounds:
                try:
                    wid = cdp.send("Browser.getWindowForTarget", {"targetId": target})["windowId"]
                    cdp.send("Browser.setWindowBounds", {"windowId": wid, "bounds": {"windowState": "normal"}})
                    cdp.send("Browser.setWindowBounds", {"windowId": wid, "bounds": bounds})
                except api.Error:
                    pass
            cdp.detach()
            return ctx, target
    except api.Error as error:
        raise GPMError(f"Không mở được cửa sổ mới: {error}") from error


def close_window(port, context_id):
    api = _playwright_api()
    try:
        with api.sync_playwright() as pw:
            cdp = _connect(pw, port).new_browser_cdp_session()
            cdp.send("Target.disposeBrowserContext", {"browserContextId": context_id})
    except api.Error:
        pass


def list_contexts(port):
    """Ids of the isolated contexts that still have a window."""
    api = _playwright_api()
    try:
        with api.sync_playwright() as pw:
            cdp = _connect(pw, port).new_browser_cdp_session()
            infos = cdp.send("Target.getTargets")["targetInfos"]
            return {t.get("browserContextId") for t in infos if t.get("type") == "page"}
    except api.Error:
        return set()


def _find_page(browser, target_id):
    for ctx in browser.contexts:
        for page in ctx.pages:
            try:
                cdp = ctx.new_cdp_session(page)
                tid = cdp.send("Target.getTargetInfo")["targetInfo"]["targetId"]
                cdp.detach()
            except Exception:
                continue
            if tid == target_id:
                return page
    return None


# ---------------------------------------------------------------- login flow
def _visible(locator):
    try:
        return locator.count() > 0 and locator.first.is_visible()
    except Exception:
        return False


def _title(page):
    for sel in ("[data-testid='title']", "#loginHeader", "[role='heading']", "h1"):
        loc = page.locator(sel)
        if _visible(loc):
            try:
                return loc.first.inner_text(timeout=1000).strip()
            except Exception:
                pass
    return ""


def _body(page):
    try:
        return page.inner_text("body", timeout=2000)
    except Exception:
        return ""


def _type_into(page, selector, value):
    box = page.locator(selector).first
    box.click(force=True, timeout=5000)
    box.fill("", force=True, timeout=5000)
    box.type(value, delay=60, timeout=30000)
    for _ in range(10):
        if box.input_value(timeout=2000) == value:
            return
        time.sleep(0.3)
    box.fill(value, force=True)


def _click(page, selector):
    page.locator(selector).first.click(force=True, timeout=5000)


def _click_text(page, pattern):
    loc = page.get_by_text(re.compile(pattern, re.I))
    for i in range(min(loc.count(), 5)):
        el = loc.nth(i)
        if el.is_visible():
            el.click(force=True, timeout=5000)
            return True
    return False


def _click_yes(page):
    """Bấm 'Yes' ở màn hình Stay signed in (nút Yes, hoặc primary id cũ)."""
    for how in (lambda: page.get_by_role("button", name=re.compile(r"^\s*(yes|có)\s*$", re.I)).first,
                lambda: page.locator("#idSIButton9").first,
                lambda: page.locator("button[data-testid='primaryButton']").first):
        try:
            btn = how()
            if btn.count() and btn.is_visible():
                btn.click(force=True, timeout=4000)
                return True
        except Exception:
            continue
    return False


# ---------------------------------------------------------------- đọc OTP từ sellallmail.com
MAILBOX_URL = "https://sellallmail.com/mailbox"
# Các nút mã của sellallmail xếp theo thứ tự: nút đầu = mã chính của thư mới nhất.
_READ_CODES_JS = r"""() => {
  const out = [];
  for (const btn of document.querySelectorAll('.ect-inbox-code, [data-ect-inbox-code]')) {
    const code = (btn.getAttribute('data-ect-inbox-code') || btn.innerText || '').trim();
    if (/^\d{4,8}$/.test(code)) out.push(code);
  }
  return out;
}"""


def _read_codes(page):
    """Return the mailbox's codes in page order (first = newest/primary), 6-digit first."""
    try:
        codes = [c for c in page.evaluate(_READ_CODES_JS) if c]
    except Exception:
        return []
    # giữ nguyên thứ tự nhưng ưu tiên mã 6 số (mã OTP Microsoft thường 6 số)
    seen, six, other = set(), [], []
    for c in codes:
        if c in seen:
            continue
        seen.add(c)
        (six if len(c) == 6 else other).append(c)
    return six + other


def open_mailbox(port, mailbox_email, move_pid=None):
    """Open a sellallmail window and look up a mailbox. Returns (context_id, target_id).
    move_pid: nếu có, dời cửa sổ của profile đó sang màn hình ảo Hotmail (dùng cho profile Hotmail)."""
    ctx, target = new_window(port, url=MAILBOX_URL)
    if move_pid:
        try:
            move_profile_windows(move_pid)
        except GPMError:
            pass
    api = _playwright_api()
    try:
        with api.sync_playwright() as pw:
            browser = _connect(pw, port)
            page = _find_page(browser, target)
            if page is None:
                return ctx, target
            page.wait_for_load_state("domcontentloaded", timeout=30000)
            time.sleep(1.5)
            page.fill("#user", mailbox_email, timeout=15000)
            time.sleep(0.3)
            page.click("#create", timeout=10000)   # điều hướng / nạp hộp thư
    except api.Error:
        pass
    return ctx, target


def _context_of_target(port, target_id):
    """browserContextId của 1 target (hoặc None)."""
    api = _playwright_api()
    try:
        with api.sync_playwright() as pw:
            cdp = _connect(pw, port).new_browser_cdp_session()
            infos = cdp.send("Target.getTargets")["targetInfos"]
            cid = next((t.get("browserContextId") for t in infos if t["targetId"] == target_id), None)
            cdp.detach()
            return cid
    except api.Error:
        return None


def new_tab_in_context(port, context_id, url):
    """Mở 1 tab mới (url) trong browser context cho trước. Trả về target_id, hoặc None."""
    api = _playwright_api()
    try:
        with api.sync_playwright() as pw:
            cdp = _connect(pw, port).new_browser_cdp_session()
            opts = {"url": url, "newWindow": False}
            if context_id:
                opts["browserContextId"] = context_id
            target = cdp.send("Target.createTarget", opts)["targetId"]
            cdp.detach()
            return target
    except api.Error:
        return None


def open_mailbox_tab(port, login_target_id, mailbox_email):
    """Mở sellallmail thành 1 TAB trong cùng cửa sổ (browser context) của tab mail đó, không đóng.
    Trả về target_id của tab sellallmail."""
    ctxid = _context_of_target(port, login_target_id)
    tab = new_tab_in_context(port, ctxid, MAILBOX_URL)
    if tab is None:
        return None
    api = _playwright_api()
    # điền email + Check Inbox trên tab vừa mở
    try:
        with api.sync_playwright() as pw:
            page = _find_page(_connect(pw, port), tab)
            if page is not None:
                page.wait_for_load_state("domcontentloaded", timeout=30000)
                time.sleep(1.5)
                page.fill("#user", mailbox_email, timeout=15000)
                time.sleep(0.3)
                page.click("#create", timeout=10000)
    except api.Error:
        pass
    return tab


def _mailbox_newest_code(port, target):
    api = _playwright_api()
    try:
        with api.sync_playwright() as pw:
            page = _find_page(_connect(pw, port), target)
            if page is None:
                return None
            codes = _read_codes(page)
            return codes[0] if codes else None
    except api.Error:
        return None


def wait_fresh_code(port, target, baseline, deadline, notify=_noop):
    """Poll the open mailbox until a code newer than baseline shows up. Returns the code or None."""
    api = _playwright_api()
    stable_newest, stable_since = None, time.monotonic()
    while time.monotonic() < deadline:
        try:
            with api.sync_playwright() as pw:
                page = _find_page(_connect(pw, port), target)
                if page is None:
                    return None
                codes = _read_codes(page)
                newest = codes[0] if codes else None
                if baseline is not None:
                    # Đã có mã cũ làm mốc: chỉ nhận mã MỚI khác mốc.
                    if newest and newest != baseline:
                        return newest
                elif newest:
                    # Hộp thư trống lúc đầu: chấp nhận mã đầu tiên khi đã ổn định 8s.
                    if newest != stable_newest:
                        stable_newest, stable_since = newest, time.monotonic()
                    elif time.monotonic() - stable_since > 8:
                        return newest
                try:
                    page.click("#create", timeout=3000)   # ép làm mới
                except api.Error:
                    pass
        except api.Error:
            pass
        time.sleep(4)
    return None


# ---------------------------------------------------------------- đọc OTP Shopee từ hộp thư web
_WEB_ROWS_JS = r"""() => {
  const out = [];
  for (const e of document.querySelectorAll('[role=option]')) {
    const t = ((e.getAttribute('aria-label') || '') + ' ' + (e.innerText || ''))
      .replace(/\s+/g, ' ').trim();
    if (t) out.push(t.slice(0, 400));
  }
  return out;   // thứ tự trên xuống = mới nhất trước
}"""
_SHOPEE_SENDER = re.compile(r"shopee", re.I)


def _extract_shopee_code(text, exclude):
    """Lấy mã 6 số từ văn bản 1 thư; ưu tiên số đứng cạnh từ khoá mã/verification/OTP."""
    for m in re.finditer(r"(?:code|verification|verify|otp|mã|xác\s*(?:minh|thực))\D{0,25}(\d{6})\b",
                         text, re.I):
        if m.group(1) not in exclude:
            return m.group(1)
    for m in re.finditer(r"\b(\d{6})\b", text):
        if m.group(1) not in exclude:
            return m.group(1)
    return None


def _find_page_in_context(browser, context_id, url_substr):
    """Tìm trang có url chứa url_substr, thuộc đúng browser context (nếu biết context_id)."""
    fallback = None
    for ctx in browser.contexts:
        for page in ctx.pages:
            if url_substr not in page.url:
                continue
            if context_id is None:
                return page
            try:
                cs = ctx.new_cdp_session(page)
                cid = cs.send("Target.getTargetInfo")["targetInfo"].get("browserContextId")
                cs.detach()
            except Exception:
                cid = None
            if cid == context_id:
                return page
            fallback = fallback or page
    return fallback


def read_shopee_web_otp(port, context_id, exclude=(), timeout=120, notify=_noop):
    """Đọc OTP email Shopee từ hộp thư Outlook web đã đăng nhập của 1 tài khoản trong profile `port`.

    context_id: browser context của cửa sổ mail đó (lưu khi đăng nhập web). Trả về (code, error).
    Quét danh sách thư, tìm thư Shopee mới nhất, lấy mã 6 số chưa nằm trong exclude; nếu preview
    không có mã thì mở thư để đọc nội dung.
    """
    exclude = {str(c).strip() for c in exclude if str(c).strip()}
    api = _playwright_api()
    deadline = time.monotonic() + timeout
    note_last = [None]
    tried_other = [False]

    def note(msg):
        if msg != note_last[0]:
            note_last[0] = msg
            notify(msg)

    note("Đọc hộp thư web, tìm mã Shopee…")
    while time.monotonic() < deadline:
        try:
            with api.sync_playwright() as pw:
                page = _find_page_in_context(_connect(pw, port), context_id, "outlook.live.com")
                if page is None:
                    return None, "Không thấy cửa sổ hộp thư web của email này (đăng nhập web trước)"
                rows = page.evaluate(_WEB_ROWS_JS)
                for text in rows:                       # mới nhất trước
                    if _SHOPEE_SENDER.search(text):
                        code = _extract_shopee_code(text, exclude)
                        if code:
                            return code, None
                # có thư Shopee nhưng chưa thấy mã trong preview → mở thư đọc nội dung
                opt = page.locator("[role=option]").filter(has_text=re.compile("shopee", re.I)).first
                if opt.count():
                    try:
                        opt.click(timeout=5000)
                        time.sleep(2.5)
                        body = page.inner_text("body", timeout=3000)
                        code = _extract_shopee_code(body, exclude)
                        if code:
                            return code, None
                    except api.Error:
                        pass
                elif not tried_other[0]:                # thử tab "Other / Khác" một lần
                    tried_other[0] = True
                    try:
                        page.get_by_role("tab", name=re.compile(r"other|khác", re.I)).first.click(timeout=3000)
                        time.sleep(2)
                    except api.Error:
                        pass
        except api.Error:
            pass
        time.sleep(4)
    return None, f"Chưa thấy thư OTP Shopee trong hộp thư web sau {timeout}s"


def _in_thread(fn, *args, **kwargs):
    """Run a Playwright helper on its own thread (sync Playwright is one-per-thread)."""
    box = {}

    def run():
        try:
            box["r"] = fn(*args, **kwargs)
        except Exception as error:   # noqa: BLE001 - surfaced to caller
            box["e"] = error
    t = threading.Thread(target=run, daemon=True)
    t.start()
    t.join()
    if "e" in box:
        raise box["e"]
    return box.get("r")


def _fill_code(page, code):
    """Fill a Microsoft OTP screen: 6 single-digit boxes or one combined input."""
    boxes = page.locator("input[id^='codeEntry']")
    n = boxes.count()
    if n >= 2:
        for i, ch in enumerate(code[:n]):
            box = boxes.nth(i)
            box.click(timeout=4000)
            box.fill(ch, timeout=4000)
        return True
    single = page.locator(OTC_INPUT).first
    single.click(timeout=4000)
    single.fill("", timeout=4000)
    single.type(code, delay=80, timeout=15000)
    return True


_ERRORS = re.compile(
    r"(account or password is incorrect|password is incorrect|that microsoft account doesn.t exist|"
    r"account doesn.t exist|has been locked|account is locked|been suspended|"
    r"too many times with an incorrect)", re.I)
_MANUAL = re.compile(
    r"(enter the characters|prove you.re not a robot|solve this puzzle|let.s prove|"
    r"unusual activity|approve sign in|authenticator)", re.I)
# Màn hình nhập mã xác thực (để người dùng tự nhập mã).
OTC_INPUT = ("input[id^='codeEntry'], input[name='otc'], #idTxtBx_SAOTCS_OTC, "
             "input[autocomplete='one-time-code'], input[data-testid='otcEntry'], "
             "input[name='otcEntry'], input[inputmode='numeric'][maxlength]")
_CODE_CTX = re.compile(
    r"(enter (your|the) code|enter the code|enter (your|the) security code|we('ve| have)? sent a code|"
    r"we emailed|check your email for|we sent a code to|a code (was|has been) sent|nhập mã|"
    r"didn.t get (it|the code))", re.I)
# Màn hình xác nhận email xác thực (điền đầy đủ địa chỉ mail xác thực rồi gửi mã).
CONFIRM_INPUT = ("#proof-confirmation-email-input, input[id*='proof-confirmation'], "
                 "input[id*='proofConfirmation'], input[name='ProofConfirmation'], "
                 "#idTxtBx_SAOTCS_ProofConfirmation, input[name='proofConfirmation'], "
                 "input[data-testid='proofConfirmationEntry'], input[type='email']")
_CONFIRM_CTX = re.compile(
    r"(type your (complete|full) email|enter the (complete |full )?email address|confirm your email|"
    r"enter the email address you|to verify (this is|it.s) you.{0,40}email|"
    r"enter (the )?missing|verify your email address)", re.I)
# Màn hình xác minh danh tính / chọn cách nhận mã.
_VERIFY_CTX = re.compile(
    r"(verify your identity|we need to (verify|make sure)|how (would|do) you (like|want) to (get|receive)|"
    r"where (should|do) we send|get a code|we.?ll send a code|help us (keep|protect) your account|"
    r"unusual sign|protect your account)", re.I)


def login(port, target_id, email, password, verify_email="", notify=_noop, timeout=180):
    """Sign one account in on its window. Returns (state, message): state is ok / manual / fail.

    verify_email (cột 3): nếu Microsoft hỏi xác nhận email nhận mã thì tự điền địa chỉ này, gửi mã,
    rồi tự đọc mã OTP từ sellallmail.com và điền vào màn hình nhập mã.
    """
    api = _playwright_api()
    deadline = time.monotonic() + timeout
    typed_email = typed_pw = reloads = confirmed = code_filled = 0
    saw_code = False
    mb_target = baseline = None
    last_note = ""

    def note(msg):
        nonlocal last_note
        if msg != last_note:
            last_note = msg
            notify(msg)

    def ensure_mailbox():
        """Mở sellallmail thành tab trong CÙNG cửa sổ của mail này (không đóng) và ghi mã cũ (baseline)."""
        nonlocal mb_target, baseline
        if mb_target is not None:
            return
        note("Mở sellallmail (tab cùng cửa sổ)…")
        mb_target = _in_thread(open_mailbox_tab, port, target_id, verify_email)
        for _ in range(6):               # chờ hộp thư nạp rồi ghi mã cũ làm mốc
            time.sleep(3)
            baseline = _in_thread(_mailbox_newest_code, port, mb_target)
            if baseline:
                break

    try:
        with api.sync_playwright() as pw:
            browser = _connect(pw, port)
            page = _find_page(browser, target_id)
            if page is None:
                return "fail", "Cửa sổ đã bị đóng"
            if "live.com" not in page.url and "microsoft" not in page.url:
                page.goto(LOGIN_URL, wait_until="domcontentloaded", timeout=60000)
            while time.monotonic() < deadline:
                url = page.url
                if "outlook.live.com/mail" in url and "login" not in url:
                    note("Đã vào hộp thư")
                    return "ok", "Đã đăng nhập"
                title = _title(page)
                body = _body(page)
                low = title.lower()

                if url.startswith("chrome-error://") or re.search(
                        r"(this page isn.t working|HTTP ERROR \d+|this site can.t be reached)", body, re.I):
                    if reloads >= 3:
                        return "fail", "Trang lỗi sau 3 lần tải lại: " + (body.strip().splitlines() or [""])[0][:60]
                    reloads += 1
                    note(f"Trang lỗi, tải lại ({reloads}/3)…")
                    time.sleep(2)
                    page.goto(MAIL_URL, wait_until="domcontentloaded", timeout=60000)
                    time.sleep(3)
                    continue
                if _ERRORS.search(body):
                    m = _ERRORS.search(body).group(0)
                    return "fail", f"Microsoft báo: {m}"
                if _visible(page.locator(PASSWORD_INPUT)):
                    if typed_pw >= 2:
                        return "fail", "Sai mật khẩu hoặc Microsoft không nhận"
                    note("Nhập mật khẩu…")
                    _type_into(page, PASSWORD_INPUT, password)
                    time.sleep(0.4)
                    _click(page, PRIMARY)
                    typed_pw += 1
                    time.sleep(3)
                    continue
                # Màn hình nhập mã: tự đọc OTP từ sellallmail rồi điền (cột 3 có mail xác thực).
                if _visible(page.locator(OTC_INPUT)) or _CODE_CTX.search(body):
                    saw_code = True
                    if not verify_email:
                        note("⚠ Microsoft đã gửi mã — bạn tự nhập mã trong cửa sổ (chưa điền cột 3)")
                        time.sleep(2)
                        continue
                    if code_filled >= 3:
                        note("⚠ Điền mã nhiều lần không qua — bạn tự nhập mã trong cửa sổ")
                        time.sleep(3)
                        continue
                    ensure_mailbox()
                    note("Đọc mã OTP từ sellallmail…")
                    code = _in_thread(wait_fresh_code, port, mb_target, baseline,
                                      min(deadline, time.monotonic() + 100), note)
                    if code:
                        note(f"Điền mã {code}…")
                        try:
                            _fill_code(page, code)
                            time.sleep(0.6)
                            _click(page, PRIMARY)
                        except api.Error:
                            pass
                        code_filled += 1
                        time.sleep(4)
                        continue
                    note("⚠ Chưa đọc được mã — bạn tự nhập mã trong cửa sổ")
                    time.sleep(3)
                    continue
                # Màn hình xác nhận email nhận mã: tự điền mail xác thực (cột 3) rồi gửi mã.
                past_login = typed_pw >= 1
                if _CONFIRM_CTX.search(body) or (
                        past_login and _VERIFY_CTX.search(body)
                        and _visible(page.locator("input[type='email'], input[type='text']"))
                        and not _visible(page.locator(PASSWORD_INPUT))):
                    if not verify_email:
                        note("⚠ Cần email xác thực — nhập trong cửa sổ (chưa điền cột 3)")
                        time.sleep(2)
                        continue
                    if confirmed >= 2:
                        note("⚠ Đã điền email xác thực — chờ màn hình nhập mã")
                        time.sleep(2)
                        continue
                    note("Điền email xác thực…")
                    _type_into(page, CONFIRM_INPUT, verify_email)
                    ensure_mailbox()        # ghi lại mã cũ trước khi gửi mã mới
                    time.sleep(0.4)
                    _click(page, PRIMARY)   # Send code
                    confirmed += 1
                    time.sleep(3)
                    continue
                # Màn hình chọn cách nhận mã: ưu tiên nhận qua email.
                if past_login and _VERIFY_CTX.search(body) and verify_email and \
                        _click_text(page, r"(email.*\*|\*.*@|send.*email|email a code|qua email)"):
                    note("Chọn nhận mã qua email…")
                    time.sleep(2)
                    continue
                if _visible(page.locator(EMAIL_INPUT)) and typed_pw == 0:
                    if typed_email >= 2:
                        return "fail", "Microsoft không nhận email"
                    note("Nhập email…")
                    _type_into(page, EMAIL_INPUT, email)
                    time.sleep(0.4)
                    _click(page, PRIMARY)
                    typed_email += 1
                    time.sleep(3)
                    continue
                if "stay signed in" in low or "duy trì đăng nhập" in low:
                    note("Giữ đăng nhập → Yes")
                    if not _click_yes(page):
                        try:
                            _click(page, PRIMARY)
                        except api.Error:
                            pass
                    time.sleep(3)
                    continue
                # "Get a code" / passkey screens: switch to password.
                if _click_text(page, r"^(use your password|use a password|sử dụng mật khẩu)"):
                    note("Chọn dùng mật khẩu…")
                    time.sleep(2)
                    continue
                if re.search(r"(get a code to sign in|other ways to sign in)", body, re.I) and \
                        _click_text(page, r"^(other ways to sign in|các cách khác)"):
                    time.sleep(2)
                    continue
                if re.search(r"(passkey|security info|break the password|protect your account|"
                             r"keep your account secure|stay protected|let.s secure)", body, re.I) \
                        and not _MANUAL.search(body):
                    if _click_text(page, r"^(skip for now|not now|no thanks|cancel|ask later|"
                                         r"bỏ qua|để sau)$"):
                        note("Bỏ qua lời nhắc bảo mật…")
                        time.sleep(2)
                        continue
                if _MANUAL.search(body):
                    note("⚠ Cần xác minh tay trong cửa sổ")
                    # keep waiting: the user may finish it in the window
                if "outlook.live.com" in url and "/mail" not in url:
                    page.goto(MAIL_URL, wait_until="domcontentloaded", timeout=60000)
                time.sleep(1.5)
            if saw_code:
                return "manual", "Chờ bạn nhập mã xác thực trong cửa sổ"
            if last_note.startswith("⚠"):
                return "manual", last_note.lstrip("⚠ ").strip() or "Cần xác minh tay trong cửa sổ"
            return "fail", f"Quá {timeout}s chưa đăng nhập xong ({_title(page) or page.url[:60]})"
    except api.Error as error:
        msg = str(error).splitlines()[0][:150]
        if "closed" in msg.lower():
            return "fail", "Cửa sổ đã bị đóng"
        return "fail", f"Lỗi trình duyệt: {msg}"
    # Tab sellallmail để nguyên trong cửa sổ của mail (không đóng) theo yêu cầu.


CHANGE_URL = "https://account.live.com/password/change"
NEW_PW_INPUT = "#iPassword, input[name='Password'][aria-label*='New' i], input[aria-label='New password']"
RETYPE_PW_INPUT = "#iRetypePassword, input[name='RetypePassword'], input[aria-label*='Reenter' i]"
SAVE_PW = "#UpdatePasswordAction, input[type='submit'][value*='Save' i], button[type='submit']"
_CHANGE_OK = re.compile(
    r"(you'?ve changed your password|your password (has been|was) changed|"
    r"password (has been|was) (changed|updated)|changed your password successfully|"
    r"mật khẩu.*(đã|được).*(thay đổi|cập nhật))", re.I)
_CHANGE_ERR = re.compile(
    r"(can'?t use (a|your|an) (old |previous )?password|password you'?ve (already )?used|"
    r"choose a (different|stronger)|doesn'?t meet|not strong enough|enter a different password|"
    r"too (weak|short|common)|passwords? (don'?t|do not) match)", re.I)


def change_password(port, context_id, email, old_password, new_password, verify_email="",
                    notify=_noop, timeout=150):
    """Đổi mật khẩu mail trên web, chạy sau khi đã đăng nhập. Mở 1 tab trang đổi mật khẩu trong
    cùng browser context của tài khoản. Nếu Microsoft bắt xác thực lại thì xử lý như lúc đăng nhập
    (mật khẩu cũ + mã từ sellallmail). Trả về (state, message): ok / manual / fail."""
    api = _playwright_api()
    deadline = time.monotonic() + timeout
    typed_pw = confirmed = code_filled = 0
    saved = False
    mb_target = baseline = None
    last_note = ""

    def note(msg):
        nonlocal last_note
        if msg != last_note:
            last_note = msg
            notify(msg)

    def ensure_mailbox(anchor_target):
        nonlocal mb_target, baseline
        if mb_target is not None:
            return
        note("Mở sellallmail (tab cùng cửa sổ)…")
        mb_target = _in_thread(open_mailbox_tab, port, anchor_target, verify_email)
        for _ in range(6):
            time.sleep(3)
            baseline = _in_thread(_mailbox_newest_code, port, mb_target)
            if baseline:
                break

    tab = new_tab_in_context(port, context_id, CHANGE_URL)
    if tab is None:
        return "fail", "Không mở được tab đổi mật khẩu"
    try:
        with api.sync_playwright() as pw:
            browser = _connect(pw, port)
            page = _find_page(browser, tab)
            if page is None:
                return "fail", "Không thấy tab đổi mật khẩu"
            note("Mở trang đổi mật khẩu…")
            while time.monotonic() < deadline:
                url, body = page.url, _body(page)
                low = _title(page).lower()
                if saved and _CHANGE_OK.search(body):
                    return "ok", "Đã đổi mật khẩu"
                if saved and "password/change" not in url and "login.live" not in url \
                        and not _visible(page.locator(NEW_PW_INPUT)):
                    return "ok", "Đã đổi mật khẩu"
                if _CHANGE_ERR.search(body):
                    return "fail", "Microsoft báo: " + _CHANGE_ERR.search(body).group(0)
                # Bị văng ra bước nhập EMAIL = chưa có phiên đăng nhập
                if _visible(page.locator(EMAIL_INPUT)) and not _visible(page.locator(PASSWORD_INPUT)) \
                        and typed_pw == 0 and confirmed == 0:
                    return "fail", "Chưa đăng nhập web — hãy '🌐 Đăng nhập web' trước khi đổi mật khẩu"
                # Form đổi mật khẩu
                if _visible(page.locator(NEW_PW_INPUT)):
                    note("Điền mật khẩu mới…")
                    _type_into(page, NEW_PW_INPUT, new_password)
                    _type_into(page, RETYPE_PW_INPUT, new_password)
                    try:
                        box = page.locator("#iExpire")
                        if box.count() and box.first.is_checked():
                            box.first.uncheck(timeout=2000)
                    except api.Error:
                        pass
                    time.sleep(0.3)
                    _click(page, SAVE_PW)
                    saved = True
                    time.sleep(4)
                    continue
                # Xác thực lại: nhập mật khẩu cũ
                if _visible(page.locator(PASSWORD_INPUT)):
                    if typed_pw >= 2:
                        return "fail", "Microsoft không nhận mật khẩu cũ"
                    note("Xác thực lại: nhập mật khẩu cũ…")
                    _type_into(page, PASSWORD_INPUT, old_password)
                    time.sleep(0.3)
                    _click(page, PRIMARY)
                    typed_pw += 1
                    time.sleep(3)
                    continue
                # Màn hình nhập mã: đọc từ sellallmail rồi điền
                if _visible(page.locator(OTC_INPUT)) or _CODE_CTX.search(body):
                    if not verify_email or code_filled >= 3:
                        note("⚠ Cần nhập mã xác thực trong cửa sổ")
                        time.sleep(3)
                        continue
                    ensure_mailbox(tab)
                    note("Đọc mã OTP từ sellallmail…")
                    code = _in_thread(wait_fresh_code, port, mb_target, baseline,
                                      min(deadline, time.monotonic() + 100), note)
                    if code:
                        note(f"Điền mã {code}…")
                        try:
                            _fill_code(page, code)
                            time.sleep(0.6)
                            _click(page, PRIMARY)
                        except api.Error:
                            pass
                        code_filled += 1
                        time.sleep(4)
                    else:
                        note("⚠ Chưa đọc được mã — bạn tự nhập trong cửa sổ")
                        time.sleep(3)
                    continue
                # Xác nhận email nhận mã
                if _CONFIRM_CTX.search(body) and verify_email and confirmed < 2:
                    note("Điền email xác thực…")
                    _type_into(page, CONFIRM_INPUT, verify_email)
                    ensure_mailbox(tab)
                    time.sleep(0.3)
                    _click(page, PRIMARY)
                    confirmed += 1
                    time.sleep(3)
                    continue
                if "stay signed in" in low or "duy trì đăng nhập" in low:
                    note("Giữ đăng nhập → Yes")
                    if not _click_yes(page):
                        try:
                            _click(page, PRIMARY)
                        except api.Error:
                            pass
                    time.sleep(3)
                    continue
                if _click_text(page, r"^(use your password|use a password|sử dụng mật khẩu)"):
                    time.sleep(2)
                    continue
                time.sleep(1.5)
            if saved:
                return "manual", "Đã bấm Save nhưng chưa xác nhận xong — kiểm tra trong cửa sổ"
            return "fail", f"Quá {timeout}s chưa đổi được mật khẩu ({_title(page) or url[:60]})"
    except api.Error as error:
        msg = str(error).splitlines()[0][:150]
        return "fail", f"Lỗi trình duyệt: {msg}"
