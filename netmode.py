"""Chọn giao thức mạng (Tự động / Chỉ IPv4 / Chỉ IPv6) cho các lệnh gọi API thuê số, và chẩn đoán kết nối.

- install() vá socket.getaddrinfo + socket.create_connection một lần cho cả tiến trình:
  * getaddrinfo: với tên miền thật (không phải localhost / địa chỉ IP), chỉ trả địa chỉ thuộc họ đã chọn.
    GPMLogin (127.0.0.1) và các địa chỉ IP viết sẵn không bị ảnh hưởng.
  * create_connection: ghi lại lần kết nối gần nhất tới mỗi tên miền (IP, IPv4/IPv6, thời gian, lỗi).
- set_proxy(kind, text, ptype): proxy cho API thuê số:
  * "system": theo cài đặt proxy của Windows (mặc định của Python);
  * "none":   bỏ qua proxy hệ thống, đi thẳng;
  * "custom": proxy riêng HTTP (urllib ProxyHandler, HTTPS đi qua CONNECT) hoặc SOCKS5 (tự bắt tay trong
    create_connection, tên miền do proxy phân giải). Hỗ trợ user/pass.
  Chế độ IPv4/IPv6 khi đó áp dụng cho kết nối tới proxy.
- diagnose(url): tra DNS (A / AAAA), thử TCP riêng IPv4 và IPv6, rồi gọi HTTPS theo chế độ đang chọn.
- explain(error): đổi lỗi mạng Windows (10061, 10060, ...) thành câu tiếng Việt dễ hiểu.
"""
from __future__ import annotations

import http.client
import ipaddress
import socket
import ssl
import threading
import time
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlsplit
from urllib.request import ProxyHandler, Request, build_opener, getproxies, install_opener, urlopen

MODES = {"auto": "Tự động", "ipv4": "Chỉ IPv4", "ipv6": "Chỉ IPv6"}
PROXY_KINDS = {"system": "Theo Windows", "none": "Không dùng", "custom": "Proxy riêng"}
PROXY_TYPES = ("HTTP", "SOCKS5")
_proxy = None                   # None hoặc {"type","host","port","user","password"} khi kind = custom
_proxy_kind = "system"
_FAMILY = {"ipv4": socket.AF_INET, "ipv6": socket.AF_INET6}
_FAMILY_NAME = {socket.AF_INET: "IPv4", socket.AF_INET6: "IPv6"}

_mode = "auto"
_lock = threading.Lock()
_last = {}                      # host -> {"ok", "ip", "family", "ms", "error", "at"}
_orig_getaddrinfo = socket.getaddrinfo
_orig_create_connection = socket.create_connection
_installed = False


def get_mode():
    return _mode


def set_mode(mode):
    global _mode
    if mode not in MODES:
        raise ValueError(f"chế độ mạng không hợp lệ: {mode}")
    _mode = mode


def _is_local_or_literal(host):
    if host is None:
        return True
    if isinstance(host, bytes):
        host = host.decode("ascii", "ignore")
    host = host.strip("[]")
    if host.lower() in {"localhost", ""}:
        return True
    try:
        ipaddress.ip_address(host.split("%")[0])
        return True
    except ValueError:
        return False


def _getaddrinfo(host, port, family=0, type=0, proto=0, flags=0):
    mode = _mode
    if mode == "auto" or _is_local_or_literal(host):
        return _orig_getaddrinfo(host, port, family, type, proto, flags)
    want = _FAMILY[mode]
    if family not in (0, socket.AF_UNSPEC, want):
        raise socket.gaierror(socket.EAI_FAMILY, f"đang ở chế độ {MODES[mode]}")
    try:
        return _orig_getaddrinfo(host, port, want, type, proto, flags)
    except socket.gaierror as error:
        raise socket.gaierror(error.errno, f"{host} không có địa chỉ {_FAMILY_NAME[want]} "
                                           f"(đang ở chế độ {MODES[mode]}): {error.strerror}") from None


def _create_connection(address, *args, **kwargs):
    host = address[0]
    started = time.perf_counter()
    socks = _proxy if (_proxy and _proxy["type"] == "SOCKS5" and not _is_local_or_literal(host)) else None
    try:
        sock = _socks5_connect(socks, address, *args, **kwargs) if socks else \
            _orig_create_connection(address, *args, **kwargs)
    except OSError as error:
        if not _is_local_or_literal(host):
            with _lock:
                _last[host] = {"ok": False, "error": explain(error), "mode": _mode, "at": time.time(),
                               "ms": round((time.perf_counter() - started) * 1000)}
        raise
    if not _is_local_or_literal(host):
        try:
            ip = sock.getpeername()[0]
            fam = _FAMILY_NAME.get(sock.family, "?")
        except OSError:
            ip, fam = "?", "?"
        if socks:
            ip, fam = f"{socks['host']}:{socks['port']}", "proxy SOCKS5"
        with _lock:
            _last[host] = {"ok": True, "ip": ip, "family": fam, "mode": _mode, "at": time.time(),
                           "ms": round((time.perf_counter() - started) * 1000)}
    return sock


# ---------------------------------------------------------------- proxy
_SOCKS_ERR = {1: "lỗi chung của proxy", 2: "proxy không cho phép kết nối này", 3: "mạng không tới được",
              4: "máy đích không tới được", 5: "máy đích từ chối kết nối", 6: "hết thời gian (TTL)",
              7: "proxy không hỗ trợ lệnh", 8: "proxy không hỗ trợ kiểu địa chỉ"}


def _recv_exact(sock, n):
    data = b""
    while len(data) < n:
        chunk = sock.recv(n - len(data))
        if not chunk:
            raise ConnectionError("proxy SOCKS5 đóng kết nối giữa chừng (sai loại proxy? thử HTTP)")
        data += chunk
    return data


def _socks5_connect(proxy, address, timeout=socket._GLOBAL_DEFAULT_TIMEOUT, source_address=None, **_kw):
    """Mở kết nối tới address qua proxy SOCKS5 (tên miền gửi nguyên cho proxy phân giải)."""
    try:
        sock = _orig_create_connection((proxy["host"], proxy["port"]), timeout, source_address)
    except OSError as error:
        raise OSError(f"không kết nối được tới proxy {proxy['host']}:{proxy['port']}: {explain(error)}") from None
    old_timeout = sock.gettimeout()
    sock.settimeout(min(old_timeout or 10, 10))     # proxy HTTP sẽ im lặng khi nhận bắt tay SOCKS5
    try:
        user, password = proxy.get("user"), proxy.get("password")
        sock.sendall(b"\x05\x02\x00\x02" if user else b"\x05\x01\x00")
        version, method = _recv_exact(sock, 2)
        if version != 5:
            raise ConnectionError("proxy không trả lời kiểu SOCKS5 (có thể là proxy HTTP: đổi loại sang HTTP)")
        if method == 2:
            u, p = (user or "").encode(), (password or "").encode()
            sock.sendall(b"\x01" + bytes([len(u)]) + u + bytes([len(p)]) + p)
            if _recv_exact(sock, 2)[1] != 0:
                raise ConnectionError("proxy SOCKS5 từ chối user/pass")
        elif method != 0:
            raise ConnectionError("proxy SOCKS5 đòi đăng nhập: nhập dạng host:port:user:pass")
        host, port = address[0], int(address[1])
        try:
            ip = ipaddress.ip_address(host)
            target = (b"\x01" if ip.version == 4 else b"\x04") + ip.packed
        except ValueError:
            name = host.encode("idna")
            target = b"\x03" + bytes([len(name)]) + name
        sock.sendall(b"\x05\x01\x00" + target + port.to_bytes(2, "big"))
        reply = _recv_exact(sock, 4)
        if reply[1] != 0:
            raise ConnectionError(f"proxy SOCKS5 không mở được {host}:{port}: "
                                  f"{_SOCKS_ERR.get(reply[1], f'mã {reply[1]}')}")
        atyp = reply[3]
        _recv_exact(sock, {1: 4, 4: 16}.get(atyp) or _recv_exact(sock, 1)[0])
        _recv_exact(sock, 2)
        sock.settimeout(old_timeout)
        return sock
    except socket.timeout:
        sock.close()
        raise ConnectionError("proxy không trả lời bắt tay SOCKS5 sau 10 giây – có thể đây là proxy HTTP, "
                              "đổi loại sang HTTP") from None
    except BaseException:
        sock.close()
        raise


def parse_proxy(text, ptype="HTTP"):
    """'host:port', 'host:port:user:pass', 'user:pass@host:port', có thể kèm http:// hoặc socks5://."""
    text = (text or "").strip()
    if not text:
        raise ValueError("chưa nhập proxy")
    if "://" in text:
        scheme, text = text.split("://", 1)
        scheme = scheme.lower()
        if scheme in ("socks5", "socks5h", "socks"):
            ptype = "SOCKS5"
        elif scheme in ("http", "https"):
            ptype = "HTTP"
        else:
            raise ValueError(f"không hỗ trợ loại proxy {scheme}")
    user = password = None
    parts = text.split(":", 3)
    if len(parts) == 4 and parts[1].strip().isdigit():
        host, port, user, password = parts          # mật khẩu được phép chứa ':' hoặc '@'
    elif "@" in text:
        cred, hostport = text.rsplit("@", 1)
        user, _, password = cred.partition(":")
        host, _, port = hostport.partition(":")
    elif len(parts) == 2:
        host, port = parts
    else:
        raise ValueError("proxy phải có dạng host:port hoặc host:port:user:pass")
    port = port.strip()
    if not host or not port.isdigit() or not 0 < int(port) < 65536:
        raise ValueError("host hoặc port của proxy không hợp lệ")
    return {"type": ptype if ptype in PROXY_TYPES else "HTTP", "host": host.strip(), "port": int(port),
            "user": user or None, "password": password or None}


def set_proxy(kind="system", text="", ptype="HTTP"):
    """Đổi proxy cho mọi lệnh urlopen (5totp, 2ndLine). Sai định dạng thì ném ValueError, giữ nguyên cũ."""
    global _proxy, _proxy_kind
    if kind not in PROXY_KINDS:
        raise ValueError(f"kiểu proxy không hợp lệ: {kind}")
    proxy = parse_proxy(text, ptype) if kind == "custom" else None
    if kind == "system":
        install_opener(build_opener())
    elif proxy and proxy["type"] == "HTTP":
        auth = ""
        if proxy["user"]:
            auth = f"{quote(proxy['user'], safe='')}:{quote(proxy['password'] or '', safe='')}@"
        url = f"http://{auth}{proxy['host']}:{proxy['port']}"
        install_opener(build_opener(ProxyHandler({"http": url, "https": url})))
    else:                               # none, hoặc SOCKS5 (đi qua create_connection đã vá)
        install_opener(build_opener(ProxyHandler({})))
    _proxy, _proxy_kind = proxy, kind
    with _lock:
        _last.clear()                   # kết quả cũ không còn đúng với proxy mới


def proxy_label():
    """Mô tả ngắn proxy đang dùng (ẩn user/pass)."""
    if _proxy_kind == "custom" and _proxy:
        return f"{_proxy['type']} {_proxy['host']}:{_proxy['port']}" + (" (có user/pass)" if _proxy["user"] else "")
    if _proxy_kind == "none":
        return "không dùng proxy"
    sys_proxy = {k: v for k, v in getproxies().items() if k in ("http", "https")}
    return f"proxy Windows {sys_proxy.get('https') or sys_proxy.get('http')}" if sys_proxy else "không có proxy"


def install(mode=None):
    """Vá socket một lần; gọi lại chỉ để đổi chế độ."""
    global _installed
    if mode:
        set_mode(mode)
    if not _installed:
        socket.getaddrinfo = _getaddrinfo
        socket.create_connection = _create_connection
        _installed = True


def last_connection(host):
    with _lock:
        info = _last.get(host)
        return dict(info) if info else None


# ---------------------------------------------------------------- lỗi dễ hiểu
_WINERR = {
    10061: "máy đích TỪ CHỐI kết nối (10061) – thường do IPv6 hỏng, proxy hệ thống đã tắt, "
           "file hosts trỏ sai, hoặc nhà mạng/tường lửa chặn",
    10060: "hết thời gian chờ (10060) – mạng chậm hoặc bị chặn im lặng",
    10065: "không có đường tới máy đích (10065) – thường do mạng không có IPv6 thật",
    10051: "mạng không tới được (10051) – thường do mạng không có IPv6 thật",
    10013: "bị chặn quyền truy cập socket (10013) – tường lửa / phần mềm diệt virus chặn",
    10054: "kết nối bị ngắt giữa chừng (10054)",
    11001: "không tìm thấy tên miền (11001) – lỗi DNS",
    11004: "tên miền không có địa chỉ phù hợp (11004)",
}


def explain(error):
    """Chuỗi tiếng Việt mô tả lỗi mạng (nhận OSError / URLError / chuỗi)."""
    if isinstance(error, URLError) and not isinstance(error, HTTPError):
        error = error.reason
    if isinstance(error, http.client.HTTPException) and not isinstance(error, OSError):
        hint = " – proxy này có thể là SOCKS5: đổi loại sang SOCKS5" if _proxy and _proxy["type"] == "HTTP" else ""
        return f"phản hồi không phải HTTP hợp lệ ({type(error).__name__}){hint}"
    if isinstance(error, socket.gaierror):
        return f"lỗi DNS / không có địa chỉ phù hợp: {error.strerror or error}"
    if isinstance(error, (socket.timeout, TimeoutError)):
        return "hết thời gian chờ – mạng chậm hoặc bị chặn im lặng"
    if isinstance(error, ssl.SSLError):
        return f"lỗi SSL ({error}) – có thể phần mềm diệt virus/proxy chặn HTTPS"
    code = getattr(error, "winerror", None) or getattr(error, "errno", None)
    if code in _WINERR:
        return _WINERR[code]
    text = str(error)
    if "Tunnel connection failed" in text:
        if "407" in text:
            return "proxy HTTP đòi đăng nhập hoặc sai user/pass (407)"
        return f"proxy HTTP không mở được đường tới máy chủ ({text.split(':', 1)[-1].strip()})"
    for num, msg in _WINERR.items():
        if f"WinError {num}" in text or f"[Errno {num}]" in text:
            return msg
    if isinstance(error, ConnectionRefusedError):
        return _WINERR[10061]
    return text


# ---------------------------------------------------------------- chẩn đoán
def _tcp(ip, port, family, timeout):
    started = time.perf_counter()
    sock = socket.socket(family, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    try:
        sock.connect((ip, port))
        return True, f"OK {round((time.perf_counter() - started) * 1000)} ms"
    except OSError as error:
        return False, explain(error)
    finally:
        sock.close()


def diagnose(url, timeout=6):
    """Trả danh sách dòng kết quả và cờ ok (HTTPS theo chế độ hiện tại có tới được máy chủ không)."""
    parts = urlsplit(url)
    host, port = parts.hostname, parts.port or (443 if parts.scheme == "https" else 80)
    lines = [f"— {host} (chế độ: {MODES[_mode]}, proxy: {proxy_label()}) —"]
    proxies = {k: v for k, v in getproxies().items() if k in ("http", "https")}
    if _proxy_kind == "system" and proxies:
        lines.append(f"  ⚠ Đang dùng proxy hệ thống: {proxies} – API sẽ đi qua proxy này.")
    if _proxy:
        try:
            fams = _getaddrinfo(_proxy["host"], _proxy["port"], 0, socket.SOCK_STREAM)
            fam, addr = fams[0][0], fams[0][4][0]
            ok, msg = _tcp(addr, _proxy["port"], fam, timeout)
            lines.append(f"  Proxy {_proxy['host']}:{_proxy['port']} ({_FAMILY_NAME.get(fam, '?')} {addr}) → "
                         f"TCP {'✔' if ok else '✖'} {msg}")
        except socket.gaierror as error:
            lines.append(f"  Proxy {_proxy['host']}: ✖ không phân giải được tên ({error.strerror})")
    for fam, name in ((socket.AF_INET, "IPv4"), (socket.AF_INET6, "IPv6")):
        try:
            addrs = sorted({a[4][0] for a in _orig_getaddrinfo(host, port, fam, socket.SOCK_STREAM)})
        except socket.gaierror as error:
            lines.append(f"  {name}: DNS không có địa chỉ ({error.strerror})")
            continue
        ok, msg = _tcp(addrs[0], port, fam, timeout)
        lines.append(f"  {name}: {', '.join(addrs[:2])} → TCP {'✔' if ok else '✖'} {msg}")
    started = time.perf_counter()
    try:
        with urlopen(Request(url, headers={"User-Agent": "python-otp-client"}), timeout=timeout) as r:
            status = r.status
        reached = True
    except HTTPError as error:          # có phản hồi HTTP = đã tới được máy chủ (trừ 407 của proxy)
        status, reached = error.code, error.code != 407
        if error.code == 407:
            status = "proxy HTTP đòi đăng nhập hoặc sai user/pass (407)"
    except (URLError, OSError, http.client.HTTPException) as error:
        reached, status = False, explain(error)
    ms = round((time.perf_counter() - started) * 1000)
    info = last_connection(host) or {}
    via = f" qua {info.get('family')} {info.get('ip')}" if reached and info.get("ok") else ""
    if reached and _proxy and _proxy["type"] == "HTTP":
        via = f" qua proxy HTTP {_proxy['host']}:{_proxy['port']}"
    lines.append(f"  HTTPS ({MODES[_mode]}): " + (f"✔ tới được máy chủ{via}, HTTP {status}, {ms} ms" if reached
                                                  else f"✖ {status}"))
    return reached, lines
