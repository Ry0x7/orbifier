"""
sni_tray.py – Pure-Python D-Bus org.kde.StatusNotifierItem tray icon for Linux.

Works on Wayland (Hyprland/Waybar, KDE, GNOME AppIndicator) and X11 without
requiring PyGObject, GTK, pystray, or Pillow.
"""

from __future__ import annotations

import os
import select
import socket
import struct
import threading
import zlib
from pathlib import Path
from typing import Any, Callable, Optional

_DBUS_HEADER_LEN = 12
_MSG_METHOD_CALL = 1
_MSG_METHOD_RETURN = 2
_MSG_ERROR = 3
_MSG_SIGNAL = 4

_HDR_PATH = 1
_HDR_INTERFACE = 2
_HDR_MEMBER = 3
_HDR_ERROR_NAME = 4
_HDR_REPLY_SERIAL = 5
_HDR_DESTINATION = 6
_HDR_SENDER = 7
_HDR_SIGNATURE = 8


def _align(buf: bytearray, n: int) -> None:
    rem = len(buf) % n
    if rem:
        buf.extend(b"\x00" * (n - rem))


def _align_pos(pos: int, n: int) -> int:
    rem = pos % n
    return pos + (n - rem) if rem else pos


def _split_sig(sig: str) -> list[str]:
    out: list[str] = []
    i = 0
    while i < len(sig):
        ch = sig[i]
        if ch == "a":
            rest = _split_sig(sig[i + 1:])
            elem = rest[0]
            out.append("a" + elem)
            i += 1 + len(elem)
        elif ch == "(":
            depth = 1
            j = i + 1
            while j < len(sig) and depth > 0:
                if sig[j] == "(":
                    depth += 1
                elif sig[j] == ")":
                    depth -= 1
                j += 1
            out.append(sig[i:j])
            i = j
        elif ch == "{":
            depth = 1
            j = i + 1
            while j < len(sig) and depth > 0:
                if sig[j] == "{":
                    depth += 1
                elif sig[j] == "}":
                    depth -= 1
                j += 1
            out.append(sig[i:j])
            i = j
        else:
            out.append(ch)
            i += 1
    return out


_FIXED_ALIGN = {"y": 1, "b": 4, "i": 4, "u": 4, "x": 8, "t": 8, "d": 8}


def _sig_align(sig: str) -> int:
    c = sig[0]
    if c in _FIXED_ALIGN:
        return _FIXED_ALIGN[c]
    if c in ("s", "o", "a"):
        return 4
    if c in ("g", "v"):
        return 1
    if c in ("(", "{"):
        return 8
    return 1


def _pack_value(buf: bytearray, sig: str, val: Any) -> None:
    c = sig[0]
    if c == "y":
        buf.append(int(val) & 0xFF)
    elif c == "b":
        _align(buf, 4)
        buf.extend(struct.pack("<I", 1 if val else 0))
    elif c == "i":
        _align(buf, 4)
        buf.extend(struct.pack("<i", int(val)))
    elif c == "u":
        _align(buf, 4)
        buf.extend(struct.pack("<I", int(val)))
    elif c in ("s", "o"):
        _align(buf, 4)
        raw = str(val).encode("utf-8")
        buf.extend(struct.pack("<I", len(raw)))
        buf.extend(raw)
        buf.append(0)
    elif c == "g":
        raw = str(val).encode("ascii")
        buf.append(len(raw))
        buf.extend(raw)
        buf.append(0)
    elif c == "v":
        vsig, vval = val
        _pack_value(buf, "g", vsig)
        _pack_value(buf, vsig, vval)
    elif c == "a":
        elem_sig = sig[1:]
        _align(buf, 4)
        len_pos = len(buf)
        buf.extend(b"\x00\x00\x00\x00")
        _align(buf, _sig_align(elem_sig))
        start = len(buf)
        if elem_sig.startswith("{"):
            items = val.items() if isinstance(val, dict) else val
            for k, v in items:
                _pack_value(buf, elem_sig, (k, v))
        elif elem_sig == "y" and isinstance(val, (bytes, bytearray)):
            buf.extend(val)
        else:
            for item in val:
                _pack_value(buf, elem_sig, item)
        struct.pack_into("<I", buf, len_pos, len(buf) - start)
    elif c in ("(", "{"):
        _align(buf, 8)
        inner = sig[1:-1]
        for sub_sig, sub_val in zip(_split_sig(inner), val):
            _pack_value(buf, sub_sig, sub_val)


def _unpack_value(data: bytes, pos: int, sig: str, endian: str) -> tuple[Any, int]:
    c = sig[0]
    if c == "y":
        return data[pos], pos + 1
    if c == "b":
        pos = _align_pos(pos, 4)
        return bool(struct.unpack_from(endian + "I", data, pos)[0]), pos + 4
    if c == "i":
        pos = _align_pos(pos, 4)
        return struct.unpack_from(endian + "i", data, pos)[0], pos + 4
    if c == "u":
        pos = _align_pos(pos, 4)
        return struct.unpack_from(endian + "I", data, pos)[0], pos + 4
    if c in ("s", "o"):
        pos = _align_pos(pos, 4)
        ln = struct.unpack_from(endian + "I", data, pos)[0]
        pos += 4
        return data[pos:pos + ln].decode("utf-8", errors="replace"), pos + ln + 1
    if c == "g":
        ln = data[pos]
        pos += 1
        return data[pos:pos + ln].decode("ascii", errors="replace"), pos + ln + 1
    if c == "v":
        vsig, pos = _unpack_value(data, pos, "g", endian)
        return _unpack_value(data, pos, vsig, endian)
    if c == "a":
        elem_sig = sig[1:]
        pos = _align_pos(pos, 4)
        arr_len = struct.unpack_from(endian + "I", data, pos)[0]
        pos = _align_pos(pos + 4, _sig_align(elem_sig))
        end = pos + arr_len
        if elem_sig == "y":
            return data[pos:end], end
        items = []
        while pos < end:
            val, pos = _unpack_value(data, pos, elem_sig, endian)
            items.append(val)
        return dict(items) if elem_sig.startswith("{") else items, end
    if c in ("(", "{"):
        pos = _align_pos(pos, 8)
        inner = sig[1:-1]
        vals = []
        for sub_sig in _split_sig(inner):
            val, pos = _unpack_value(data, pos, sub_sig, endian)
            vals.append(val)
        return tuple(vals), pos
    raise ValueError(f"Unsupported D-Bus signature: {sig}")


def _encode_message(
    msg_type: int,
    serial: int,
    *,
    path: str | None = None,
    interface: str | None = None,
    member: str | None = None,
    destination: str | None = None,
    reply_serial: int | None = None,
    error_name: str | None = None,
    sig: str = "",
    args: tuple[Any, ...] = (),
) -> bytes:
    fields: list[tuple[int, tuple[str, Any]]] = []
    if path is not None:
        fields.append((_HDR_PATH, ("o", path)))
    if interface is not None:
        fields.append((_HDR_INTERFACE, ("s", interface)))
    if member is not None:
        fields.append((_HDR_MEMBER, ("s", member)))
    if error_name is not None:
        fields.append((_HDR_ERROR_NAME, ("s", error_name)))
    if reply_serial is not None:
        fields.append((_HDR_REPLY_SERIAL, ("u", reply_serial)))
    if destination is not None:
        fields.append((_HDR_DESTINATION, ("s", destination)))
    if sig:
        fields.append((_HDR_SIGNATURE, ("g", sig)))

    body = bytearray()
    for s, a in zip(_split_sig(sig), args):
        _pack_value(body, s, a)

    hdr = bytearray(struct.pack("<BBBBII", ord("l"), msg_type, 0, 1, len(body), serial))
    _pack_value(hdr, "a(yv)", fields)
    _align(hdr, 8)
    hdr.extend(body)
    return bytes(hdr)


def _decode_png_argb32(path: Path) -> tuple[int, int, bytes] | None:
    """Decode a non-interlaced RGBA/RGB PNG into big-endian ARGB32 bytes for SNI."""
    try:
        raw = path.read_bytes()
    except OSError:
        return None
    if not raw.startswith(b"\x89PNG\r\n\x1a\n"):
        return None
    pos = 8
    width = height = 0
    bit_depth = color_type = 0
    idat = bytearray()
    while pos + 8 <= len(raw):
        length, ctype = struct.unpack_from(">I4s", raw, pos)
        pos += 8
        chunk = raw[pos:pos + length]
        pos += length + 4
        if ctype == b"IHDR" and len(chunk) >= 13:
            width, height, bit_depth, color_type, _c, _f, interlace = struct.unpack_from(
                ">IIBBBBB", chunk, 0
            )
            if bit_depth != 8 or interlace != 0 or color_type not in (2, 6):
                return None
        elif ctype == b"IDAT":
            idat.extend(chunk)
        elif ctype == b"IEND":
            break
    if not width or not height or not idat:
        return None

    bpp = 4 if color_type == 6 else 3
    stride = width * bpp
    try:
        data = zlib.decompress(bytes(idat))
    except zlib.error:
        return None
    if len(data) < height * (stride + 1):
        return None

    prev = bytearray(stride)
    argb = bytearray(width * height * 4)
    out_i = 0
    src_i = 0
    for _ in range(height):
        filt = data[src_i]
        src_i += 1
        row = bytearray(data[src_i:src_i + stride])
        src_i += stride
        if filt == 1:
            for x in range(bpp, stride):
                row[x] = (row[x] + row[x - bpp]) & 0xFF
        elif filt == 2:
            for x in range(stride):
                row[x] = (row[x] + prev[x]) & 0xFF
        elif filt == 3:
            for x in range(stride):
                a = row[x - bpp] if x >= bpp else 0
                row[x] = (row[x] + ((a + prev[x]) >> 1)) & 0xFF
        elif filt == 4:
            for x in range(stride):
                a = row[x - bpp] if x >= bpp else 0
                b = prev[x]
                c = prev[x - bpp] if x >= bpp else 0
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                pr = a if pa <= pb and pa <= pc else (b if pb <= pc else c)
                row[x] = (row[x] + pr) & 0xFF
        prev = row
        for x in range(0, stride, bpp):
            r, g, b = row[x], row[x + 1], row[x + 2]
            a = row[x + 3] if bpp == 4 else 255
            argb[out_i:out_i + 4] = bytes((a, r, g, b))
            out_i += 4
    return width, height, bytes(argb)


def _connect_session_bus() -> socket.socket:
    addr = os.environ.get("DBUS_SESSION_BUS_ADDRESS", "")
    if not addr:
        raise RuntimeError("DBUS_SESSION_BUS_ADDRESS is not set")
    for part in addr.split(";"):
        if part.startswith("unix:"):
            params = dict(kv.split("=", 1) for kv in part[5:].split(",") if "=" in kv)
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            if "path" in params:
                sock.connect(params["path"])
                return sock
            if "abstract" in params:
                sock.connect("\x00" + params["abstract"])
                return sock
            sock.close()
    raise RuntimeError(f"Unsupported D-Bus address: {addr}")


class StatusNotifierTray:
    """Native D-Bus StatusNotifierItem + DBusMenu tray icon for Linux."""

    @staticmethod
    def is_available() -> bool:
        return bool(os.environ.get("DBUS_SESSION_BUS_ADDRESS"))

    def __init__(
        self,
        tooltip: str = "Orbifier",
        icon_path: Optional[str] = None,
        on_open: Optional[Callable[[], None]] = None,
        on_exit: Optional[Callable[[], None]] = None,
    ):
        self.tooltip = tooltip
        self.icon_path = icon_path
        self.on_open = on_open
        self.on_exit = on_exit

        self._sock: Optional[socket.socket] = None
        self._wake_r: Optional[int] = None
        self._wake_w: Optional[int] = None
        self._thread: Optional[threading.Thread] = None
        self._running = False
        self._serial = 1
        self._send_lock = threading.Lock()
        self._ready_event = threading.Event()
        self._started_ok = False
        self._unique_name = ""
        self._pixmap = self._load_pixmap()

    def _load_pixmap(self) -> list[tuple[int, int, bytes]]:
        candidates = []
        if self.icon_path:
            candidates.append(Path(self.icon_path))
        base = Path(getattr(__import__("sys"), "_MEIPASS", Path(__file__).resolve().parent.parent))
        candidates.append(base / "docs" / "orbifier.png")
        for path in candidates:
            if path.is_file():
                decoded = _decode_png_argb32(path)
                if decoded is not None:
                    return [decoded]
        # Solid 16x16 cyan fallback icon
        return [(16, 16, bytes((255, 0, 229, 255)) * (16 * 16))]

    def _next_serial(self) -> int:
        s = self._serial
        self._serial += 1
        return s

    def _send(self, raw: bytes) -> None:
        with self._send_lock:
            if self._sock is not None:
                self._sock.sendall(raw)

    def start(self) -> bool:
        if self._running:
            return True
        self._ready_event.clear()
        self._started_ok = False
        self._running = True
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        self._ready_event.wait(timeout=2.0)
        if not self._started_ok:
            self.stop()
            return False
        return True

    def stop(self) -> None:
        self._running = False
        if self._wake_w is not None:
            try:
                os.write(self._wake_w, b"x")
            except OSError:
                pass
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None
        for fd_attr in ("_wake_r", "_wake_w"):
            fd = getattr(self, fd_attr, None)
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    pass
                setattr(self, fd_attr, None)

    def update_tooltip(self, text: str) -> None:
        self.tooltip = text
        if not self._running or not self._sock:
            return
        try:
            self._send(
                _encode_message(
                    _MSG_SIGNAL,
                    self._next_serial(),
                    path="/StatusNotifierItem",
                    interface="org.kde.StatusNotifierItem",
                    member="NewToolTip",
                )
            )
        except OSError:
            pass

    def _handshake(self, sock: socket.socket) -> None:
        uid_hex = str(os.getuid()).encode("ascii").hex()
        sock.sendall(f"\x00AUTH EXTERNAL {uid_hex}\r\n".encode("ascii"))
        resp = b""
        while not resp.endswith(b"\r\n"):
            chunk = sock.recv(256)
            if not chunk:
                raise RuntimeError("D-Bus AUTH closed")
            resp += chunk
        if not resp.startswith(b"OK "):
            raise RuntimeError(f"D-Bus AUTH failed: {resp!r}")
        sock.sendall(b"BEGIN\r\n")

    def _recv_exact(self, sock: socket.socket, n: int) -> bytes:
        buf = bytearray()
        while len(buf) < n:
            chunk = sock.recv(n - len(buf))
            if not chunk:
                raise EOFError("D-Bus socket closed")
            buf.extend(chunk)
        return bytes(buf)

    def _read_message(self, sock: socket.socket) -> tuple[int, int, dict[int, Any], tuple[Any, ...]]:
        hdr = self._recv_exact(sock, _DBUS_HEADER_LEN)
        endian = "<" if hdr[0] == ord("l") else ">"
        msg_type = hdr[1]
        body_len, serial = struct.unpack_from(endian + "II", hdr, 4)
        arr_len = struct.unpack_from(endian + "I", hdr, 12)[0] if False else None
        len_bytes = self._recv_exact(sock, 4)
        arr_len = struct.unpack_from(endian + "I", len_bytes, 0)[0]
        arr_start = _align_pos(16, 8)
        pad_before_arr = arr_start - 16
        rest_hdr_len = pad_before_arr + arr_len
        padded_hdr_end = _align_pos(16 + rest_hdr_len, 8)
        rest = self._recv_exact(sock, padded_hdr_end - 16)
        fields_raw = rest[pad_before_arr:pad_before_arr + arr_len]
        fields: dict[int, Any] = {}
        pos = 0
        while pos < len(fields_raw):
            pos = _align_pos(pos, 8)
            code = fields_raw[pos]
            val, pos = _unpack_value(fields_raw, pos + 1, "v", endian)
            fields[code] = val
        body = self._recv_exact(sock, body_len) if body_len else b""
        sig = fields.get(_HDR_SIGNATURE, "")
        args = []
        bpos = 0
        for s in _split_sig(sig):
            val, bpos = _unpack_value(body, bpos, s, endian)
            args.append(val)
        return msg_type, serial, fields, tuple(args)

    def _sni_properties(self) -> dict[str, tuple[str, Any]]:
        return {
            "Category": ("s", "ApplicationStatus"),
            "Id": ("s", f"orbifier-{os.getpid()}"),
            "Title": ("s", "Orbifier"),
            "Status": ("s", "Active"),
            "IconName": ("s", ""),
            "IconPixmap": ("a(iiay)", self._pixmap),
            "ToolTip": ("(sa(iiay)ss)", ("", [], "Orbifier", self.tooltip)),
            "Menu": ("o", "/MenuBar"),
            "ItemIsMenu": ("b", False),
        }

    def _menu_layout(self) -> tuple[int, dict[str, tuple[str, Any]], list[tuple[str, Any]]]:
        item1 = (
            1,
            {"label": ("s", "Open"), "enabled": ("b", True), "visible": ("b", True)},
            [],
        )
        item2 = (
            2,
            {"type": ("s", "separator"), "visible": ("b", True)},
            [],
        )
        item3 = (
            3,
            {"label": ("s", "Stop & Exit"), "enabled": ("b", True), "visible": ("b", True)},
            [],
        )
        root = (
            0,
            {"children-display": ("s", "submenu")},
            [("(ia{sv}av)", item1), ("(ia{sv}av)", item2), ("(ia{sv}av)", item3)],
        )
        return root

    def _handle_call(self, serial: int, fields: dict[int, Any], args: tuple[Any, ...]) -> None:
        sender = fields.get(_HDR_SENDER)
        path = fields.get(_HDR_PATH, "")
        iface = fields.get(_HDR_INTERFACE, "")
        member = fields.get(_HDR_MEMBER, "")

        def reply(sig: str = "", rargs: tuple[Any, ...] = ()) -> None:
            self._send(
                _encode_message(
                    _MSG_METHOD_RETURN,
                    self._next_serial(),
                    destination=sender,
                    reply_serial=serial,
                    sig=sig,
                    args=rargs,
                )
            )

        if iface == "org.freedesktop.DBus.Properties" and path == "/StatusNotifierItem":
            props = self._sni_properties()
            if member == "GetAll":
                reply("a{sv}", (props,))
                return
            if member == "Get" and len(args) >= 2:
                val = props.get(args[1])
                if val is not None:
                    reply("v", (val,))
                    return
                self._send(
                    _encode_message(
                        _MSG_ERROR,
                        self._next_serial(),
                        destination=sender,
                        reply_serial=serial,
                        error_name="org.freedesktop.DBus.Error.InvalidArgs",
                        sig="s",
                        args=(f"Unknown property: {args[1]}",),
                    )
                )
                return

        if iface == "org.kde.StatusNotifierItem":
            if member in ("Activate", "SecondaryActivate", "ContextMenu"):
                reply()
                if self.on_open:
                    self.on_open()
                return

        if iface == "com.canonical.dbusmenu" and path == "/MenuBar":
            if member == "GetLayout":
                reply("u(ia{sv}av)", (1, self._menu_layout()))
                return
            if member == "GetGroupProperties":
                items_props = {
                    1: {"label": ("s", "Open"), "enabled": ("b", True), "visible": ("b", True)},
                    2: {"type": ("s", "separator"), "visible": ("b", True)},
                    3: {"label": ("s", "Stop & Exit"), "enabled": ("b", True), "visible": ("b", True)},
                }
                ids = args[0] if args else [1, 2, 3]
                res = [(i, items_props[i]) for i in ids if i in items_props]
                reply("a(ia{sv})", (res,))
                return
            if member == "AboutToShow":
                reply("b", (False,))
                return
            if member == "Event" and len(args) >= 2:
                item_id, ev_type = args[0], args[1]
                reply()
                if ev_type == "clicked":
                    if item_id == 1 and self.on_open:
                        self.on_open()
                    elif item_id == 3 and self.on_exit:
                        self.on_exit()
                return

        self._send(
            _encode_message(
                _MSG_ERROR,
                self._next_serial(),
                destination=sender,
                reply_serial=serial,
                error_name="org.freedesktop.DBus.Error.UnknownMethod",
                sig="s",
                args=(f"Unknown method {iface}.{member}",),
            )
        )

    def _run(self) -> None:
        try:
            self._wake_r, self._wake_w = os.pipe()
            sock = _connect_session_bus()
            self._sock = sock
            self._handshake(sock)

            hello_serial = self._next_serial()
            self._send(
                _encode_message(
                    _MSG_METHOD_CALL,
                    hello_serial,
                    path="/org/freedesktop/DBus",
                    interface="org.freedesktop.DBus",
                    member="Hello",
                    destination="org.freedesktop.DBus",
                )
            )
            reg_serial = None
            while self._running:
                mtype, rserial, fields, args = self._read_message(sock)
                if mtype == _MSG_METHOD_RETURN and fields.get(_HDR_REPLY_SERIAL) == hello_serial:
                    self._unique_name = str(args[0])
                    reg_serial = self._next_serial()
                    self._send(
                        _encode_message(
                            _MSG_METHOD_CALL,
                            reg_serial,
                            path="/StatusNotifierWatcher",
                            interface="org.kde.StatusNotifierWatcher",
                            member="RegisterStatusNotifierItem",
                            destination="org.kde.StatusNotifierWatcher",
                            sig="s",
                            args=(self._unique_name,),
                        )
                    )
                elif reg_serial is not None and fields.get(_HDR_REPLY_SERIAL) == reg_serial:
                    if mtype == _MSG_ERROR:
                        raise RuntimeError(f"RegisterStatusNotifierItem failed: {args}")
                    self._started_ok = True
                    self._ready_event.set()
                    break
                elif mtype == _MSG_METHOD_CALL:
                    self._handle_call(rserial, fields, args)

            while self._running:
                readable, _, _ = select.select([sock, self._wake_r], [], [])
                if self._wake_r in readable:
                    break
                if sock in readable:
                    mtype, rserial, fields, args = self._read_message(sock)
                    if mtype == _MSG_METHOD_CALL:
                        self._handle_call(rserial, fields, args)
        except Exception:
            self._started_ok = False
            self._ready_event.set()
        finally:
            self._running = False
