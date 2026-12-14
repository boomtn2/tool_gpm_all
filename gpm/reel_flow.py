"""Luồng đăng Reel và bình luận trên Facebook qua profile GPM (thư viện, không có giao diện).

Hàm chính:
    connect_profile(profile_id)                      -> (cổng CDP, chỉ số tab)
    run_job(job, port=..., tab_index=..., should_stop=None)  -> URL bài đã bình luận
    publish_and_comment(video, caption, comment, page_id, port=..., tab_index=...)
    publish_reel / wait_new_page_reel / comment_on_url / reel_matches_text ...

Mọi hàm in tiến độ bằng print() và báo lỗi bằng GPMError.
"""

import re
import time

from . import config
from .browser import (
    LEXICAL_XPATH,
    REPLACE_VIDEO_XPATH,
    VIDEO_INPUT,
    checkPathExists,
    click_comment_submit,
    evaluate_js,
    get_active_tab_index,
    get_latest_page_reel,
    get_shorts_notifications,
    insert_lexical_text,
    open_url,
    scanReel,
    switchPageByName,
    test_cdp,
    step_pause,
    upload_video,
    wait_for_any,
    wait_upload_complete,
)
from .client import GPMError
from .gpm_profile import open_profile


def _wait_gone(xpath, timeout, *, port, tab_index):
    """Đợi phần tử biến mất (ví dụ hộp soạn Reel đóng lại sau khi bấm Đăng). Trả về True nếu đã biến mất."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not checkPathExists(xpath, port=port, tab_index=tab_index):
            return True
        time.sleep(1)
    return False


def publish_reel(video_path, text, *, port, tab_index, before_post=None):
    """Đăng video qua một trong hai giao diện tạo Reel, mỗi bước đợi giao diện sẵn sàng.

    before_post(): gọi ngay trước khi bấm nút 'Đăng' (để ghi lại "sắp đăng" phòng mất điện).
    """
    tab = {"port": port, "tab_index": tab_index}
    open_url(config.REEL_CREATE_URL, **tab)
    wait_for_any(VIDEO_INPUT, timeout=config.UI_READY_TIMEOUT_SECONDS, check_visible=False,
                 description="ô chọn video trên trang tạo Reel", **tab)
    step_pause("trước khi chọn video")
    upload_video(video_path, **tab)
    print("Đã chọn video, đợi giao diện soạn Reel hiện ra...")

    layout = wait_for_any([LEXICAL_XPATH, REPLACE_VIDEO_XPATH], timeout=config.UPLOAD_UI_TIMEOUT_SECONDS,
                          description="ô mô tả Reel hoặc nút 'Thay video'", **tab)
    step_pause("sau khi giao diện soạn Reel hiện ra")

    if layout == 0:
        print("Giao diện soạn Reel: có ô mô tả ngay.")
        insert_lexical_text(text, xpath=LEXICAL_XPATH, **tab)
        wait_upload_complete(**tab)
        step_pause("trước khi bấm 'Tiếp'")
        click_comment_submit(xpath=config.NEXT_LABEL_XPATH, wait_seconds=config.BUTTON_WAIT_SECONDS, **tab)
        wait_for_any(config.POST_LABEL_XPATH, timeout=config.UI_READY_TIMEOUT_SECONDS,
                     description="màn hình có nút 'Đăng'", **tab)
        step_pause("trước khi bấm 'Đăng'")
        if before_post:
            before_post()
        click_comment_submit(xpath=config.POST_LABEL_XPATH, wait_seconds=config.BUTTON_WAIT_SECONDS, **tab)
        post_xpath = config.POST_LABEL_XPATH
    else:
        print("Giao diện soạn Reel: qua các bước 'Tiếp'.")
        click_comment_submit(xpath=config.NEXT_BUTTON_XPATH, wait_seconds=config.BUTTON_WAIT_SECONDS, **tab)
        step_pause("trước khi bấm 'Tiếp' lần 2")
        click_comment_submit(xpath=config.NEXT_BUTTON_XPATH, wait_seconds=config.BUTTON_WAIT_SECONDS, **tab)
        wait_for_any(LEXICAL_XPATH, timeout=config.UI_READY_TIMEOUT_SECONDS, description="ô mô tả Reel", **tab)
        step_pause("trước khi nhập mô tả")
        insert_lexical_text(text, xpath=LEXICAL_XPATH, **tab)
        step_pause("trước khi bấm 'Đăng'")
        if before_post:
            before_post()
        click_comment_submit(xpath=config.POST_BUTTON_XPATH, wait_seconds=config.BUTTON_WAIT_SECONDS, **tab)
        post_xpath = config.POST_BUTTON_XPATH

    if _wait_gone(post_xpath, config.UI_READY_TIMEOUT_SECONDS, **tab):
        print("Hộp soạn Reel đã đóng: Facebook đã nhận bài.")
    else:
        raise GPMError(f"Sau {config.UI_READY_TIMEOUT_SECONDS}s nút 'Đăng' vẫn còn: có thể bài chưa được gửi.")


def comment_on_profile_reel(text, *, port, tab_index):
    """Tìm Reel đầu tiên trên trang cá nhân và gửi bình luận."""
    tab = {"port": port, "tab_index": tab_index}
    open_url(config.PROFILE_URL, **tab)
    reel = scanReel(**tab)
    reel_url = reel.get("url") if reel else None
    if not reel_url:
        raise GPMError("Không tìm thấy URL Reel trên trang cá nhân.")

    print(f"Đã tìm thấy Reel: {reel_url}")
    open_url(reel_url, ready_selector=f"xpath={LEXICAL_XPATH} >> visible=true", **tab)
    insert_lexical_text(text, **tab)
    step_pause("trước khi gửi bình luận")
    click_comment_submit(**tab)


def load_shorts_notifications(*, port, tab_index):
    """Mở (hoặc reload) trang thông báo, đợi danh sách hiện xong rồi trả về các thông báo shorts."""
    tab = {"port": port, "tab_index": tab_index}
    open_url(config.NOTIFICATIONS_URL, **tab)
    try:
        wait_for_any('a[href*="notif_id="]', timeout=config.UI_READY_TIMEOUT_SECONDS, check_visible=False,
                     description="danh sách thông báo", **tab)
    except GPMError as error:
        print(f"{error} → coi như chưa có thông báo nào.")
        return []
    # Danh sách hiện dần: đọc lại tới khi số thông báo shorts đứng yên trong 1,5s.
    notifications = get_shorts_notifications(**tab)
    stable_since = time.monotonic()
    while time.monotonic() - stable_since < 1.5:
        time.sleep(0.5)
        current = get_shorts_notifications(**tab)
        if len(current) != len(notifications):
            notifications, stable_since = current, time.monotonic()
    return notifications


def get_initial_notification_ids(*, port, tab_index):
    """Lấy tập notif_id đang có trên trang thông báo lúc bắt đầu."""
    notifications = load_shorts_notifications(port=port, tab_index=tab_index)
    print(f"Có {len(notifications)} thông báo shorts ban đầu.")
    return {n["notif_id"] for n in notifications if n.get("notif_id")}


def wait_new_notifications(known_ids, *, port, tab_index,
                           interval=None, timeout=None, should_stop=None):
    """Reload trang thông báo theo chu kỳ cho tới khi có notif_id chưa nằm trong known_ids.

    Trả về danh sách thông báo mới và thêm id của chúng vào known_ids.
    Ném GPMError nếu quá timeout giây (mặc định config.NOTIFICATION_WAIT_TIMEOUT_SECONDS)
    hoặc khi should_stop() trả về True.
    """
    interval = config.NOTIFICATION_POLL_SECONDS if interval is None else interval
    timeout = config.NOTIFICATION_WAIT_TIMEOUT_SECONDS if timeout is None else timeout
    start = time.monotonic()
    deadline = None if timeout is None else start + timeout
    attempt = 0
    while True:
        attempt += 1
        notifications = load_shorts_notifications(port=port, tab_index=tab_index)
        new = [n for n in notifications if n.get("notif_id") and n["notif_id"] not in known_ids]
        if new:
            known_ids.update(n["notif_id"] for n in new)
            return new
        if deadline is not None and time.monotonic() + interval > deadline:
            raise GPMError(f"Không có thông báo mới sau {timeout / 60:g} phút.")
        elapsed = int(time.monotonic() - start)
        print(f"Lần {attempt}: chưa có thông báo mới ({len(notifications)} thông báo, "
              f"đã đợi {elapsed // 60}p{elapsed % 60:02d}s), reload sau {interval}s.", flush=True)
        for _ in range(int(interval * 2)):
            if should_stop and should_stop():
                raise GPMError("Đã dừng chờ thông báo theo yêu cầu.")
            time.sleep(0.5)


def watch_notifications(*, port, tab_index):
    """Lấy danh sách notif_id ban đầu rồi lặp reload, in ra mỗi thông báo mới."""
    known_ids = get_initial_notification_ids(port=port, tab_index=tab_index)
    while True:
        for n in wait_new_notifications(known_ids, port=port, tab_index=tab_index):
            print(f"Thông báo mới {n['notif_id']}: {n['text']} | post {n['postId']} | {n['time']}", flush=True)


def comment_on_notified_reel(notification, text, *, port, tab_index):
    """Mở bài Reel trong thông báo (ownerId/postId) và gửi bình luận."""
    post_url = f"https://www.facebook.com/{notification['ownerId']}/posts/{notification['postId']}/"
    return comment_on_url(post_url, text, port=port, tab_index=tab_index)


def comment_on_url(post_url, text, *, port, tab_index):
    """Mở một bài/Reel theo URL và gửi bình luận, đợi tới khi ô bình luận trống lại."""
    reel_url = open_url(
        post_url, ready_selector=f"xpath={LEXICAL_XPATH} >> visible=true",
        port=port, tab_index=tab_index,
    )
    print(f"Đã mở bài: {reel_url}")
    insert_lexical_text(text, port=port, tab_index=tab_index)
    step_pause("trước khi gửi bình luận")
    click_comment_submit(port=port, tab_index=tab_index, wait_seconds=config.UI_READY_TIMEOUT_SECONDS)

    # Facebook xoá chữ trong ô bình luận khi đã gửi xong: dùng làm xác nhận.
    confirm_seconds = config.UI_READY_TIMEOUT_SECONDS
    deadline = time.monotonic() + confirm_seconds
    while time.monotonic() < deadline:
        remaining = evaluate_js(
            """(xpath) => { const el = document.evaluate(xpath, document, null,
                XPathResult.FIRST_ORDERED_NODE_TYPE, null).singleNodeValue;
                return el ? el.innerText.trim() : ''; }""",
            port=port, tab_index=tab_index, argument=LEXICAL_XPATH,
        )
        if text.strip() not in (remaining or ""):
            print("Ô bình luận đã trống: bình luận đã được gửi.")
            return reel_url
        time.sleep(1)
    raise GPMError(f"Sau {confirm_seconds}s chữ vẫn còn trong ô bình luận: bình luận có thể chưa được gửi.")


# Hashtag kiểu #VenturaCounty, #CaliforniaStorm (chữ có dấu cũng tính); không đụng tới "C#" hay "số #1"
# vì phía trước # phải là đầu dòng hoặc khoảng trắng.
_HASHTAG_RE = re.compile(r"(?<!\S)#(?=\w*[^\W\d_])\w+")  # phải có ít nhất 1 chữ cái: "#1" không phải tag


def _strip_hashtags(text):
    """Bỏ hashtag: trên trang Page Facebook không hiển thị chúng trong nội dung bài."""
    return _HASHTAG_RE.sub("", text or "")


# Link trong nội dung: Facebook hiển thị khác bản gốc (rút gọn "abc.com/xyz…", bỏ https://,
# đổi qua l.facebook.com...), nên bỏ hẳn link trước khi so.
_URL_RE = re.compile(
    r"(?:https?://|www\.)\S+"
    r"|(?<![\w@.])[\w-]+(?:\.[\w-]+)*\.(?:com|net|org|info|news|io|co|us|uk|vn|gov|edu|me|ly|gl|tv"
    r"|app|link|site|blog|online|live|press|media)\b(?:/\S*)?",
    re.IGNORECASE,
)
# Ký tự thừa ở cuối sau khi bỏ link / bị Facebook cắt ("Xem thêm", "…").
_TRAILING_JUNK = " \t.,:;|-–—…>»→👉👇⬇️"

# So khớp theo đoạn đầu: lấy tối đa TITLE_PREFIX_CHARS ký tự đầu; đoạn ngắn hơn chỉ được tính
# khi còn ít nhất TITLE_PREFIX_MIN_CHARS ký tự (tránh khớp nhầm title quá ngắn).
TITLE_PREFIX_CHARS = 40
TITLE_PREFIX_MIN_CHARS = 15


def _strip_links(text):
    return _URL_RE.sub(" ", _strip_hashtags(text))


def _normalize(text):
    return " ".join(_strip_links(text).split()).casefold().strip(_TRAILING_JUNK)


def _first_line(text):
    """Dòng đầu tiên còn chữ sau khi bỏ hashtag và link (dòng chỉ có hashtag/link bị bỏ qua)."""
    return next((line.strip() for line in _strip_links(text).splitlines()
                 if line.strip(_TRAILING_JUNK)), "")


def _prefix_matches(a, b):
    """Hai chuỗi đã normalize trùng nhau ở đoạn đầu (TITLE_PREFIX_CHARS ký tự)."""
    a, b = a[:TITLE_PREFIX_CHARS].strip(_TRAILING_JUNK), b[:TITLE_PREFIX_CHARS].strip(_TRAILING_JUNK)
    if not a or not b:
        return False
    short, long_ = sorted((a, b), key=len)
    return len(short) >= TITLE_PREFIX_MIN_CHARS and long_.startswith(short)


def reel_matches_text(reel, video_text):
    """So khớp Reel với nội dung đã đăng, bỏ qua hashtag, link, hoa/thường và khoảng trắng thừa:
    dòng đầu (title) trùng nhau, toàn bộ nội dung trùng nhau, hoặc đoạn đầu title trùng nhau."""
    if not reel:
        return False
    expected_title = _normalize(_first_line(video_text))
    if not expected_title:
        return False  # mô tả chỉ toàn hashtag/link: không có gì để so
    page_title = _normalize(_first_line(reel.get("fullText") or reel.get("title")))
    raw_title = _normalize(reel.get("title"))
    return (page_title == expected_title
            or raw_title == expected_title
            or _normalize(reel.get("fullText")) == _normalize(video_text)
            or _prefix_matches(page_title, expected_title)
            or _prefix_matches(raw_title, expected_title))


def get_initial_page_reel_id(page_id, *, port, tab_index):
    """Lấy videoId của Reel đang đứng đầu trang Page trước khi đăng (để không nhận nhầm bài cũ)."""
    reel = get_latest_page_reel(page_id, port=port, tab_index=tab_index)
    if reel:
        print(f"Reel đầu trang ban đầu: {reel['reelUrl']} | {reel['title']!r}", flush=True)
        return reel.get("videoId")
    print("Trang Page chưa có Reel nào.", flush=True)
    return None


def wait_new_page_reel(page_id, video_text, *, port, tab_index, old_video_id=None,
                       interval=None, timeout=None, should_stop=None):
    """Cứ mỗi interval giây mở trang Page, đọc Reel đầu tiên và so nội dung với video_text.

    Trả về Reel khi khớp nội dung và khác Reel ban đầu (old_video_id).
    Mặc định interval/timeout lấy từ config (PAGE_REEL_POLL_SECONDS, PAGE_REEL_WAIT_TIMEOUT_SECONDS).
    Ném GPMError khi quá timeout hoặc should_stop() trả về True.
    """
    interval = config.PAGE_REEL_POLL_SECONDS if interval is None else interval
    timeout = config.PAGE_REEL_WAIT_TIMEOUT_SECONDS if timeout is None else timeout
    start = time.monotonic()
    deadline = None if timeout is None else start + timeout
    attempt = 0
    while True:
        attempt += 1
        reel = get_latest_page_reel(page_id, port=port, tab_index=tab_index)
        if reel:
            print(f"Lần {attempt}: Reel đầu trang {reel['reelUrl']} | title {reel['title']!r}", flush=True)
            if reel.get("videoId") == old_video_id:
                print("  → vẫn là Reel cũ trước khi đăng.", flush=True)
            elif reel_matches_text(reel, video_text):
                print("  → nội dung khớp: đây là Reel vừa đăng.", flush=True)
                return reel
            else:
                print(f"  → nội dung không khớp với {_first_line(video_text)!r}.", flush=True)
        else:
            print(f"Lần {attempt}: chưa thấy Reel nào trên trang Page.", flush=True)

        if deadline is not None and time.monotonic() + interval > deadline:
            raise GPMError(f"Không thấy Reel mới khớp nội dung sau {timeout / 60:g} phút.")
        print(f"Quét lại sau {interval}s.", flush=True)
        for _ in range(int(interval * 2)):
            if should_stop and should_stop():
                raise GPMError("Đã dừng chờ Reel mới theo yêu cầu.")
            time.sleep(0.5)


def comment_on_page_reel(reel, text, page_id, *, port, tab_index):
    """Bình luận vào Reel tìm được: dùng link bài theo postId nếu có, không thì link /reel/."""
    if reel.get("postId"):
        url = f"https://www.facebook.com/{page_id}/posts/{reel['postId']}/"
    else:
        url = reel["reelUrl"]
    return comment_on_url(url, text, port=port, tab_index=tab_index)


def _check_stop(should_stop):
    if should_stop and should_stop():
        raise GPMError("Đã dừng theo yêu cầu.")


def _sleep(seconds, should_stop=None):
    """Ngủ seconds giây, kiểm tra should_stop mỗi 0,5s."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        _check_stop(should_stop)
        time.sleep(min(0.5, max(0.0, deadline - time.monotonic())))


# Giai đoạn của một công việc, lưu lại để chạy tiếp sau khi máy tắt đột ngột mà không đăng trùng.
STAGE_NEW = ""            # chưa đăng gì
STAGE_POSTING = "posting"  # đã tới lúc bấm 'Đăng' (có thể đã lên Facebook) → không đăng lại
STAGE_POSTED = "posted"    # Facebook đã nhận bài
STAGE_FOUND = "found"      # đã tìm thấy Reel trên trang Page
STAGE_DONE = "done"        # đã bình luận xong

STAGE_LABELS = {
    STAGE_NEW: "chưa đăng",
    STAGE_POSTING: "đã bấm Đăng (chưa xác nhận)",
    STAGE_POSTED: "đã đăng, chưa tìm thấy Reel",
    STAGE_FOUND: "đã thấy Reel, chưa bình luận",
    STAGE_DONE: "đã bình luận",
}


def publish_and_comment(video_path, video_text, comment_text, page_id, *, port, tab_index, should_stop=None,
                        progress=None, on_progress=None):
    """Lấy Reel đầu trang ban đầu → đăng Reel → đợi → quét trang Page tới khi thấy Reel mới có nội dung
    khớp → bình luận vào Reel đó.

    progress: dict tiến độ lần chạy trước (stage, old_video_id, reel, url, posted_at). Truyền vào để
    chạy tiếp từ giai đoạn đã xong (không đăng lại nếu đã bấm Đăng). on_progress(progress) được gọi
    mỗi khi sang giai đoạn mới: hãy lưu nó xuống đĩa ngay.
    """
    progress = dict(progress or {})

    def save(**changes):
        progress.update(changes, updated_at=time.strftime("%Y-%m-%d %H:%M:%S"))
        if on_progress:
            on_progress(dict(progress))

    stage = progress.get("stage", STAGE_NEW)
    if stage == STAGE_DONE:
        print("Công việc đã xong từ lần chạy trước, bỏ qua.", flush=True)
        return progress.get("url")
    if stage != STAGE_NEW:
        print(f"Chạy tiếp từ giai đoạn: {STAGE_LABELS.get(stage, stage)}.", flush=True)

    if stage == STAGE_NEW:
        save(stage=STAGE_NEW, old_video_id=get_initial_page_reel_id(page_id, port=port, tab_index=tab_index))
        _check_stop(should_stop)
        publish_reel(video_path, video_text, port=port, tab_index=tab_index,
                     before_post=lambda: save(stage=STAGE_POSTING))
        save(stage=STAGE_POSTED, posted_at=time.time())
        stage = STAGE_POSTED
        print(f"Đã bấm đăng Reel, đợi {config.REEL_PUBLISH_DELAY_SECONDS}s rồi mới quét trang Page...", flush=True)
        _sleep(config.REEL_PUBLISH_DELAY_SECONDS, should_stop)
    elif stage == STAGE_POSTING:
        print("Lần trước đã bấm 'Đăng' nhưng chưa xác nhận được: không đăng lại, đi tìm Reel trên trang Page. "
              "Nếu không thấy, hãy kiểm tra Page rồi chọn 'Làm lại từ đầu'.", flush=True)

    if stage in (STAGE_POSTING, STAGE_POSTED):
        reel = wait_new_page_reel(page_id, video_text, port=port, tab_index=tab_index,
                                  old_video_id=progress.get("old_video_id"), should_stop=should_stop)
        save(stage=STAGE_FOUND, reel=reel)
        stage = STAGE_FOUND

    _check_stop(should_stop)
    url = comment_on_page_reel(progress["reel"], comment_text, page_id, port=port, tab_index=tab_index)
    save(stage=STAGE_DONE, url=url)
    return url


def connect_profile(profile_id):
    """Mở profile GPM (hoặc dùng cửa sổ đang mở) và trả về (cổng CDP, chỉ số tab)."""
    port = open_profile(profile_id)
    test_cdp(port)
    try:
        tab_index = get_active_tab_index(port=port)
    except GPMError as error:
        print(f"{error} → dùng tab 0.", flush=True)
        tab_index = 0
    return port, tab_index


def run_job(job, *, port, tab_index, should_stop=None, on_progress=None):
    """Chạy trọn một công việc trên profile đã mở: chuyển Page → đăng Reel → tìm Reel mới → bình luận.

    job: dict có page_name, page_id, video, caption, comment; tuỳ chọn job["progress"] (tiến độ đã lưu)
    để chạy tiếp sau sự cố. on_progress(progress) được gọi mỗi khi sang giai đoạn mới.
    """
    if (job.get("progress") or {}).get("stage") == STAGE_DONE:
        print("Công việc đã xong từ lần chạy trước, bỏ qua.", flush=True)
        return job["progress"].get("url")
    open_url("https://www.facebook.com/", port=port, tab_index=tab_index)
    _check_stop(should_stop)
    switchPageByName(job["page_name"], port=port, tab_index=tab_index)
    _check_stop(should_stop)
    return publish_and_comment(job["video"], job["caption"], job["comment"], job["page_id"],
                               port=port, tab_index=tab_index, should_stop=should_stop,
                               progress=job.get("progress"), on_progress=on_progress)
