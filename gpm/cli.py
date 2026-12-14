"""Liệt kê, kết nối và đóng profile GPMLogin qua Local API v1."""

import argparse
import json
import sys
from pathlib import Path

from .browser import connect_profiles, evaluate_js, test_cdp
from .client import GPMClient, GPMError
from .setting import DEFAULT_CDP_PORT as PROFILE_CDP_PORT, GPM_API_PORT


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--port", type=int, default=GPM_API_PORT, help="Cổng Local API (mặc định: %(default)s)"
    )
    commands = parser.add_subparsers(dest="command", required=True)
    list_command = commands.add_parser("list", help="Liệt kê profile")
    list_command.add_argument("--search", default="", help="Tìm theo tên profile")
    connect_command = commands.add_parser("connect", help="Kết nối profile Chromium")
    connect_command.add_argument("profile_ids", nargs="+")
    cdp_command = commands.add_parser("test-cdp", help="Kiểm tra endpoint CDP của profile đang chạy")
    cdp_command.add_argument(
        "cdp_port", nargs="?", type=int, default=PROFILE_CDP_PORT,
        help="Cổng CDP của profile (mặc định: %(default)s)",
    )
    stop_command = commands.add_parser("stop", help="Đóng một profile")
    stop_command.add_argument("profile_id")
    js_command = commands.add_parser("js", help="Chạy JavaScript trong tab của profile")
    source = js_command.add_mutually_exclusive_group(required=True)
    source.add_argument("--code", help="Biểu thức hoặc hàm JavaScript")
    source.add_argument("--file", type=Path, help="File JavaScript UTF-8")
    js_command.add_argument("--cdp-port", type=int, default=PROFILE_CDP_PORT)
    js_command.add_argument("--tab", type=int, default=0, help="Chỉ số tab bắt đầu từ 0")
    js_command.add_argument("--arg", default="null", help="Đối số JSON truyền vào hàm JavaScript")
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("--port phải nằm trong khoảng 1–65535.")
    if args.command in ("test-cdp", "js") and not 1 <= args.cdp_port <= 65535:
        parser.error("Cổng CDP phải nằm trong khoảng 1–65535.")

    client = GPMClient(args.port)
    try:
        if args.command == "list":
            for profile in client.list_profiles(args.search):
                print(f"{profile['id']}\t{profile['name']}")
        elif args.command == "connect":
            return connect_profiles(client, args.profile_ids)
        elif args.command == "test-cdp":
            test_cdp(args.cdp_port)
        elif args.command == "js":
            try:
                code = args.file.read_text(encoding="utf-8-sig") if args.file else args.code
                argument = json.loads(args.arg)
            except (OSError, ValueError) as error:
                raise GPMError(f"Không đọc được mã JavaScript hoặc đối số JSON: {error}") from error
            result = evaluate_js(code, port=args.cdp_port, tab_index=args.tab, argument=argument)
            print(json.dumps(result, ensure_ascii=False))
        else:
            client.stop_profile(args.profile_id)
            print(f"Đã đóng profile {args.profile_id}.")
    except GPMError as error:
        print(error, file=sys.stderr)
        return 1
    return 0
