"""Tự thêm tài khoản Hotmail/Outlook vào ứng dụng Outlook mới trên Windows (olk.exe).

Luồng (do outlook_login.ps1 làm): Settings > Accounts > Add account -> nhập email -> Continue ->
chờ "Adding account..." -> cửa sổ đăng nhập Microsoft: nếu hỏi "Verify your email" thì chọn
"Use your password instead" -> nhập mật khẩu -> Sign in -> Done.

Dùng:  python outlook_login.py accounts.txt
       mỗi dòng: email|mật khẩu   hoặc   email<TAB>mật khẩu   (dòng trống / bắt đầu bằng # bỏ qua)
Trong lúc chạy đừng dùng chuột/bàn phím: cửa sổ đăng nhập Microsoft phải được bấm và gõ trực tiếp.
"""

import json
import os
import re
import subprocess
import sys
from pathlib import Path

SCRIPT_NAME = "outlook_login.ps1"


def _script_path():
    # Khi đóng gói PyInstaller, file .ps1 nằm trong thư mục giải nén tạm (sys._MEIPASS).
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
    return base / SCRIPT_NAME


def parse_accounts(text):
    """Đọc danh sách tài khoản, mỗi dòng trả về (email, mật khẩu, mail_xác_thực).

    Cột 1 = email, cột 2 = mật khẩu, cột 3 (nếu có) = email xác thực (nơi Microsoft gửi mã).
    Nhận 'email|pass|verify', 'email<TAB>pass<TAB>verify' (copy từ Google Sheets), ';' ',' hoặc
    khoảng trắng ngăn cách. Mail xác thực có thể bỏ trống.
    """
    accounts = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        sep = "\t" if "\t" in line else "|" if "|" in line else None
        if sep:                     # cột 1 = email, cột 2 = mật khẩu, cột 3 = mail xác thực
            parts = [p.strip() for p in line.split(sep) if p.strip()][:3]
        else:
            parts = [p.strip() for p in re.split(r"[|;,]|\s+", line) if p.strip()][:3]
        if len(parts) < 2 or "@" not in parts[0] or not parts[1]:
            raise ValueError(f"Dòng không đúng dạng email  mật khẩu  [mail xác thực]: {line}")
        verify = parts[2] if len(parts) >= 3 and "@" in parts[2] else ""
        accounts.append((parts[0], parts[1], verify))
    return accounts


# Câu báo của script (tiếng Anh) -> tiếng Việt cho giao diện.
_STATUS_VI = (
    ("Opening Outlook", "Đang mở Outlook"),
    ("Opening Settings > Accounts", "Mở Settings > Accounts > Add account"),
    ("Continue clicked, adding account", "Đã bấm Continue, Outlook đang thêm tài khoản…"),
    ("Verify email page", "Microsoft hỏi xác minh email: chọn 'Use your password instead'"),
    ("Entering password", "Đang nhập mật khẩu"),
    ("Stay signed in", "Stay signed in: chọn Yes"),
    ("NEED USER: ", "⚠ Cần bạn xử lý trong cửa sổ Microsoft: "),
)
_RESULT_VI = (
    (r"already been added", "Tài khoản đã có sẵn trong Outlook"),
    (r"^timed out", "Quá thời gian chờ, kiểm tra cửa sổ Outlook / Microsoft"),
    (r"^Microsoft: .*incorrect", "Sai mật khẩu"),
    (r"^Microsoft: .*(doesn't exist|does not exist)", "Tài khoản Microsoft không tồn tại"),
    (r"^Microsoft: .*(locked|blocked|suspended)", "Tài khoản bị khoá / chặn"),
    (r"^Outlook says the sign-in did not finish", "Outlook báo chưa đăng nhập xong"),
    (r"^Outlook did not open", "Không mở được Outlook"),
)


def _vi_status(text):
    for prefix, vi in _STATUS_VI:
        if text.startswith(prefix):
            return vi + text[len(prefix):] if prefix.endswith(": ") else vi
    return text


def _vi_result(text):
    for pattern, vi in _RESULT_VI:
        if re.search(pattern, text, re.I):
            return vi
    return text


def login(email, password, notify=print, timeout=180):
    """Thêm 1 tài khoản vào Outlook. Trả (ok, thông báo). notify(text) nhận các bước đang làm."""
    env = dict(os.environ, OLK_PASSWORD=password)   # mật khẩu qua biến môi trường, không lộ trên dòng lệnh
    cmd = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(_script_path()),
           "-Email", email, "-TimeoutSec", str(timeout)]
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    proc = subprocess.Popen(cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            text=True, encoding="utf-8", errors="replace", creationflags=flags)
    result = None
    for line in proc.stdout:
        line = line.strip()
        if line.startswith("STATUS: "):
            notify(_vi_status(line[8:]))
        elif line.startswith("RESULT: "):
            result = line[8:]
        elif line:
            notify(line)
    proc.wait()
    if result and result.startswith("OK"):
        return True, "Đăng nhập thành công"
    reason = (result[5:] if result and result.startswith("FAIL ") else result) or f"script exit {proc.returncode}"
    if re.search(r"already been added", reason, re.I):
        return True, "Đã có sẵn trong Outlook"
    return False, _vi_result(reason)


OTP_SCRIPT_NAME = "outlook_otp.ps1"


def read_shopee_otps(wants, timeout=30, notify=print):
    """Đọc mã OTP Shopee cho NHIỀU email một lượt từ hộp thư chung "Tất cả tài khoản" của Outlook mới.
    wants: [{"email", "since" (phút trong ngày, -1 = không lọc), "exclude": [mã đã dùng]}].
    Mỗi thư OTP được mở ra để đọc dòng "Tới:" -> gán mã cho đúng email nhận.
    Trả (dict email_thường -> mã, lỗi_hoặc_None)."""
    script = _script_path().with_name(OTP_SCRIPT_NAME)
    env = dict(os.environ, OLK_WANT=json.dumps([{"email": w["email"], "since": int(w.get("since", -1)),
                                                  "exclude": list(w.get("exclude", []))} for w in wants]))
    cmd = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script),
           "-TimeoutSec", str(int(timeout))]
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    proc = subprocess.Popen(cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                            encoding="utf-8", errors="replace", creationflags=flags)
    codes, reason = {}, None
    for line in proc.stdout:
        line = line.strip()
        if line.startswith("OTP: "):
            parts = line[5:].split()
            if len(parts) == 2:
                codes[parts[0].lower()] = parts[1]
        elif line.startswith("RESULT: FAIL "):
            reason = line[13:]
        elif line.startswith("STATUS: ") or line.startswith("RESULT: "):
            pass
        elif line:
            notify(line)
    proc.wait()
    if codes or not reason:
        return codes, None
    if re.search(r"Outlook is not open", reason, re.I):
        return codes, "Outlook chưa mở"
    if re.search(r"no new Shopee OTP mail", reason, re.I):
        return codes, None                      # chưa có thư: không phải lỗi, sẽ thử lại
    return codes, reason


def main(argv):
    if len(argv) != 2:
        print(__doc__)
        return 2
    accounts = parse_accounts(Path(argv[1]).read_text(encoding="utf-8-sig"))
    ok_count = 0
    for i, (email, password, _verify) in enumerate(accounts, 1):
        print(f"[{i}/{len(accounts)}] {email}")
        ok, msg = login(email, password, notify=lambda t: print(f"    {t}"))
        ok_count += ok
        print(f"    {'OK' if ok else 'LỖI'}: {msg}")
    print(f"Xong: {ok_count}/{len(accounts)} tài khoản đăng nhập được.")
    return 0 if ok_count == len(accounts) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
