"""Chạy thử nhập văn bản vào profile GPM đang mở."""

import argparse

from gpm.browser import insert_lexical_text
from gpm.client import GPMError
from inputs import PROFILE_CDP_PORT


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=PROFILE_CDP_PORT)
    parser.add_argument("--tab", type=int, required=True)
    parser.add_argument("--text", required=True)
    args = parser.parse_args()
    try:
        insert_lexical_text(args.text, port=args.port, tab_index=args.tab)
    except GPMError as error:
        parser.exit(1, f"{error}\n")
    print(f"Đã chèn văn bản vào tab {args.tab} qua cổng CDP {args.port}.")


if __name__ == "__main__":
    main()
