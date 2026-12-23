"""Read and reply to WeChat desktop chats through Windows UI Automation.

WeChat for Windows 4.x (Weixin.exe, Qt) exposes its chat list, messages and
message box in the UI Automation tree. This tool reads the exact text from there
- no OCR - and sends by posting characters and Enter to the chat's own window,
without the mouse and without activating the window.

    python wechat_uia.py chats [-n 20]                     chat list rows
    python wechat_uia.py open NAME [NAME ...]              open chats in their own windows (takes focus)
    python wechat_uia.py read NAME [-n 30] [--md]          messages, JSON lines or Markdown (-n 0: all)
    python wechat_uia.py send NAME [TEXT | -]              send one message (TEXT, or stdin with -)
    python wechat_uia.py send NAME - --stage               type it only, do not press Enter
    python wechat_uia.py commit NAME [TEXT | -]            press Enter if the box holds exactly TEXT
    python wechat_uia.py clear NAME --text TEXT            erase the box if it holds exactly TEXT
    python wechat_uia.py watch NAME [NAME ...] [--state F] print each new incoming message
    python wechat_uia.py shot NAME [--item -1] --out F.png picture of one message (photos, stickers)
    python wechat_uia.py tree [NAME]                       dump a chat window's (or the main window's) UIA tree

Two things differ from LINE. A message item carries its text but not who sent it:
the side its avatar is on says so, and that is read from a capture of the window.
And the message list holds only the items on screen, so older ones are collected
by scrolling up. Both need the window drawn: a minimized one is restored behind
every other window, without activating it, and minimized again.

Requires: pip install uiautomation
"""
import argparse
import ctypes
import ctypes.wintypes as wt
import hashlib
import json
import os
import re
import struct
import sys
import tempfile
import time
import traceback
import zlib
from _ctypes import COMError
from collections import namedtuple

import uiautomation as auto

# uiautomation logs failed searches to stdout and to @AutomationLog.txt in the
# working directory (which may be a repository). Keep stdout pure JSON and write
# no file; and give up on a vanished element after 2 s, not 10.
auto.Logger.Write = staticmethod(lambda log, *a, **k: sys.stderr.write(str(log)))
auto.Logger.SetLogFile('')
auto.SetGlobalSearchTimeout(2)


def _use_uia8(connection_ms=2000, transaction_ms=10000):
    """Give every UIA call a timeout (see line-bridge: without one, a busy app hangs it)."""
    import comtypes.client
    from uiautomation import uiautomation as _impl
    client = _impl._AutomationClient.instance()
    core = client.UIAutomationCore
    try:
        u8 = comtypes.client.CreateObject(core.CUIAutomation8, interface=core.IUIAutomation2)
        u8.ConnectionTimeout, u8.TransactionTimeout = connection_ms, transaction_ms
    except (AttributeError, OSError, COMError):
        return False
    client.IUIAutomation, client.ViewWalker = u8, u8.RawViewWalker
    return True


UIA_TIMEOUTS = _use_uia8()

EXES = ('weixin.exe', 'wechat.exe')
MAIN_CLASS = 'mmui::MainWindow'
CHAT_CLASS = 'mmui::ChatSingleWindow'
TEXT_ITEM = 'mmui::ChatTextItemView'
PLAIN_ITEM = 'mmui::ChatItemView'               # time separators and system notes: no avatar
ROW_PREFIX = 'session_item_'

WM_KEYDOWN, WM_KEYUP, WM_CHAR = 0x0100, 0x0101, 0x0102
WM_MOUSEMOVE, WM_LBUTTONDOWN, WM_LBUTTONUP, WM_LBUTTONDBLCLK = 0x0200, 0x0201, 0x0202, 0x0203
WM_MOUSEWHEEL = 0x020A
VK_RETURN, VK_BACK, VK_END, VK_DELETE = 0x0D, 0x08, 0x23, 0x2E
PW_RENDERFULLCONTENT = 2
SW_SHOWNOACTIVATE, SW_SHOWMINNOACTIVE = 4, 7
HWND_BOTTOM = 1
SWP_QUIET = 0x0001 | 0x0002 | 0x0010            # NOSIZE | NOMOVE | NOACTIVATE
GA_ROOT = 2
LINE_BREAK = '\u2028'                           # what WeChat's Qt box takes as a typed line break


class WINDOWPLACEMENT(ctypes.Structure):
    _fields_ = [('length', wt.UINT), ('flags', wt.UINT), ('showCmd', wt.UINT),
                ('ptMinPosition', wt.POINT), ('ptMaxPosition', wt.POINT),
                ('rcNormalPosition', wt.RECT)]


# Private DLL instances: setting argtypes on ctypes.windll.user32 would also change
# the functions the uiautomation package calls.
_u32 = ctypes.WinDLL('user32')
_gdi = ctypes.WinDLL('gdi32')
_k32 = ctypes.WinDLL('kernel32')
_WNDENUMPROC = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
for _fn, _res, _args in [
    (_u32.PostMessageW, wt.BOOL, [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]),
    (_u32.EnumWindows, wt.BOOL, [_WNDENUMPROC, wt.LPARAM]),
    (_u32.IsWindowVisible, wt.BOOL, [wt.HWND]),
    (_u32.IsIconic, wt.BOOL, [wt.HWND]),
    (_u32.GetForegroundWindow, wt.HWND, []),
    (_u32.WindowFromPoint, wt.HWND, [wt.POINT]),
    (_u32.GetAncestor, wt.HWND, [wt.HWND, wt.UINT]),
    (_u32.ShowWindow, wt.BOOL, [wt.HWND, ctypes.c_int]),
    (_u32.SetWindowPos, wt.BOOL, [wt.HWND, wt.HWND] + [ctypes.c_int] * 4 + [wt.UINT]),
    (_u32.GetWindowPlacement, wt.BOOL, [wt.HWND, ctypes.POINTER(WINDOWPLACEMENT)]),
    (_u32.SetWindowPlacement, wt.BOOL, [wt.HWND, ctypes.POINTER(WINDOWPLACEMENT)]),
    (_u32.GetDpiForWindow, wt.UINT, [wt.HWND]),
    (_u32.GetClassNameW, ctypes.c_int, [wt.HWND, wt.LPWSTR, ctypes.c_int]),
    (_u32.GetWindowTextW, ctypes.c_int, [wt.HWND, wt.LPWSTR, ctypes.c_int]),
    (_u32.GetWindowThreadProcessId, wt.DWORD, [wt.HWND, ctypes.POINTER(wt.DWORD)]),
    (_u32.GetWindowRect, wt.BOOL, [wt.HWND, ctypes.POINTER(wt.RECT)]),
    (_u32.GetDC, wt.HDC, [wt.HWND]),
    (_u32.ReleaseDC, ctypes.c_int, [wt.HWND, wt.HDC]),
    (_u32.PrintWindow, wt.BOOL, [wt.HWND, wt.HDC, wt.UINT]),
    (_gdi.CreateCompatibleDC, wt.HDC, [wt.HDC]),
    (_gdi.CreateCompatibleBitmap, wt.HBITMAP, [wt.HDC, ctypes.c_int, ctypes.c_int]),
    (_gdi.SelectObject, wt.HGDIOBJ, [wt.HDC, wt.HGDIOBJ]),
    (_gdi.DeleteObject, wt.BOOL, [wt.HGDIOBJ]),
    (_gdi.DeleteDC, wt.BOOL, [wt.HDC]),
    (_gdi.GetDIBits, ctypes.c_int, [wt.HDC, wt.HBITMAP, wt.UINT, wt.UINT,
                                    ctypes.c_void_p, ctypes.c_void_p, wt.UINT]),
    (_k32.OpenProcess, wt.HANDLE, [wt.DWORD, wt.BOOL, wt.DWORD]),
    (_k32.QueryFullProcessImageNameW, wt.BOOL, [wt.HANDLE, wt.DWORD, wt.LPWSTR,
                                                ctypes.POINTER(wt.DWORD)]),
    (_k32.CloseHandle, wt.BOOL, [wt.HANDLE]),
]:
    _fn.restype, _fn.argtypes = _res, _args


class WeChatError(RuntimeError):
    pass


# What a UIA call raises when the window or element it reads has gone: uiautomation's
# own LookupError after its search timeout, or a COM error from a stale element.
UIA_ERRORS = (WeChatError, LookupError, COMError)


def describe_error(e):
    if isinstance(e, COMError):
        code = e.args[0] if e.args else None
        return (f'WeChat did not answer UI Automation (COM error {code}): it may be busy, or the '
                f'window or message it was reading has gone. Wait a few seconds and try again; '
                f'if it keeps failing, check that the chat window is still open.')
    return str(e) or type(e).__name__


# ---------------------------------------------------------------- windows
#
# Windows are found by Win32 enumeration and read from their handle, as in
# line-bridge: a search from the UIA root misses windows on other virtual desktops.

_exe_cache = {}


def _exe_name(pid):
    if pid not in _exe_cache:
        name = ''
        h = _k32.OpenProcess(0x1000, False, pid)            # PROCESS_QUERY_LIMITED_INFORMATION
        if h:
            buf, size = ctypes.create_unicode_buffer(520), wt.DWORD(520)
            if _k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
                name = buf.value.rsplit('\\', 1)[-1]
            _k32.CloseHandle(h)
        _exe_cache[pid] = name
    return _exe_cache[pid]


def _is_wechat(hwnd):
    pid = wt.DWORD()
    _u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return _exe_name(pid.value).lower() in EXES


def _wechat_hwnds():
    """(hwnd, title) of WeChat's visible top-level Qt windows, topmost first."""
    found = []

    def cb(h, _):
        if not _u32.IsWindowVisible(h):
            return True
        cls = ctypes.create_unicode_buffer(128)
        _u32.GetClassNameW(h, cls, 128)
        if not (cls.value.startswith('Qt') and cls.value.endswith('QWindowIcon')) or not _is_wechat(h):
            return True
        title = ctypes.create_unicode_buffer(512)
        _u32.GetWindowTextW(h, title, 512)
        found.append((h, title.value))
        return True

    _u32.EnumWindows(_WNDENUMPROC(cb), 0)
    return found


def find_windows(uia_class, title=None):
    out = []
    for h, t in _wechat_hwnds():
        if title is None or t == title:
            c = auto.ControlFromHandle(h)
            if c and c.ClassName == uia_class:
                out.append(c)
    return out


def main_window():
    wins = find_windows(MAIN_CLASS)
    if not wins:
        raise WeChatError('WeChat main window not found - is WeChat running, logged in, and not '
                          'closed to the tray?')
    if len(wins) > 1:
        raise WeChatError(f'{len(wins)} WeChat main windows are open (several accounts?); '
                          f'refusing to guess')
    return wins[0]


class shown:
    """Keep a window drawn inside the block, without activating it.

    A minimized window has nothing to capture and ignores the wheel. It is put
    behind every other window, restored there, and minimized again at the end
    with its placement (a maximized window stays maximized when next opened). If
    the user has brought it to the front meanwhile, it is left as they have it.
    """

    def __init__(self, win):
        self.hwnd = win.NativeWindowHandle

    def __enter__(self):
        self.saved = None
        if _u32.IsIconic(self.hwnd):
            wp = WINDOWPLACEMENT(length=ctypes.sizeof(WINDOWPLACEMENT))
            _u32.GetWindowPlacement(self.hwnd, ctypes.byref(wp))
            self.saved = wp
            _u32.SetWindowPos(self.hwnd, HWND_BOTTOM, 0, 0, 0, 0, SWP_QUIET)
            _u32.ShowWindow(self.hwnd, SW_SHOWNOACTIVATE)
            _u32.SetWindowPos(self.hwnd, HWND_BOTTOM, 0, 0, 0, 0, SWP_QUIET)
            time.sleep(0.3)
        return self

    def __exit__(self, *exc):
        if self.saved is not None and _u32.GetForegroundWindow() != self.hwnd:
            self.saved.showCmd = SW_SHOWMINNOACTIVE
            _u32.SetWindowPlacement(self.hwnd, ctypes.byref(self.saved))
        return False


# ---------------------------------------------------------------- finding and opening chats

def session_list(main):
    lst = main.ListControl(AutomationId='session_list')
    if not lst.Exists(1):
        raise WeChatError('chat list not found - is the chats tab (the speech bubble) selected in '
                          'the main window?')
    return lst


def row_name(ctrl):
    aid = ctrl.AutomationId
    return aid[len(ROW_PREFIX):] if aid.startswith(ROW_PREFIX) else None


Row = namedtuple('Row', 'rid cls name raw top bottom ctrl')


def read_rows(lst):
    """The chat-list rows on screen, top first."""
    out = []
    for c in lst.GetChildren():
        name = row_name(c)
        if name is not None:
            r = c.BoundingRectangle
            out.append(Row(tuple(c.GetRuntimeId()), 'row', name, c.Name, r.top, r.bottom, c))
    return out


def _places(rows):
    return [key(r) + (r.top,) for r in rows]


def rows_to_top(main, lst, timeout=20):
    """Scroll the chat list up until it stops moving.

    One long burst does not get there: WeChat animates the scrolling and drops
    most of a fast burst (200 notches moved the list by about 7 rows).
    """
    deadline = time.time() + timeout
    before = None
    while time.time() < deadline:
        now = _places(read_rows(lst))
        if now == before:
            return
        before = now
        post_wheel(main, lst, 10)
        time.sleep(0.35)


def walk_rows(main, lst, limit=0, timeout=60):
    """(rows from the top of the chat list, whether its end was reached).

    Only the rows on screen are in the tree, so the list is scrolled down a part
    of a screen at a time. Rows are joined by position, not by name: two chats may
    have the same name. The caller scrolls to the top before and after.
    """
    deadline = time.time() + timeout
    rows = screen = read_rows(lst)
    still, notches = 0, 4
    while not (limit and len(rows) >= limit):
        if time.time() >= deadline:
            return rows, False
        post_wheel(main, lst, -notches)
        time.sleep(0.3)
        now = read_rows(lst)
        if _places(now) == _places(screen):
            still += 1
            if still >= 2:
                return rows, True
            continue
        still = 0
        move, pairs = in_common(screen, now, -1)
        if move is None:                                      # went too far: back, and slower
            if notches == 1:
                raise WeChatError('the chat list changed while it was being read; try again')
            post_wheel(main, lst, notches)
            time.sleep(0.4)
            notches = 1
            screen = read_rows(lst)
            continue
        rows = rows + now[pairs[-1][1] + 1:]
        screen = now
    return rows, False


def _row_visible(lst, row):
    v = lst.BoundingRectangle
    return v.top <= (row.top + row.bottom) // 2 < v.bottom


def open_chat(name, timeout=5):
    """Open chat `name` in its own window by double-clicking its chat-list row.

    Reads the whole chat list first: two chats can have the same name, and title
    and header would then match for the wrong one.
    """
    main = main_window()
    lst = session_list(main)
    with shown(main):
        try:
            rows_to_top(main, lst)
            for _ in range(3):
                first = [r.name for r in read_rows(lst)]
                rows, ended = walk_rows(main, lst)
                rows_to_top(main, lst)
                # A chat that gets a message meanwhile moves to the top, past the scan.
                if [r.name for r in read_rows(lst)] == first:
                    break
            else:
                raise WeChatError('the chat list keeps changing while it is being read; try again')
            hits = sum(r.name == name for r in rows)
            if hits > 1:
                raise WeChatError(f'{hits} chats are called {name!r}; refusing to guess. Ask the user '
                                  f'to give one of them a remark name.')
            if hits and not ended:
                raise WeChatError(f'the chat list is too long to make sure that only one chat is '
                                  f'called {name!r}. Ask the user to double-click the chat, so that '
                                  f'it opens in its own window.')
            if not hits:
                raise WeChatError(f'no chat named {name!r} in the chat list (use the name exactly as '
                                  f'the list shows it, remark names included). Or ask the user to '
                                  f'double-click the chat so that it opens in its own window.'
                                  + ('' if ended else ' The list is long and was not read to its end.'))
            for _ in range(200):
                row = next((r for r in read_rows(lst) if r.name == name and _row_visible(lst, r)), None)
                if row:
                    _double_click(main, row.ctrl)
                    time.sleep(0.5)
                    break
                post_wheel(main, lst, -2)
                time.sleep(0.2)
        finally:
            _quietly(rows_to_top, main, lst)
    deadline = time.time() + timeout
    while time.time() < deadline:
        wins = find_windows(CHAT_CLASS, name)
        if wins and chat_header(wins[0], name):
            time.sleep(0.5)                                   # let the messages come in
            return wins[0]
        time.sleep(0.2)
    raise WeChatError(f'chat window for {name!r} did not open')


def _quietly(fn, *args):
    """Clean-up that must not hide the error it cleans up after."""
    try:
        return fn(*args)
    except UIA_ERRORS:
        return None


def refuse_same_name(name):
    """Refuse when the rows on screen in the main window show two chats called `name`."""
    try:
        rows = read_rows(session_list(main_window()))
    except UIA_ERRORS:                                        # closed to the tray, or another tab
        return
    if sum(r.name == name for r in rows) > 1:
        raise WeChatError(f'several chats are called {name!r}; refusing to guess')


def chat_window(name, open_if_missing=True):
    wins = find_windows(CHAT_CLASS, name)
    if len(wins) > 1:
        raise WeChatError(f'{len(wins)} chat windows are titled {name!r}; refusing to guess')
    if wins:
        return wins[0]
    if not open_if_missing:
        raise WeChatError(f'no open chat window for {name!r}')
    return open_chat(name)


COUNT_RE = re.compile(r'\s*[(（](\d+)[)）]$')


def header_kind(label, bar_class, name):
    """What the title bar says about chat `name`: {'group': bool[, 'members']}, or None.

    A 1:1 chat's bar is ChatTitleBarChatSingleView (seen). Any other class, or a
    "(N)" member count after the name, is taken for a group (not seen yet).
    """
    m = COUNT_RE.search(label)
    counted = bool(m) and label[:m.start()] == name
    if label != name and not counted:
        return None
    out = {'group': counted or (bool(bar_class) and 'Single' not in bar_class)}
    if counted:
        out['members'] = int(m.group(1))
    return out


def chat_header(win, name):
    label, bar = None, ''
    for c, _ in auto.WalkControl(win, maxDepth=24):
        if c.ClassName.startswith('mmui::ChatTitleBarChat'):
            bar = c.ClassName
        if c.AutomationId.endswith('.current_chat_name_label'):
            label = c.Name
            break
    return header_kind(label, bar, name) if label is not None else None


def message_list(win):
    lst = win.ListControl(AutomationId='chat_message_list')
    if not lst.Exists(2):
        raise WeChatError('message list not found in the chat window')
    return lst


def message_box(win):
    edit = win.EditControl(AutomationId='chat_input_field')
    if not edit.Exists(2):
        raise WeChatError('message box not found in the chat window')
    return edit


# ---------------------------------------------------------------- input
#
# Posted messages only. UIA SetValue / SetFocus are never called: in Qt they give
# the box focus first, which activates the window (measured on LINE).

def _lparam(x, y):
    return (y & 0xFFFF) << 16 | (x & 0xFFFF)


def _client_point(win, ctrl):
    """Centre of `ctrl` in client coordinates.

    Relative to the window's own UIA rectangle, not ScreenToClient: a minimized
    window keeps its UIA rectangles while Windows places it at -32000.
    """
    w, r = win.BoundingRectangle, ctrl.BoundingRectangle
    return r.xcenter() - w.left, r.ycenter() - w.top


def _post_mouse(win, ctrl, steps):
    lp = _lparam(*_client_point(win, ctrl))
    for msg, wp in [(WM_MOUSEMOVE, 0)] + steps:
        _u32.PostMessageW(win.NativeWindowHandle, msg, wp, lp)
        time.sleep(0.03)


def post_click(win, ctrl):
    _post_mouse(win, ctrl, [(WM_LBUTTONDOWN, 1), (WM_LBUTTONUP, 0)])
    time.sleep(0.15)


def _double_click(win, ctrl):
    _post_mouse(win, ctrl, [(WM_LBUTTONDOWN, 1), (WM_LBUTTONUP, 0),
                            (WM_LBUTTONDBLCLK, 1), (WM_LBUTTONUP, 0)])


def post_key(win, vk):
    hwnd = win.NativeWindowHandle
    _u32.PostMessageW(hwnd, WM_KEYDOWN, vk, 1)
    time.sleep(0.004)
    _u32.PostMessageW(hwnd, WM_KEYUP, vk, 0xC0000001)


def post_text(win, text):
    hwnd = win.NativeWindowHandle
    for i, ch in enumerate(text.replace('\n', LINE_BREAK)):
        _u32.PostMessageW(hwnd, WM_CHAR, ord(ch), 1)
        if i % 4 == 3:
            time.sleep(0.01)


def _wheel_point(hwnd, r):
    """A screen point in rectangle `r` where the wheel reaches window `hwnd`.

    Qt gives a wheel message to WeChat's own window under the point, whichever
    window it was posted to. So the point must not lie on another WeChat window;
    other programs' windows do not matter.
    """
    for fy in (0.5, 0.25, 0.75, 0.1, 0.9):
        for fx in (0.35, 0.65, 0.1, 0.9):
            x, y = r.left + int(r.width() * fx), r.top + int(r.height() * fy)
            top = _u32.WindowFromPoint(wt.POINT(x, y))
            root = _u32.GetAncestor(top, GA_ROOT) if top else None
            if not root or root == hwnd or not _is_wechat(root):
                return x, y
    raise WeChatError('the list is covered by another WeChat window, so it cannot be scrolled - '
                      'ask the user to move the two windows apart')


def post_wheel(win, ctrl, notches, gap=0.02):
    """Scroll over `ctrl`; positive notches scroll up. The window must not be minimized."""
    hwnd = win.NativeWindowHandle
    lp = _lparam(*_wheel_point(hwnd, ctrl.BoundingRectangle))
    step = 120 if notches > 0 else -120
    for _ in range(abs(notches)):
        _u32.PostMessageW(hwnd, WM_MOUSEWHEEL, (step & 0xFFFF) << 16, lp)
        time.sleep(gap)


# ---------------------------------------------------------------- capture

class _BIH(ctypes.Structure):
    _fields_ = [('biSize', wt.DWORD), ('biWidth', wt.LONG), ('biHeight', wt.LONG),
                ('biPlanes', wt.WORD), ('biBitCount', wt.WORD), ('biCompression', wt.DWORD),
                ('biSizeImage', wt.DWORD), ('biXPelsPerMeter', wt.LONG),
                ('biYPelsPerMeter', wt.LONG), ('biClrUsed', wt.DWORD), ('biClrImportant', wt.DWORD)]


def capture_window(hwnd):
    """PrintWindow the whole window (works behind other windows, not when minimized)."""
    if _u32.IsIconic(hwnd):
        raise WeChatError('the window was minimized while it was being read; try again')
    r = wt.RECT()
    _u32.GetWindowRect(hwnd, ctypes.byref(r))
    w, h = r.right - r.left, r.bottom - r.top
    screen = _u32.GetDC(None)
    dc = _gdi.CreateCompatibleDC(screen)
    bmp = _gdi.CreateCompatibleBitmap(screen, w, h)
    old = _gdi.SelectObject(dc, bmp)
    try:
        if not _u32.PrintWindow(hwnd, dc, PW_RENDERFULLCONTENT):
            raise WeChatError('PrintWindow failed')
        bih = _BIH(biSize=ctypes.sizeof(_BIH), biWidth=w, biHeight=-h, biPlanes=1, biBitCount=32)
        buf = ctypes.create_string_buffer(w * h * 4)
        _gdi.GetDIBits(dc, bmp, 0, h, buf, ctypes.byref(bih), 0)
    finally:
        _gdi.SelectObject(dc, old)
        _gdi.DeleteObject(bmp)
        _gdi.DeleteDC(dc)
        _u32.ReleaseDC(None, screen)
    return (r.left, r.top, w, h), buf.raw


def write_png(path, bgra, width, box):
    """Write the `box` (x0, y0, x1, y1) of a BGRA buffer `width` pixels wide as an RGB PNG."""
    x0, y0, x1, y1 = box
    rows = []
    for y in range(y0, y1):
        px = bgra[(y * width + x0) * 4:(y * width + x1) * 4]
        rgb = bytearray(len(px) // 4 * 3)
        rgb[0::3], rgb[1::3], rgb[2::3] = px[2::4], px[1::4], px[0::4]
        rows.append(b'\x00' + bytes(rgb))

    def chunk(kind, data):
        return (struct.pack('>I', len(data)) + kind + data
                + struct.pack('>I', zlib.crc32(kind + data) & 0xFFFFFFFF))

    with open(path, 'wb') as f:
        f.write(b'\x89PNG\r\n\x1a\n'
                + chunk(b'IHDR', struct.pack('>IIBBBBB', x1 - x0, y1 - y0, 8, 2, 0, 0, 0))
                + chunk(b'IDAT', zlib.compress(b''.join(rows), 6))
                + chunk(b'IEND', b''))


# Where the avatar sits in a message item, in pixels at 100% scaling, measured at
# 125%: 22-58 from the list's edge, 8-44 below the item's top. The bubble starts
# at 66 and does not reach the other side's avatar column.
AVATAR_X = (24, 56)
AVATAR_Y = (10, 42)
MARGIN_X = 14                                   # plain background, clear of a scroll bar at the edge


def avatar_side(bgra, width, x0, x1, y0, y1, scale):
    """'in' (avatar on the left), 'out' (on the right) or 'unknown' for one message item.

    `x0`..`x1` is the list's width and `y0`..`y1` the visible part of the item's
    avatar rows, in buffer pixels. Compares how much of each avatar column differs
    from the plain background, so it does not depend on the light or dark theme.
    """
    if y1 - y0 < 8 * scale or min(x0, y0) < 0 or x1 > width or y1 * width * 4 > len(bgra):
        return 'unknown'
    m = int(MARGIN_X * scale)
    a, b = int(AVATAR_X[0] * scale), int(AVATAR_X[1] * scale)

    def ink(left, right, edge):
        hits = total = 0
        for y in range(y0, y1, 2):
            i = (y * width + edge) * 4
            bg = bgra[i:i + 3]
            for x in range(left, right, 2):
                j = (y * width + x) * 4
                total += 1
                hits += any(abs(bgra[j + k] - bg[k]) > 2 for k in range(3))
        return hits / total if total else 0

    left, right = ink(x0 + a, x0 + b, x0 + m), ink(x1 - b, x1 - a, x1 - 1 - m)
    hi, lo = max(left, right), min(left, right)
    if hi < 0.1 or lo > hi / 4:
        return 'unknown'
    return 'in' if left > right else 'out'


# ---------------------------------------------------------------- reading the message list

Item = namedtuple('Item', 'rid cls name top bottom')


def key(it):
    """Identity while an item stays on screen; ids are reused once it has left."""
    return it.rid, it.name


def read_items(lst):
    """The message items on screen, oldest first."""
    for attempt in range(3):
        try:
            out = []
            for c in lst.GetChildren():
                r = c.BoundingRectangle
                out.append(Item(tuple(c.GetRuntimeId()), c.ClassName, c.Name, r.top, r.bottom))
            return out
        except (COMError, LookupError):             # an item went away while it was being read
            if attempt == 2:
                raise
            time.sleep(0.1)


def read_loaded(lst, timeout=2.0):
    """read_items, waiting for a window that has just opened to fill in its messages."""
    deadline = time.time() + timeout
    while True:
        items = read_items(lst)
        if items or time.time() >= deadline:
            return items
        time.sleep(0.2)


def at_bottom(items, view):
    return not items or items[-1].bottom <= view.bottom + 1


def _sides(win, lst, items):
    view = lst.BoundingRectangle
    hwnd = win.NativeWindowHandle
    scale = _u32.GetDpiForWindow(hwnd) / 96
    (wx, wy, ww, wh), bgra = capture_window(hwnd)
    out = {}
    for it in items:
        if it.cls == PLAIN_ITEM:
            continue
        y0 = max(it.top + int(AVATAR_Y[0] * scale), view.top)
        y1 = min(it.top + int(AVATAR_Y[1] * scale), view.bottom)
        out[key(it)] = avatar_side(bgra, ww, view.left - wx, view.right - wx, y0 - wy, y1 - wy, scale)
    return out


def snapshot(win, lst, tries=8):
    """(items on screen, {item key: 'in' / 'out' / 'unknown'}).

    The capture may lag behind the tree, and an old frame would put a message on
    the wrong side. So two rounds 0.12 s apart must agree on items and sides.
    """
    last = None
    for _ in range(tries):
        items = read_items(lst)
        got = (items, _sides(win, lst, items))
        if got == last:
            return got
        last = got
        time.sleep(0.12)
    return last[0], {k: 'unknown' for k in last[1]}


def settle(lst, before=None, timeout=1.2):
    """Read items until two reads agree - and differ from `before`, if there is time."""
    deadline = time.time() + timeout
    last = read_items(lst)
    while time.time() < deadline:
        time.sleep(0.08)
        items = read_items(lst)
        if items == last and items != before:
            return items
        last = items
    return last


def to_bottom(win, lst, timeout=30):
    deadline = time.time() + timeout
    items = read_items(lst)
    # Already there, as a rule: a few notches that move nothing show it.
    notches = 3 if at_bottom(items, lst.BoundingRectangle) else 40
    while time.time() < deadline:
        post_wheel(win, lst, -notches, gap=0.001)
        now = settle(lst, items, timeout=0.35)
        if now == items and at_bottom(now, lst.BoundingRectangle):
            return True
        items, notches = now, 40
    return False


def in_common(prev, cur, sign, expect=None):
    """The items two reads of a list have in common: (distance moved, [(index in prev, in cur)]).

    `sign` is 1 when the items can only have moved down since `prev` (scrolled up),
    -1 when only up. Ids alone do not tell: one that has left the screen can come
    straight back for another item with the same text, and when WeChat loads a page
    of older messages it deals out all ids anew. So a distance counts only if every
    item that should then be on both screens is there, with the same text. Among
    such distances, the one most ids agree with wins, then the one nearest to
    `expect` (what the same wheel step moved before), then the one with the most
    items. Returns (None, []) when there is none.
    """
    def same(a, b):
        return a.cls == b.cls and (a.name == b.name or a.cls == PLAIN_ITEM)      # separators change

    def pairs_at(move):
        pairs, used = [], set()
        for j, c in enumerate(cur):
            at = c.top - sign * move                          # where it was in `prev`
            i = next((i for i, q in enumerate(prev) if abs(q.top - at) <= 2 and same(q, c)), None)
            if i is not None:
                pairs.append((i, j))
                used.add(i)
            elif c.cls != PLAIN_ITEM and prev[0].top - 2 <= at <= prev[-1].top + 2:
                return []
        for i, q in enumerate(prev):
            at = q.top + sign * move
            if i not in used and q.cls != PLAIN_ITEM and cur[0].top - 2 <= at <= cur[-1].top + 2:
                return []
        return pairs

    if not prev or not cur:
        return None, []
    votes = {}
    for q in prev:
        for c in cur:
            if q.cls == c.cls and q.name == c.name:
                move = (c.top - q.top) * sign
                if move >= -2:
                    votes[move] = votes.get(move, 0) + (q.rid == c.rid)
    best = None
    for move, ids in votes.items():
        pairs = pairs_at(move)
        if pairs:
            off = abs(move - expect) if expect is not None else 0
            if not ids and len(pairs) < 2 and (expect is None or off > 5 + expect // 10):
                continue                                      # one equal text proves nothing
            rank = (ids, -off, len(pairs), -move)
            if best is None or rank > best[0]:
                best = (rank, move, pairs)
    return (max(best[1], 0), best[2]) if best else (None, [])


def merge_up(acc, cur, expect=None):
    """Put `cur`, read after scrolling up, in front of `acc`, the previous screen (rows [item, side]).

    Returns the distance moved, or None when the screens cannot be joined.
    """
    prev, now = [r[0] for r in acc], [r[0] for r in cur]
    move, pairs = in_common(prev, now, 1, expect)
    if move is None:
        # Heights can change while pictures load. Then the end of `cur` must repeat the
        # start of `acc`, two items or more, in one way only.
        runs = [n for n in range(2, min(len(prev), len(now)) + 1)
                if names_of(now[-n:]) == names_of(prev[:n])]
        if len(runs) != 1:
            return None
        n = runs[0]
        move, pairs = max(now[-n].top - prev[0].top, 0), [(i, len(now) - n + i) for i in range(n)]
    for i, j in pairs:
        if acc[i][1] == 'unknown':
            acc[i][1] = cur[j][1]
    acc[:0] = cur[:pairs[0][1]]
    return move


def collect(win, want=0, until=None, timeout=60, stay=False):
    """Messages from the bottom up: (rows [item, side] oldest first, reached the start).

    Stops at `want` items, or when `until(rows)` is true, or at the start of the
    history. The window must be drawn (`shown`). Scrolls back to the bottom at the
    end, also after an error, unless `stay`.

    A message sent meanwhile makes WeChat jump to the bottom. Two screens that cannot
    be joined therefore mean starting over, a few times; after that, a row of class
    'gap' stands between them, and messages may be missing or repeated there.
    """
    lst = message_list(win)
    done = False
    try:
        out = _collect(win, lst, want, until, time.time() + timeout)
        done = True
        return out
    finally:
        if not done:
            _quietly(to_bottom, win, lst)
        elif not stay:
            to_bottom(win, lst)


RESTARTS = 3


def _collect(win, lst, want, until, deadline, restarts=RESTARTS):
    to_bottom(win, lst)
    items, sides = snapshot(win, lst)
    acc = [[it, sides.get(key(it))] for it in items]
    screen, notches, still, per_notch, moved = acc, 2, 0, 0, {}
    while time.time() < deadline:
        # The top item may be cut off above its avatar; the next step shows its side.
        whole = len(acc) - (bool(acc) and acc[0][1] == 'unknown')
        if (want and whole >= want) or (until and until(acc)):
            return acc, False
        post_wheel(win, lst, notches)
        now = settle(lst, items)
        if now == items:
            still += 1                                        # the start, or still loading
            if still >= 3:
                return acc, True
            continue
        still = 0
        items, sides = snapshot(win, lst)
        jumped = at_bottom(items, lst.BoundingRectangle)
        if jumped:
            # After a step up, either the last item just happens to end where the view
            # does, or a message was sent meanwhile and WeChat jumped to the bottom.
            # Then nothing is further down; and joining the screens could go wrong,
            # as the new message may have the id and text of an earlier one.
            post_wheel(win, lst, -1)
            below = settle(lst, items, timeout=0.6)
            if below != items:
                post_wheel(win, lst, 1)
                settle(lst, below)
                items, sides = snapshot(win, lst)
                jumped = False
        cur = [[it, sides.get(key(it))] for it in items]
        # Match against the previous screen only: an id is reused after its item
        # has scrolled away.
        before = list(screen)
        move = None if jumped else merge_up(before, cur, moved.get(notches))
        if move is None and restarts:
            return _collect(win, lst, want, until, deadline, restarts - 1)
        if move is None:
            acc = cur + [[Item(None, 'gap', '', 0, 0), None]] + acc
            notches = 1
        else:
            acc = before[:len(before) - len(screen)] + acc
            # Next time, move by about 60% of the view, so that the screens overlap.
            moved[notches] = move
            per_notch = max(per_notch, move / notches)
            view = lst.BoundingRectangle
            notches = max(1, min(10, int(0.6 * (view.bottom - view.top) / per_notch))) if per_notch else 2
        screen = cur
    return acc, False


# ---------------------------------------------------------------- messages

_CLOCK = r'(?:(?:凌晨|清晨|早上|上午|中午|下午|傍晚|晚上)\s*)?\d{1,2}:\d{2}(?:\s?[AP]M)?'
_DAY = (r'(?:今天|昨天|前天|Today|Yesterday|(?:星期|週|周)[一二三四五六日天]|'
        r'(?:Mon|Tues|Wednes|Thurs|Fri|Satur|Sun)day|'
        r'(?:\d{2,4}[年/.-]\s?)?\d{1,2}[月/.-]\s?\d{1,2}日?)')
TIME_RE = re.compile(rf'^(?:{_DAY}\s*)?{_CLOCK}$')
ROW_TIME_RE = re.compile(rf'^(?:{_DAY}|(?:{_DAY}\s*)?{_CLOCK})$')
UNREAD_RE = re.compile(r'^\[(\d+)\s?(?:則|条|條)\]\s*')


def parse_item(cls, name, side, chat, group=False):
    if cls == 'gap':
        return {'kind': 'gap', 'text': 'messages may be missing or repeated here'}
    if cls == PLAIN_ITEM:
        return {'kind': 'time' if TIME_RE.match(name) else 'system', 'text': name}
    side = side or 'unknown'
    msg = {'kind': 'message', 'dir': side,
           'sender': 'me' if side == 'out' else chat if side == 'in' and not group else None,
           'text': name}
    if cls != TEXT_ITEM:
        msg['class'] = cls.replace('mmui::', '')      # a photo, sticker, file, call...: use shot
    return msg


def with_times(msgs):
    """Copy the last time separator onto each following message as 'time'."""
    at = None
    for m in msgs:
        if m['kind'] == 'time':
            at = m['text']
        elif at and m['kind'] != 'gap':
            m['time'] = at
    return msgs


def parse_row(name, raw):
    """A chat-list row's accessible name: name, preview, time - one per line."""
    rest = raw[len(name):] if raw.startswith(name) else raw
    lines = rest.strip('\n').split('\n')
    row = {'name': name}
    if ROW_TIME_RE.match(lines[-1].strip()):
        row['time'] = lines.pop().strip()
    text = '\n'.join(lines).strip()
    m = UNREAD_RE.match(text)
    if m:
        row['unread'], text = int(m.group(1)), text[m.end():]
    if text:
        row['preview'] = text
    return row


# What this tool sent in the last hour, as hashes. `watch` uses it to mark a message
# whose side could not be read and that may be the user's own.
SENT_LOG = os.path.join(tempfile.gettempdir(), 'wechat_uia_sent.json')
SENT_TTL = 3600


def _sent_hash(chat, text):
    return hashlib.sha256(f'{chat}\0{text.strip()}'.encode('utf-8', 'surrogatepass')).hexdigest()


def _read_sent_log():
    try:
        with open(SENT_LOG, encoding='utf-8') as f:
            entries = json.load(f)
    except (OSError, ValueError):
        return []
    now = time.time()
    return [e for e in entries if isinstance(e, dict) and 'h' in e and now - e.get('t', 0) < SENT_TTL]


def _write_json(path, obj):
    """Replace a small JSON file. Failing to is reported, never raised: another process may hold it."""
    tmp = f'{path}.{os.getpid()}.tmp'
    error = None
    for _ in range(5):
        try:
            with open(tmp, 'w', encoding='utf-8') as f:
                json.dump(obj, f, ensure_ascii=False)
            os.replace(tmp, path)
            return True
        except OSError as e:
            error = e
            time.sleep(0.05)
    sys.stderr.write(f'could not write {path}: {error}\n')
    try:
        os.remove(tmp)
    except OSError:
        pass
    return False


def log_sent(chat, text):
    _write_json(SENT_LOG, _read_sent_log()[-49:] + [{'h': _sent_hash(chat, text), 't': time.time()}])


def recently_sent(chat, text):
    return _sent_hash(chat, text) in {e.get('h') for e in _read_sent_log()}


def _md_cell(s):
    s = s.replace('\\', '\\\\').replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')
    for ch in '|*_`[]':
        s = s.replace(ch, '\\' + ch)
    return s.replace('\r', '').replace('\n', '<br>')


def to_markdown(chat, msgs):
    out = [f'## {chat}', '', '| 誰 | 內容 |', '| --- | --- |']
    for m in msgs:
        if m['kind'] == 'time':
            out.append(f'| | **{m["text"]}** |')
        elif m['kind'] != 'message':
            out.append(f'| | *{_md_cell(m["text"])}* |')
        else:
            who = {'out': '我', 'unknown': '？'}.get(m['dir']) or m['sender'] or '（群組成員）'
            text = _md_cell(m['text'])
            if 'class' in m:
                text = f'*（{m["class"]}）* {text}'
            out.append(f'| {_md_cell(who)} | {text} |')
    return '\n'.join(out) + '\n'


# ---------------------------------------------------------------- send

def _require_header(win, name):
    header = chat_header(win, name)
    if not header:
        raise WeChatError(f'the chat header does not show {name!r}')
    return header


def check_text(text):
    """Line breaks normalised; raises for what posted typing cannot put in the box."""
    text = text.replace('\r\n', '\n').replace('\r', '\n')
    if not text.strip():
        raise WeChatError('text must not be empty')
    big = sorted({c for c in text if ord(c) > 0xFFFF})
    if big:
        raise WeChatError(f'WeChat drops these characters when typed: {" ".join(big)} - leave them '
                          f'out, or use a WeChat code such as [微笑], which it shows as '
                          f'an emoji')
    odd = sorted({c for c in text if c != '\n' and (ord(c) < 32 or ord(c) == 127)})
    if odd:
        raise WeChatError(f'control characters cannot be typed: {odd!r}')
    return text


def wait_value(vp, want, timeout=3.0):
    deadline = time.time() + timeout
    while True:
        got = vp.Value
        if got == want or time.time() >= deadline:
            return got
        time.sleep(0.05)


def erase_box(win, vp):
    """Empty the box with posted Backspace, then Delete for anything after the caret."""
    for vk in (VK_BACK, VK_DELETE):
        n = len(vp.Value)
        if n:
            for _ in range(n + 2):
                post_key(win, vk)
            wait_value(vp, '', 1.5)
    return vp.Value


def _ours(got, text):
    """Whether everything in the box can be from typing `text` (some characters may be missing)."""
    rest = iter(text)
    return all(ch in rest for ch in got)


def stage(name, text):
    """Type `text` into the empty message box of chat `name` without sending."""
    text = check_text(text)
    win = chat_window(name)
    _require_header(win, name)
    refuse_same_name(name)
    edit = message_box(win)
    vp = edit.GetValuePattern()
    if vp.Value != '':
        raise WeChatError(f'message box is not empty ({vp.Value[:40]!r}); refusing to overwrite')
    try:
        # The box usually has the window's input focus already. The first character
        # shows whether it does; only if not, click the box.
        post_text(win, text[0])
        if wait_value(vp, text[0], 0.8) == '':
            post_click(win, edit)
            post_text(win, text[0])
            wait_value(vp, text[0], 0.8)
        if vp.Value == text[0]:
            post_text(win, text[1:])
        got = wait_value(vp, text, 3 + len(text) / 100)
        if got == text:
            return text
        # Erase only what this call typed: the user may have been typing too.
        left = erase_box(win, vp) if got and _ours(got, text) else got
    except UIA_ERRORS as e:
        raise WeChatError(f'typing was interrupted and nothing was sent, but the message box may '
                          f'still hold part of the text - tell the user. {describe_error(e)}') from e
    raise WeChatError(f'message box held {got[:40]!r} after typing, not the text; nothing was sent'
                      + ('' if left == '' else f'. It still holds {left[:40]!r} - tell the user'))


def _same_text(a, b):
    return a.strip() == b.strip()


def find_sent(before, now, text):
    """Index in `now` of the bubble for `text` sent after `before` was read, or None."""
    old = {key(it) for it in before}
    for i in range(len(now) - 1, -1, -1):
        it = now[i]
        if it.cls != PLAIN_ITEM and _same_text(it.name, text):
            # An id can be reused by a new bubble with the same text; then the
            # layout has changed and the bubble is the last message.
            if key(it) not in old or (now != before and
                                      all(n.cls == PLAIN_ITEM for n in now[i + 1:])):
                return i
            return None
    return None


def commit(name, text, timeout=8):
    """Press Enter in chat `name` if the box holds exactly `text`; wait for the bubble."""
    text = check_text(text)
    win = chat_window(name, open_if_missing=False)
    group = _require_header(win, name)['group']
    refuse_same_name(name)
    vp = message_box(win).GetValuePattern()
    lst = message_list(win)
    before = read_items(lst)
    if vp.Value == text:
        log_sent(name, text)                # before Enter: a watch may see the bubble first
    # Read the box last, right before Enter: the user may be typing in it.
    box = vp.Value
    if box != text:
        raise WeChatError(f'message box holds {box[:40]!r}, not the staged text; not sending')
    post_key(win, VK_RETURN)
    # From here the message may be out. No error may escape, and "nothing sent" needs
    # proof: the text still in the box, in reads at least 1 s apart, and no bubble.
    deadline = time.time() + timeout
    result = {'ok': False, 'chat': name, 'group': group, 'text': text}
    bubble = sent_at = held_since = held = error = None
    while time.time() < deadline:
        time.sleep(0.2)
        try:
            now = read_items(lst)
            i = find_sent(before, now, text)
            box = vp.Value                                    # after the items, so never older
        except Exception as e:
            box, held_since, error = None, None, describe_error(e)
            continue
        bubble = bubble or i is not None
        kept = box in (text, text + '\n')                     # the latter if Enter only breaks the line
        if i is not None and not kept:
            sent_at = sent_at or time.time()
            if time.time() - sent_at < 1.0:                   # a refusal note comes just after
                continue
            notes = [it.name for it in now[i + 1:]
                     if it.cls == PLAIN_ITEM and not TIME_RE.match(it.name)]
            return {**result, 'ok': True, **({'notes': notes} if notes else {})}
        held_since = (held_since or time.time()) if kept else None
        held = held_since is not None and time.time() - held_since >= 1.0
    if sent_at:                                               # seen, then unreadable or scrolled away
        return {**result, 'ok': True}
    if held and held_since is not None and not bubble:
        return {**result, 'box': box, 'unconfirmed': False,
                'why': 'Enter was not taken - nothing sent' if box == text else
                       'Enter only added a line break - nothing sent. WeChat may be set to send with '
                       'Ctrl+Enter; ask the user to set it to Enter'}
    return {**result, 'box': box, 'unconfirmed': True,
            'why': 'it may have been sent, but no matching bubble could be confirmed; read the chat '
                   'before sending again' + (f'. {error}' if box is None and error else '')}


def clear(name, text):
    win = chat_window(name, open_if_missing=False)
    vp = message_box(win).GetValuePattern()
    if vp.Value != text.replace('\r\n', '\n'):
        raise WeChatError(f'message box holds {vp.Value[:40]!r}, not that text; leaving it alone')
    return {'cleared': erase_box(win, vp) == ''}


# ---------------------------------------------------------------- new messages

TAIL = 6                            # how many messages are remembered to find the position again
CATCHUP = 200                       # give up looking for them after this many items


def names_of(items):
    return [(it.cls, it.name) for it in items]


def messages_of(rows):
    """[(row index, (cls, name))] of the messages among `rows` [item, side].

    Time separators and notes are left out: they are relabelled ("23:50" becomes
    "昨天 23:50"), inserted and replaced.
    """
    return [(i, (r[0].cls, r[0].name)) for i, r in enumerate(rows) if r[0].cls not in (PLAIN_ITEM, 'gap')]


def find_tail(tail, msgs):
    """(where `tail` begins in `msgs`, index just after its end, how many matched), or None.

    Up to two of the six may be missing: unsent or deleted since. Matching fewer
    is not enough: a short text ("ok") also occurs in older messages, and taking
    that for the position would report old messages as new. A `tail` shorter than
    TAIL was the whole chat, so it is looked for from the start; an empty one was a
    chat with no messages, and all of `msgs` came after it.
    """
    if not tail:
        return 0, 0, 0
    need = len(tail) - min(2, (len(tail) - 1) // 2)
    hits = []
    for p in range(len(msgs)):
        j = p
        for t in tail:
            if j < len(msgs) and msgs[j] == t:
                j += 1
        if j - p >= need:
            hits.append((p, j, j - p))
    if not hits:
        return None
    best = [h for h in hits if h[2] == max(n for _, _, n in hits)]
    return best[0] if len(tail) < TAIL else best[-1]


def after_tail(tail, msgs):
    """Index in `msgs` just after the last message of `tail`, or None if `tail` is not there."""
    hit = find_tail(tail, msgs)
    return hit and hit[1]


def rows_after(tail, rows):
    """The part of `rows` after `tail`, or None if `tail` is not in them."""
    msgs = messages_of(rows)
    n = after_tail(tail, [m for _, m in msgs])
    return None if n is None else rows[msgs[n - 1][0] + 1:] if n else rows


def new_on_screen(known, items):
    """Items after the last one of `known`, or None if that cannot be told from the screen.

    Both are whole screens read at the bottom of the list, tops relative to it. Ids
    must agree too, so that a repeated text ("1", "1") counts as new.
    """
    _, pairs = in_common(known, items, -1)
    pairs = [(i, j) for i, j in pairs if known[i].rid == items[j].rid]
    if len(pairs) < min(2, len(known)) or pairs[-1][0] != len(known) - 1:
        return None
    return items[pairs[-1][1] + 1:]


class Watched:
    """One watched chat: the last messages known, and what has come after them."""

    def __init__(self, name, tail=None):
        self.name, self.group = name, False
        self.tail = tail                # (cls, name) of the last messages; None: nothing known yet
        self.known = None               # the last screen, for its ids; None: go by `tail`
        self.started = False
        self.busy = False               # this tool scrolled the list and may not have put it back
        self.off_bottom = 0             # polls in a row with the list scrolled up
        self.row = None                 # the chat's row in the main window at the last poll

    @staticmethod
    def _screen(lst):
        top = lst.BoundingRectangle.top
        return [it._replace(top=it.top - top, bottom=it.bottom - top) for it in read_items(lst)]

    def start(self, win, row=None):
        """Begin at the newest message, or after the saved `tail`: (rows, event) like poll."""
        self.row = row
        read_loaded(message_list(win))
        rows, event = self._sync(win)
        self.started = True
        return rows, event

    def _sync(self, win):
        """Find `tail` by its texts, scrolling up as far as needed; (rows after it, event).

        With no tail yet, or with one that is gone, the newest messages become the
        tail. What arrives meanwhile is left to the next poll.
        """
        lst = message_list(win)
        if not read_items(lst):                               # an empty chat, or not drawn yet
            return [], None
        fresh = self.tail is None

        def enough(rows):
            # Always TAIL messages, as a shorter tail means that the chat holds no more.
            msgs = [m for _, m in messages_of(rows)]
            if len(msgs) < TAIL or fresh:
                return len(msgs) >= TAIL
            hit = len(self.tail) >= TAIL and find_tail(self.tail, msgs)
            # With some missing, the whole of it may still be further up.
            return bool(hit) and (hit[2] == len(self.tail) or hit[0] >= TAIL)

        self.busy = True
        with shown(win):
            rows, _ = collect(win, want=CATCHUP, until=enough)
        self.busy = False
        new = [] if fresh else rows_after(self.tail, rows)
        if new and any(r[0].cls == 'gap' for r in new):       # these may hold older messages
            new = None
        # Go by ids from now on - if the screen still shows the end of `rows`. Failing to
        # read it must not lose `new`: the next poll goes by texts again.
        try:
            screen = self._screen(lst)
        except UIA_ERRORS:
            screen = []
        same = screen and names_of(screen) == names_of(r[0] for r in rows[-len(screen):])
        self.known = screen if same else None
        self.tail = [m for _, m in messages_of(rows)][-TAIL:]
        return (new, None) if new is not None else ([], 'resync')

    def poll(self, win, row=None):
        """(rows [item, side] of new items, event or None).

        `row` is the text of the chat's row in the main window, if it is on screen.
        When it changes and the message list does not, a message may have arrived
        below the screen, so the list is scrolled down and read again.
        """
        lst = message_list(win)
        items = self._screen(lst)
        if not items:                                         # empty, or being redrawn
            return [], None
        if self.tail is None:
            # Nothing could be read until now: a new chat's first message, or an old
            # chat that was slow to load. Say so instead of guessing.
            self._sync(win)
            return [], 'resync'
        view = lst.BoundingRectangle
        if not self.busy and items[-1].bottom > view.bottom - view.top + 1:
            self.off_bottom += 1                              # the user is reading older messages
            return [], 'scrolled' if self.off_bottom == 2 else None
        self.off_bottom = 0
        added = new_on_screen(self.known, items) if self.known and not self.busy else None
        row_changed = None not in (row, self.row) and row != self.row
        self.row = row or self.row
        if added is None or not added and row_changed:
            self.busy = True                        # until it is done, also if it fails
            return self._sync(win)
        sides = {}
        if any(it.cls != PLAIN_ITEM for it in added):
            with shown(win):
                sides = snapshot(win, lst)[1]
        self.known = items
        rows = [[it, sides.get(key(it))] for it in added]
        self.tail = (self.tail + [m for _, m in messages_of(rows)])[-TAIL:]
        return rows, None


# ---------------------------------------------------------------- commands

def emit(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + '\n')
    sys.stdout.flush()


def _text_arg(text):
    return (sys.stdin.read() if text == '-' else text).rstrip('\r\n')


def cmd_chats(args):
    main = main_window()
    lst = session_list(main)
    rows = read_rows(lst)
    if len(rows) < args.n:
        with shown(main):
            try:
                rows_to_top(main, lst)
                rows, _ = walk_rows(main, lst, limit=args.n)
            finally:
                _quietly(rows_to_top, main, lst)
    for r in rows[:args.n]:
        emit(parse_row(r.name, r.raw))


def cmd_open(args):
    for name in args.names:
        win = chat_window(name)
        emit({'open': name, **_require_header(win, name)})


def cmd_read(args):
    win = chat_window(args.name)
    group = _require_header(win, args.name)['group']
    with shown(win):
        rows, complete = collect(win, want=args.n, timeout=args.timeout)
    msgs = with_times([parse_item(it.cls, it.name, side, args.name, group) for it, side in rows])
    msgs = msgs[-args.n:] if args.n else msgs
    if args.md:
        sys.stdout.write(to_markdown(args.name, msgs))
    else:
        for msg in msgs:
            emit(msg)
    if not complete and (not args.n or len(msgs) < args.n):
        sys.stderr.write(f'stopped after {args.timeout:.0f} s with {len(msgs)} items; there may be '
                         f'older ones (--timeout)\n')


def cmd_send(args):
    text = stage(args.name, _text_arg(args.text))
    if args.stage:
        emit({'staged': True, 'chat': args.name, 'text': text})
        return
    try:
        result = commit(args.name, text)
    except Exception as e:                      # only before Enter: after it, commit never raises
        raise WeChatError(f'nothing was sent, but the message box may still hold the text - tell '
                          f'the user, or erase it with `clear`. {describe_error(e)}') from e
    emit(result)
    if not result['ok']:
        sys.exit(2)


def cmd_commit(args):
    result = commit(args.name, _text_arg(args.text))
    emit(result)
    if not result['ok']:
        sys.exit(2)


def cmd_clear(args):
    emit(clear(args.name, args.text))


def cmd_shot(args):
    if args.item >= 0:
        raise WeChatError('--item counts from the end: -1 is the last item `read` prints')
    win = chat_window(args.name)
    lst = message_list(win)
    with shown(win):
        rows, _ = collect(win, want=-args.item, stay=True)
        try:
            if len(rows) < -args.item:
                raise WeChatError(f'no item {args.item}: the chat holds {len(rows)} items')
            want = key(rows[args.item][0])
            for _ in range(8):                                # bring its top into view
                view, items = lst.BoundingRectangle, settle(lst, timeout=0.6)
                it = next((i for i in items if key(i) == want), None)
                if it is None:
                    raise WeChatError('the message could not be scrolled into view')
                if it.top >= view.top - 1:
                    break
                post_wheel(win, lst, 1)
                if settle(lst, items, timeout=0.6) == items:
                    break
            time.sleep(0.15)
            it = next(i for i in read_items(lst) if key(i) == want)
            view = lst.BoundingRectangle
            (wx, wy, ww, _), bgra = capture_window(win.NativeWindowHandle)
        finally:
            to_bottom(win, lst)
    top, bottom = max(it.top, view.top), min(it.bottom, view.bottom)
    if bottom <= top:
        raise WeChatError('the message could not be scrolled into view')
    box = (view.left - wx, top - wy, view.right - wx, bottom - wy)
    write_png(args.out, bgra, ww, box)
    emit({'path': os.path.abspath(args.out), 'w': box[2] - box[0], 'h': box[3] - box[1],
          'clipped': top > it.top + 1 or bottom < it.bottom - 1, 'item': it.name[:80]})


def cmd_tree(args):
    win = chat_window(args.name) if args.name else main_window()
    for c, depth in auto.WalkControl(win, maxDepth=40):
        emit({'d': depth, 'type': c.ControlTypeName, 'class': c.ClassName, 'id': c.AutomationId,
              'name': c.Name})


def _load_state(path):
    """{chat: tail} from a state file; unreadable or malformed ones count as empty."""
    try:
        with open(path, encoding='utf-8') as f:
            return {k: [(str(c), str(n)) for c, n in v] for k, v in json.load(f).items()}
    except (OSError, ValueError, AttributeError, TypeError):
        return {}


def cmd_watch(args):
    state = _load_state(args.state) if args.state else {}
    chats = [Watched(name, state.get(name)) for name in dict.fromkeys(args.names)]
    down = {}                                           # chat -> last error, reported once

    def report(chat, rows, **extra):
        for it, side in rows:
            msg = parse_item(it.cls, it.name, side, chat.name, chat.group)
            if msg.get('dir') == 'unknown' and recently_sent(chat.name, it.name):
                msg['maybe_own'] = True
            if msg.get('dir') in ('in', 'unknown') or args.all:
                emit({'event': 'message', 'chat': chat.name, **extra, **msg})

    def step(chat, may_open, listed=None):
        try:
            win = chat_window(chat.name, open_if_missing=may_open)
            starting = not chat.started
            if starting:
                chat.group = _require_header(win, chat.name)['group']
                rows, event = chat.start(win, (listed or {}).get(chat.name))
            else:
                rows, event = chat.poll(win, (listed or {}).get(chat.name))
        except UIA_ERRORS as e:                         # window closed, or an item vanished mid-read
            why = describe_error(e)
            if down.get(chat.name) != why:
                emit({'event': 'error', 'chat': chat.name, 'why': why})
                down[chat.name] = why
            return
        if down.pop(chat.name, None) is not None and not starting:
            emit({'event': 'back', 'chat': chat.name})
        if starting:
            emit({'event': 'watching', 'chat': chat.name, 'group': chat.group})
        if event:
            emit({'event': event, 'chat': chat.name})
        report(chat, rows, **({'catchup': True} if starting else {}))
        # Saved chat by chat, so that a failure elsewhere does not report these again.
        if args.state and chat.tail is not None and chat.tail != state.get(chat.name):
            state[chat.name] = chat.tail
            _write_json(args.state, state)

    def chat_list():
        try:
            return {r.name: r.raw for r in read_rows(session_list(main_window()))}
        except UIA_ERRORS:                              # closed to the tray, or another tab
            return {}

    listed = chat_list()
    for chat in chats:
        step(chat, not args.no_open, listed)
    if not any(c.started for c in chats):
        raise WeChatError('none of these chats could be watched')
    stop_at = time.time() + args.minutes * 60 if args.minutes else None
    while stop_at is None or time.time() < stop_at:
        time.sleep(args.interval)
        listed = chat_list()
        for chat in chats:
            step(chat, args.reopen, listed)
    emit({'event': 'stopped'})


RETRIES, RETRY_WAIT = 2, 2.0        # read-only commands, on a COM error


def main(argv=None):
    sys.stdout.reconfigure(encoding='utf-8')
    sys.stderr.reconfigure(encoding='utf-8')
    sys.stdin.reconfigure(encoding='utf-8')
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest='cmd', required=True)

    p = sub.add_parser('chats', help='chat list rows')
    p.add_argument('-n', type=int, default=20)
    p.set_defaults(fn=cmd_chats)

    p = sub.add_parser('open', help='open chats in their own windows (WeChat brings them to the front)')
    p.add_argument('names', nargs='+')
    p.set_defaults(fn=cmd_open)

    p = sub.add_parser('read', help='messages of one chat')
    p.add_argument('name')
    p.add_argument('-n', type=int, default=30, help='last N items (0: the whole history)')
    p.add_argument('--md', action='store_true', help='Markdown table instead of JSON lines')
    p.add_argument('--timeout', type=float, default=60, help='stop scrolling up after this many seconds')
    p.set_defaults(fn=cmd_read)

    p = sub.add_parser('send', help='send one message: type, check, Enter, confirm')
    p.add_argument('name')
    p.add_argument('text', nargs='?', default='-')
    p.add_argument('--stage', action='store_true', help='type only; do not press Enter')
    p.set_defaults(fn=cmd_send)

    p = sub.add_parser('commit', help='press Enter if the box holds exactly TEXT')
    p.add_argument('name')
    p.add_argument('text', nargs='?', default='-')
    p.set_defaults(fn=cmd_commit)

    p = sub.add_parser('clear', help='erase the box if it holds exactly TEXT')
    p.add_argument('name')
    p.add_argument('--text', required=True)
    p.set_defaults(fn=cmd_clear)

    p = sub.add_parser('watch', help='print each new incoming message as a JSON line')
    p.add_argument('names', nargs='+')
    p.add_argument('--interval', type=float, default=1.5)
    p.add_argument('--minutes', type=float, default=0, help='stop after this long (0: until killed)')
    p.add_argument('--state', help='file remembering the last messages seen, to catch up after a restart')
    p.add_argument('--all', action='store_true', help='also report outgoing and system items')
    p.add_argument('--no-open', action='store_true', help='fail instead of opening a chat with no window')
    p.add_argument('--reopen', action='store_true', help='reopen a chat window the user closed')
    p.set_defaults(fn=cmd_watch)

    p = sub.add_parser('shot', help='picture of one message item')
    p.add_argument('name')
    p.add_argument('--item', type=int, default=-1, help='counted from the end, as `read` prints them')
    p.add_argument('--out', required=True)
    p.set_defaults(fn=cmd_shot)

    p = sub.add_parser('tree', help="dump the UIA tree of a chat window, or of the main window")
    p.add_argument('name', nargs='?')
    p.set_defaults(fn=cmd_tree)

    args = ap.parse_args(argv)
    # Commands that only read, and print nothing until they have read everything,
    # are retried when WeChat does not answer for a moment.
    retries = RETRIES if args.fn in (cmd_chats, cmd_read) else 0
    for attempt in range(retries + 1):
        try:
            args.fn(args)
            return
        except COMError as e:
            if attempt < retries:
                sys.stderr.write(f'COM error {e.args[0] if e.args else ""}; retrying\n')
                time.sleep(RETRY_WAIT)
                continue
            emit({'error': describe_error(e)})
            sys.exit(1)
        except UIA_ERRORS as e:
            emit({'error': describe_error(e)})
            sys.exit(1)
        except Exception as e:                          # a bug, or the system: still JSON on stdout
            traceback.print_exc()
            emit({'error': f'{type(e).__name__}: {e}'})
            sys.exit(1)


if __name__ == '__main__':
    main()
