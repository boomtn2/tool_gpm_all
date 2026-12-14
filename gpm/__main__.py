"""Cho phép chạy: python -m gpm list | connect | stop | test-cdp | js"""

import sys

from .cli import main

sys.exit(main())
