"""Đăng Reel và bình luận qua profile GPM đang mở."""

import argparse

import inputs  # giá trị mặc định của app (không thuộc thư viện)
from gpm.browser import get_active_tab_index, switchPageByName, test_cdp
from gpm.client import GPMError
from gpm.gpm_profile import open_four_profiles, list_profile_names, open_profile_by_name
from share_google_link.auto_create_link import (get_share_google_link,wrap_share_google_url)
# Luồng đăng/bình luận nằm trong thư viện gpm.reel_flow; import lại ở đây để code cũ (from main import ...) vẫn chạy.
from gpm.reel_flow import *  # noqa: F401,F403


def _parse_args(parser, argv):
    parser.add_argument("--port", type=int, default=inputs.PROFILE_CDP_PORT, help="Cổng CDP")
    parser.add_argument("--tab", type=int, default=inputs.TAB_INDEX, help="Chỉ số tab từ 0")
    parser.add_argument("--text", help="Ghi đè cả nội dung Reel và bình luận")
    parser.add_argument(
        "--watch-notifications", action="store_true",
        help="Lấy danh sách thông báo shorts ban đầu rồi reload để đợi thông báo mới.",
    )
    parser.add_argument(
        "--test-four-profiles", nargs="*", metavar="TÊN",
        help="Mở bốn profile theo tên. Bỏ tên để lấy bốn profile đầu tiên.",
    )
    args = parser.parse_args(argv)

    if args.test_four_profiles is not None and len(args.test_four_profiles) not in (0, 4):
        parser.error("--test-four-profiles nhận đúng bốn tên hoặc bỏ trống.")
    if not 1 <= args.port <= 65535:
        parser.error("--port phải nằm trong khoảng 1–65535.")
    if args.tab is not None and args.tab < 0:
        parser.error("--tab phải từ 0 trở lên.")
    if args.text == "":
        parser.error("--text phải có nội dung.")
    return args


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    args = _parse_args(parser, argv)

    try:
        if args.watch_notifications:
            tab_index = args.tab if args.tab is not None else get_active_tab_index(port=args.port)
            watch_notifications(port=args.port, tab_index=tab_index)
            return 0

        # names =  list_profile_names()[:4]
        # print("Danh sách profile đã chọn:", flush=True)
        # for index, name in enumerate(names, start=1):
        #     print(f"  {index}. {name}", flush=True)
        # if len(names) < 4:
        #     raise GPMError(f"Cần ít nhất bốn profile để chạy thử. GPM hiện có {len(names)}.")
        # for name, port in open_four_profiles(names).items():
        #     print(f"{name} — CDP {port}")
        # return 0

        test_cdp(args.port)
        tab_index = args.tab if args.tab is not None else get_active_tab_index(port=args.port)
        switchPageByName(inputs.PAGE_NAME, port=args.port, tab_index=tab_index)
        video_text = inputs.VIDEO_TEXT if args.text is None else args.text
        comment_text = inputs.COMMENT_TEXT if args.text is None else args.text
        reel_url = publish_and_comment(
            inputs.VIDEO_PATH, video_text, comment_text, inputs.PAGE_ID, port=args.port, tab_index=tab_index,
        )
        print(f"Đã bình luận vào Reel mới: {reel_url}")
    except GPMError as error:
        parser.exit(1, f"{error}\n")

    # print(f"Đã chạy xong bước chuyển Page trong tab {tab_index}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
