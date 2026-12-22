"""Read and reply to LINE desktop chats through Windows UI Automation.

LINE for Windows (Qt, 26.x) exposes its UI to screen readers: the chat list, every
message bubble and the message box carry real names in the UI Automation tree.
This tool reads that tree the way a screen reader does - no OCR - and sends by
posting a click, characters and Enter to the chat window, which leaves the
foreground window, the keyboard focus and the mouse cursor alone.

    python line_uia.py chats [-n 20]                     chat list rows
    python line_uia.py read NAME [-n 30] [--md] [--load] messages, JSON lines or Markdown
    python line_uia.py load NAME                         scroll up until all history is loaded
    python line_uia.py send NAME [TEXT | -]              send one line (TEXT, or stdin with -)
    python line_uia.py send NAME - --stage               type it only, do not press Enter
    python line_uia.py commit NAME [TEXT | -]            press Enter if the box holds exactly TEXT
    python line_uia.py clear NAME --text TEXT            erase the box if it holds exactly TEXT
    python line_uia.py watch NAME [NAME ...] [--state F] print each new incoming message
    python line_uia.py shot NAME [--item -1] --out F.png picture of one message (photos, stickers)
    python line_uia.py tree NAME                         dump a chat window's UIA tree

A chat is read from its own pop-out window. If none is open, the tool opens it
from the chat list: that marks its messages read, and LINE brings a newly opened
window to the front - the one step that takes focus. Windows may sit on another
virtual desktop or another monitor; closed to the tray, they cannot be read.

Requires: pip install uiautomation
"""
import argparse
import ctypes
import ctypes.wintypes as wt
import json
import os
import re
import struct
import sys
import tempfile
import time
import zlib
from _ctypes import COMError

import uiautomation as auto

# uiautomation logs failed searches to stdout and to @AutomationLog.txt in the
# working directory (which may be a repository). Keep stdout pure JSON and write
# no file; and give up on a vanished element after 2 s, not 10.
auto.Logger.Write = staticmethod(lambda log, *a, **k: sys.stderr.write(str(log)))
auto.Logger.SetLogFile('')
auto.SetGlobalSearchTimeout(2)


def _use_uia8(connection_ms=2000, transaction_ms=10000):
    """Make every UIA call give up when LINE does not answer, instead of waiting forever.

    uiautomation creates the original CUIAutomation object, which has no timeouts:
    while LINE was busy, one `read` blocked for minutes and then failed with COM
    error -2147220991 (EVENT_E_ALL_SUBSCRIBERS_FAILED), and a second `read` hung
    behind it (2026-12-09). CUIAutomation8 has IUIAutomation2's connection and
    transaction timeouts. uiautomation looks its client object up on every call,
    so replacing it here covers the whole package. Returns False, keeping the old
    object, where CUIAutomation8 is missing (before Windows 8).
    """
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

MAIN_CLASS = 'AllInOneWindow'
CHAT_CLASS = 'ChatWindow'
EDIT_CLASS = 'AutoSuggestTextArea'

WM_KEYDOWN, WM_KEYUP, WM_CHAR = 0x0100, 0x0101, 0x0102
WM_MOUSEMOVE, WM_LBUTTONDOWN, WM_LBUTTONUP, WM_MOUSEWHEEL = 0x0200, 0x0201, 0x0202, 0x020A
VK_RETURN, VK_BACK, VK_END = 0x0D, 0x08, 0x23
PW_RENDERFULLCONTENT = 2

# Private DLL instances: setting argtypes on ctypes.windll.user32 would also change
# the functions the uiautomation package calls.
_u32 = ctypes.WinDLL('user32')
_gdi = ctypes.WinDLL('gdi32')
_k32 = ctypes.WinDLL('kernel32')
_WNDENUMPROC = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
for _fn, _res, _args in [
    (_u32.PostMessageW, wt.BOOL, [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]),
    (_u32.ScreenToClient, wt.BOOL, [wt.HWND, ctypes.POINTER(wt.POINT)]),
    (_u32.EnumWindows, wt.BOOL, [_WNDENUMPROC, wt.LPARAM]),
    (_u32.IsWindowVisible, wt.BOOL, [wt.HWND]),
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


class LineError(RuntimeError):
    pass


# What a UIA call raises when the window or element it reads has gone: uiautomation's
# own LookupError after its search timeout, or a COM error from a stale element.
UIA_ERRORS = (LineError, LookupError, COMError)


def describe_error(e):
    """An error for the JSON output; a COM error says that LINE did not answer."""
    if isinstance(e, COMError):
        code = e.args[0] if e.args else None
        return (f'LINE did not answer UI Automation (COM error {code}): it may be busy, or the '
                f'window or message it was reading has gone. Wait a few seconds and try again; '
                f'if it keeps failing, check that the chat window is still open.')
    return str(e) or type(e).__name__


# ---------------------------------------------------------------- windows
#
# Windows on another virtual desktop are cloaked: missing from the UIA desktop
# root's children, but listed by EnumWindows and fully readable from their HWND.
# So windows are found by Win32 enumeration, never by a search from the UIA root.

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


def _line_hwnds():
    """(hwnd, title) of LINE.exe's visible top-level Qt windows, on any virtual desktop."""
    found = []

    def cb(h, _):
        if not _u32.IsWindowVisible(h):
            return True
        cls = ctypes.create_unicode_buffer(128)
        _u32.GetClassNameW(h, cls, 128)
        if not (cls.value.startswith('Qt') and cls.value.endswith('QWindowIcon')):
            return True
        pid = wt.DWORD()
        _u32.GetWindowThreadProcessId(h, ctypes.byref(pid))
        if _exe_name(pid.value).lower() != 'line.exe':
            return True
        title = ctypes.create_unicode_buffer(512)
        _u32.GetWindowTextW(h, title, 512)
        found.append((h, title.value))
        return True

    _u32.EnumWindows(_WNDENUMPROC(cb), 0)
    return found


def find_window(uia_class, title=None, timeout=0.0):
    """The LINE window whose UIA class is `uia_class` (and title, if given), or None."""
    deadline = time.time() + timeout
    while True:
        for h, t in _line_hwnds():
            if title is not None and t != title:
                continue
            c = auto.ControlFromHandle(h)
            if c and c.ClassName == uia_class:
                return c
        if time.time() >= deadline:
            return None
        time.sleep(0.25)


def main_window():
    win = find_window(MAIN_CLASS, timeout=1)
    if not win:
        raise LineError('LINE main window not found - is LINE running, and not closed to the tray?')
    return win


def chat_rows():
    lst = main_window().ListControl(ClassName='LcListView')
    if not lst.Exists(1):
        raise LineError('chat list not found - is the Chats tab selected in the main window?')
    return lst.GetChildren()


def find_chat_row(name):
    rows = [r for r in chat_rows() if r.Name == name or r.Name.startswith(name + ', ')]
    if not rows:
        raise LineError(f'no chat named {name!r} in the chat list - is the "All" filter selected '
                        f'above it? (Groups, Friends, OpenChats... each show only their kind.) '
                        f'Or ask the user to open the chat.')
    if len(rows) > 1:
        raise LineError(f'{len(rows)} chat rows start with {name!r}; refusing to guess')
    return rows[0]


def chat_window(name, open_if_missing=True, timeout=5):
    win = find_window(CHAT_CLASS, name)
    if win:
        return win
    if not open_if_missing:
        raise LineError(f'no open chat window for {name!r}')
    find_chat_row(name).GetInvokePattern().Invoke()
    win = find_window(CHAT_CLASS, name, timeout)
    if not win:
        raise LineError(f'chat window for {name!r} did not open')
    return win


def header_kind(button, name):
    """What a header button's name says about chat `name`: {'name', 'group', 'members'}, or None.

    A 1:1 chat's header button is the contact's name; a group's (OpenChats
    included) is "<name>, <N> people" - or "<name>, 1 person".
    """
    if button == name:
        return {'name': name, 'group': False}
    m = re.match(re.escape(name) + r', ([\d,]+) (?:people|person)$', button)
    if m:
        return {'name': name, 'group': True, 'members': int(m.group(1).replace(',', ''))}
    return None


def chat_header(win, name):
    """The header of chat window `win` if it names chat `name` (see header_kind), else None."""
    panel = win.GroupControl(ClassName='ChatMessagePanel')
    if not panel.Exists(1):
        return None
    for c, _ in auto.WalkControl(panel, maxDepth=3):
        if c.ControlTypeName == 'ButtonControl':
            kind = header_kind(c.Name, name)
            if kind:
                return kind
    return None


def message_list(win):
    lst = win.GroupControl(ClassName='ChatMessageView').ListControl(ClassName='LcListView')
    if not lst.Exists(2):
        raise LineError('message list not found in the chat window')
    return lst


def message_box(win):
    edit = win.EditControl(ClassName=EDIT_CLASS)
    if not edit.Exists(2):
        raise LineError('message box not found in the chat window')
    return edit


def read_names(win):
    """Every loaded message item's name, oldest first (about 2 ms an item)."""
    return [c.Name for c in message_list(win).GetChildren()]


TAIL = 30


def read_tail(win, n=TAIL):
    """The last `n` items' names, oldest first: what polling needs, whatever has been loaded."""
    out, c = [], message_list(win).GetLastChildControl()
    while c and len(out) < n:
        out.append(c.Name)
        c = c.GetPreviousSiblingControl()
    return out[::-1]


def added_since(win, old_keys):
    """(new item names after `old_keys`, the names read), reading only the tail when it can.

    The new items are None when the last known items are gone. The whole list is
    read only when they are not well inside the tail (a burst of new messages).
    """
    names = read_tail(win)
    added = new_since(old_keys, names)
    if len(names) == TAIL and (not old_keys or added is None or len(names) - len(added) < 4):
        names = read_names(win)
        added = new_since(old_keys, names)
    return added, names


# ---------------------------------------------------------------- parsing
#
# Accessible names as LINE 26.6 writes them (English UI):
#   incoming        "<sender>, <text>, <h:mm AM>"   (1:1: the sender is the chat's name)
#   outgoing        "<text>, <h:mm AM>"   + ", Read" once read; in a group ", Read 2" (how many
#                   have read it); an unread reply ends in a bare ", "
#   reply, 1:1      "A reply to X's message. X's original message: Y. Reply: Z., <time>"
#   reply, group    "A reply from S to X's message. X's original message: Y. Reply: Z., <time>"
#   photo           "<sender>, Photos, <time>"      sticker: "<sender>, , <time>" (empty text)
#   call            "Missed call, <time>", "Canceled, <time>" - no sender, whoever called
#   date separator  "October 1, 2026"
#   system          "Message unsent. ...", "Unread messages below", "<who> unsent a message.",
#                   "<who> joined the chat.", "<who> was banned from the OpenChat by <who>"
# Text keeps its newlines; a LINE emoji inside text is U+FFFC.

TIME = r'\d{1,2}:\d{2}(?:\s?[AP]M)?'
STATUS_RE = re.compile(r', (Read(?:(?: by)? \d+)?)?$')     # "Read" (1:1), "Read 2" (group), bare ", "
TIME_RE = re.compile(r'^(?P<body>.*), (?P<time>' + TIME + r')$', re.S)
DATE_RE = re.compile(r'^(?:(?:January|February|March|April|May|June|July|August|September|'
                     r'October|November|December) \d{1,2}, \d{4}|Today|Yesterday|'
                     r'(?:Mon|Tues|Wednes|Thurs|Fri|Satur|Sun)day)$')
STICON_RE = re.compile(r'<img\b[^>]*?\balt="([^"]*)"[^>]*>(?:</img>)?')     # LINE emoji in quotes


def clean_text(s):
    """Quoted text carries LINE emoji as raw <img ... alt="(funny Moon)"> tags: keep the alt."""
    return STICON_RE.sub(r'\1', s)


# Call items carry no sender field on either side, so who called is not in the tree
# ("Missed call" from the contact sat on their side). `shot` shows it.
CALL_TEXTS = ('Missed call', 'Canceled')

REPLY_RE = re.compile(r"^A reply (?:from (?P<sender>.*?) )?to (?P<who>.*?)'s message\. "
                      r"(?P=who)'s original message: (?P<orig>.*)\. Reply: (?P<text>.*)\.$", re.S)


def norm_key(name):
    """Identity of a message item across polls: drop the read status, which changes."""
    return STATUS_RE.sub('', name)


def parse_item(raw, chat, group=False):
    """Turn one message item's accessible name into a dict.

    1:1 chat: a body starting with "<chat>, " is incoming, anything else outgoing.
    Group: the first field is the sender; a reply names its sender ("A reply from").
    In a group, the user's own message has no sender field ("1, 11:53 PM", seen in
    a one-member group), so it is outgoing; so is one with a read status, and a
    "from"-less reply (by analogy with 1:1 chats). An outgoing group message whose
    text holds ", " is indistinguishable from "<sender>, <text>".
    """
    msg = {'raw': raw}
    status = STATUS_RE.search(raw)
    rest = raw[:status.start()] if status else raw
    m = TIME_RE.match(rest)
    if not m:
        msg['kind'] = 'date' if DATE_RE.match(raw) else 'system'
        msg['text'] = raw
        return msg
    body, msg['time'] = m.group('body'), m.group('time')
    msg['kind'] = 'message'
    if status and status.group(1):
        msg['read'] = status.group(1)
    sender = None
    if not status:                                   # a read status only follows outgoing items
        if group:
            if not REPLY_RE.match(body) and ', ' in body:
                sender, body = body.split(', ', 1)
        elif body.startswith(chat + ', '):
            sender, body = chat, body[len(chat) + 2:]
    r = REPLY_RE.match(body)
    if r:
        msg['reply_to'] = {'sender': r.group('who'), 'text': clean_text(r.group('orig'))}
        sender, body = r.group('sender') or sender, r.group('text')
    body = clean_text(body)
    if body in CALL_TEXTS and sender is None and not status and 'reply_to' not in msg:
        msg.update(dir='unknown', sender=None, text=body, media='call')
        return msg
    if sender is not None and not status:
        msg['dir'], msg['sender'] = 'in', sender
    else:
        msg['dir'], msg['sender'] = 'out', 'me'
    msg['text'] = body
    if body == '':
        msg['media'] = 'sticker'          # no text at all: a sticker, as far as seen
    elif body == 'Photos':
        msg['media'] = 'photo'            # indistinguishable from someone typing "Photos"
    return msg


# The user's own message has no sender field, so one whose text starts "X, ..." reads
# as a message from X - in a group, and in a 1:1 chat when X is the contact. Texts
# this tool sent in the last hour are logged, and such an item is turned back into
# an outgoing one; otherwise an auto-reply could answer its own message.
SENT_LOG = os.path.join(tempfile.gettempdir(), 'line_uia_sent.json')
SENT_TTL = 3600


def _read_sent_log():
    try:
        with open(SENT_LOG, encoding='utf-8') as f:
            entries = json.load(f)
    except (OSError, ValueError):
        return []
    now = time.time()
    return [e for e in entries if isinstance(e, dict) and now - e.get('t', 0) < SENT_TTL]


def log_sent(chat, text):
    entries = _read_sent_log()[-49:] + [{'chat': chat, 'text': text, 't': time.time()}]
    tmp = SENT_LOG + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(entries, f, ensure_ascii=False)
    os.replace(tmp, SENT_LOG)


def recently_sent(chat):
    return {e['text'] for e in _read_sent_log() if e.get('chat') == chat}


def mark_own(msg, sent):
    """Turn an 'incoming' item that is really a text this tool sent into an outgoing one."""
    if msg.get('dir') == 'in' and 'reply_to' not in msg:
        whole = f"{msg['sender']}, {msg['text']}"
        if whole in sent:
            msg.update(dir='out', sender='me', text=whole)
            msg.pop('media', None)
    return msg


def with_dates(msgs):
    """Copy the last date separator onto each following item as 'date'."""
    date = None
    for m in msgs:
        if m['kind'] == 'date':
            date = m['text']
        elif date:
            m['date'] = date
    return msgs


def new_since(old_keys, names):
    """Items of `names` after the last items of `old_keys`; None if no anchor is found."""
    keys = [norm_key(n) for n in names]
    for m in (3, 2, 1):
        if len(old_keys) < m:
            continue
        anchor = list(old_keys[-m:])
        for p in range(len(keys) - m, -1, -1):
            if keys[p:p + m] == anchor:
                return names[p + m:]
    return None if old_keys else names


def _md_cell(s):
    s = s.replace('\\', '\\\\').replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')
    for ch in '|*_`[]':
        s = s.replace(ch, '\\' + ch)
    return s.replace('\r', '').replace('\n', '<br>')


def to_markdown(chat, msgs):
    out = [f'## {chat}', '', '| 時間 | 誰 | 內容 | 狀態 |', '| --- | --- | --- | --- |']
    for m in msgs:
        if m['kind'] == 'date':
            out.append(f'| **{m["text"]}** | | | |')
        elif m['kind'] == 'system':
            out.append(f'| | | *{_md_cell(m["text"])}* | |')
        else:
            who = {'out': '我', 'unknown': '？'}.get(m['dir']) or m['sender']
            text = {'sticker': '*（貼圖）*', 'photo': '*（照片）*',
                    'call': f'*（通話：{_md_cell(m["text"])}）*'}.get(m.get('media')) or _md_cell(m['text'])
            if 'reply_to' in m:
                q = m['reply_to']
                quoted = _md_cell(q['text']) if q['text'] else '*（照片、貼圖或已收回）*'
                text = f'↩ 回覆 {_md_cell(q["sender"])}「{quoted}」<br>{text}'
            count = re.search(r'\d+', m.get('read', ''))
            status = (f'{count.group()} 人已讀' if count else '已讀') if m.get('read') else \
                ('未讀' if m['dir'] == 'out' else '')
            out.append(f'| {m["time"]} | {_md_cell(who)} | {text} | {status} |')
    return '\n'.join(out) + '\n'


# ---------------------------------------------------------------- input
#
# Never ValuePattern.SetValue (or SetFocus) on the message box: Qt's SetValue first
# gives the box focus, which activates the chat window - it jumps in front of
# whatever the user is typing in, and switches virtual desktop if LINE is on
# another one. Posted clicks, characters, keys and wheel leave the foreground,
# the keyboard focus and the cursor alone (measured 2026-12-04).

def _lparam(x, y):
    return (y & 0xFFFF) << 16 | (x & 0xFFFF)


def post_click(win, ctrl):
    """Click the centre of `ctrl` by posting mouse messages (client coordinates)."""
    hwnd = win.NativeWindowHandle
    r = ctrl.BoundingRectangle
    pt = wt.POINT(r.xcenter(), r.ycenter())
    _u32.ScreenToClient(hwnd, ctypes.byref(pt))
    lp = _lparam(pt.x, pt.y)
    _u32.PostMessageW(hwnd, WM_MOUSEMOVE, 0, lp)
    time.sleep(0.05)
    _u32.PostMessageW(hwnd, WM_LBUTTONDOWN, 1, lp)
    time.sleep(0.05)
    _u32.PostMessageW(hwnd, WM_LBUTTONUP, 0, lp)
    time.sleep(0.15)


def post_key(win, vk):
    hwnd = win.NativeWindowHandle
    _u32.PostMessageW(hwnd, WM_KEYDOWN, vk, 1)
    time.sleep(0.02)
    _u32.PostMessageW(hwnd, WM_KEYUP, vk, 0xC0000001)


def post_text(win, text):
    hwnd = win.NativeWindowHandle
    data = text.encode('utf-16-le')
    for i in range(0, len(data), 2):                   # UTF-16 code units; surrogates go as pairs
        _u32.PostMessageW(hwnd, WM_CHAR, int.from_bytes(data[i:i + 2], 'little'), 1)
        time.sleep(0.01)


def post_wheel(win, ctrl, notches):
    """Scroll over `ctrl`; positive notches scroll up. WM_MOUSEWHEEL takes screen coordinates.

    Aim at the middle-left of the list: banners (an OpenChat's notice image) cover
    its top and swallow the wheel, and the scroll-to-bottom button sits bottom-right.
    """
    r = ctrl.BoundingRectangle
    lp = _lparam(r.left + r.width() // 3, r.ycenter())
    step = 120 if notches > 0 else -120
    for _ in range(abs(notches)):
        _u32.PostMessageW(win.NativeWindowHandle, WM_MOUSEWHEEL, (step & 0xFFFF) << 16, lp)
        time.sleep(0.03)


def wait_value(vp, want, timeout=3.0):
    deadline = time.time() + timeout
    while True:
        got = vp.Value
        if got == want or time.time() >= deadline:
            return got
        time.sleep(0.1)


def erase_box(win, vp):
    """Empty the box with End + Backspace (posted), never SetValue."""
    post_key(win, VK_END)
    for _ in range(len(vp.Value) + 2):
        post_key(win, VK_BACK)
    return wait_value(vp, '')


# ---------------------------------------------------------------- send

def _check_header(win, name):
    header = chat_header(win, name)
    if not header:
        raise LineError(f'the chat header does not show {name!r}')
    return header


def _body(name):
    """The text part of an item's name: no read status, no time (sender prefix kept)."""
    m = TIME_RE.match(STATUS_RE.sub('', name))
    return m.group('body') if m else None


def stage(name, text):
    """Type `text` into the empty message box of chat `name` without sending."""
    if not text or '\n' in text or '\r' in text:
        raise LineError('text must be one non-empty line (send each line separately)')
    win = chat_window(name)
    _check_header(win, name)
    edit = message_box(win)
    vp = edit.GetValuePattern()
    if vp.Value != '':
        raise LineError(f'message box is not empty ({vp.Value[:40]!r}); refusing to overwrite')
    post_click(win, edit)
    post_text(win, text)
    got = wait_value(vp, text)
    if got != text:
        left = erase_box(win, vp) if got and text.startswith(got[:1]) else got
        raise LineError(f'message box held {got[:40]!r} after typing, not the text'
                        + ('' if left == '' else f'; it still holds {left[:40]!r}'))
    return win


def commit(name, text, timeout=8):
    """Press Enter in chat `name` if the box holds exactly `text`; wait for the bubble."""
    win = chat_window(name, open_if_missing=False)
    _check_header(win, name)
    edit = message_box(win)
    vp = edit.GetValuePattern()
    if vp.Value != text:
        raise LineError(f'message box holds {vp.Value[:40]!r}, not the staged text; not sending')
    before = [norm_key(n) for n in read_tail(win)]
    post_click(win, edit)
    log_sent(name, text)                    # before Enter: a watch may see the bubble first
    post_key(win, VK_RETURN)
    # From here the message may be out. A UIA error must not escape as a plain
    # error, which reads as "not sent" and invites a resend: keep checking, and
    # report anything unclear as unconfirmed.
    deadline = time.time() + timeout
    box, uia_error = text, None
    while time.time() < deadline:
        time.sleep(0.4)
        try:
            box = vp.Value
            added = added_since(win, before)[0] or []
        except UIA_ERRORS as e:
            box, uia_error = None, describe_error(e)
            continue
        hit = [n for n in added if _body(n) == text]      # own bubbles carry no sender prefix
        if hit and box == '':
            return {'ok': True, 'chat': name, 'text': text,
                    'time': TIME_RE.match(STATUS_RE.sub('', hit[-1])).group('time')}
    if box is None:
        return {'ok': False, 'chat': name, 'text': text, 'box': None, 'unconfirmed': True,
                'why': 'Enter was pressed but LINE stopped answering, so the result could not be '
                       'checked - it may have been sent; read the chat before sending again. '
                       + uia_error}
    return {'ok': False, 'chat': name, 'text': text, 'box': box, 'unconfirmed': box == '',
            'why': ('box emptied but no matching bubble seen - it may have been sent; read the chat'
                    if box == '' else 'Enter was not taken - nothing sent')}


def clear(name, text):
    win = chat_window(name, open_if_missing=False)
    vp = message_box(win).GetValuePattern()
    if vp.Value != text:
        raise LineError(f'message box holds {vp.Value[:40]!r}, not that text; leaving it alone')
    return {'cleared': erase_box(win, vp) == ''}


# ---------------------------------------------------------------- history

def _at_top(lst, items):
    return bool(items) and items[0].BoundingRectangle.top >= lst.BoundingRectangle.top - 2


def load_history(win, timeout=180, settle=3):
    """Scroll up until the top is reached and no more items arrive; then back down."""
    lst = message_list(win)
    deadline = time.time() + timeout
    count, still = len(lst.GetChildren()), 0
    while time.time() < deadline:
        post_wheel(win, lst, 10)
        time.sleep(1.0)
        items = lst.GetChildren()
        if len(items) != count:
            count, still = len(items), 0
        elif _at_top(lst, items):
            still += 1
            if still >= settle:
                break
    complete = time.time() < deadline
    scroll_to_bottom(win)
    return {'items': count, 'complete': complete}


def scroll_to(win, lst, item, bottom=False, timeout=60):
    """Scroll the list until `item` is in view; with `bottom`, until its bottom is.

    An item taller than the view shows its top. The wheel step is measured as it
    goes, so an item thousands of pixels away is reached in a few bursts.
    """
    deadline = time.time() + timeout
    per, sent, last_top, last_dir, flips = 0.0, 0, None, 0, 0
    while time.time() < deadline:
        view, r = lst.BoundingRectangle, item.BoundingRectangle
        if last_top is not None:
            if r.top == last_top:                           # did not move: an end of the list
                return
            per = abs(r.top - last_top) / sent
        if bottom:
            if r.bottom <= view.bottom + 2:
                return
            d, gap = -1, r.bottom - view.bottom
        elif r.top < view.top:
            d, gap = 1, view.top - r.top
        elif r.bottom > view.bottom and r.height() <= view.height():
            d, gap = -1, r.bottom - view.bottom
        else:
            return
        if last_dir and d != last_dir and sent == 1:
            flips += 1
            if flips >= 2:                                  # one notch overshoots both ways
                return
        sent = max(1, min(80, int(gap * 0.9 / per))) if per else 1
        post_wheel(win, lst, d * sent)
        last_dir, last_top = d, r.top
        time.sleep(0.25)


def scroll_to_bottom(win, timeout=60):
    lst = message_list(win)
    last = lst.GetLastChildControl()
    if last:
        scroll_to(win, lst, last, bottom=True, timeout=timeout)


# ---------------------------------------------------------------- capture

class _BIH(ctypes.Structure):
    _fields_ = [('biSize', wt.DWORD), ('biWidth', wt.LONG), ('biHeight', wt.LONG),
                ('biPlanes', wt.WORD), ('biBitCount', wt.WORD), ('biCompression', wt.DWORD),
                ('biSizeImage', wt.DWORD), ('biXPelsPerMeter', wt.LONG),
                ('biYPelsPerMeter', wt.LONG), ('biClrUsed', wt.DWORD), ('biClrImportant', wt.DWORD)]


def capture_window(hwnd):
    """PrintWindow the whole window (works behind other windows and on other desktops)."""
    r = wt.RECT()
    _u32.GetWindowRect(hwnd, ctypes.byref(r))
    w, h = r.right - r.left, r.bottom - r.top
    screen = _u32.GetDC(None)
    dc = _gdi.CreateCompatibleDC(screen)
    bmp = _gdi.CreateCompatibleBitmap(screen, w, h)
    old = _gdi.SelectObject(dc, bmp)
    try:
        if not _u32.PrintWindow(hwnd, dc, PW_RENDERFULLCONTENT):
            raise LineError('PrintWindow failed')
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


def shot_item(win, index, path, timeout=60):
    """Save a picture of message item `index`, scrolling it into view first."""
    lst = message_list(win)
    items = lst.GetChildren()
    if not -len(items) <= index < len(items):
        raise LineError(f'no item {index}: the chat window holds {len(items)} items')
    item = items[index]
    scroll_to(win, lst, item, timeout=timeout)
    view, r = lst.BoundingRectangle, item.BoundingRectangle
    (wx, wy, ww, wh), bgra = capture_window(win.NativeWindowHandle)
    scroll_to_bottom(win)
    top, bottom = max(r.top, view.top), min(r.bottom, view.bottom)
    if bottom <= top:
        raise LineError('the message could not be scrolled into view')
    box = (max(view.left - wx, 0), top - wy, min(view.right - wx, ww), bottom - wy)
    write_png(path, bgra, ww, box)
    return {'path': os.path.abspath(path), 'w': box[2] - box[0], 'h': box[3] - box[1],
            'clipped': top - r.top > 4 or r.bottom - bottom > 4, 'item': item.Name[:80]}


# ---------------------------------------------------------------- commands

def emit(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + '\n')
    sys.stdout.flush()


def _text_arg(text):
    return (sys.stdin.read() if text == '-' else text).rstrip('\r\n')


def cmd_chats(args):
    for name in [row.Name for row in chat_rows()[:args.n]]:     # read all first: safe to retry
        emit({'row': name})


def _is_group(win, name):
    header = chat_header(win, name)
    return bool(header and header['group'])


def cmd_read(args):
    win = chat_window(args.name)
    if args.load:
        load_history(win)
    group, sent = _is_group(win, args.name), recently_sent(args.name)
    msgs = with_dates([mark_own(parse_item(raw, args.name, group), sent) for raw in read_names(win)])
    msgs = msgs[-args.n:] if args.n else msgs
    if args.md:
        sys.stdout.write(to_markdown(args.name, msgs))
        return
    for msg in msgs:
        if not args.raw:
            msg.pop('raw')
        emit(msg)


def cmd_load(args):
    emit({'chat': args.name, **load_history(chat_window(args.name), timeout=args.timeout)})


def cmd_send(args):
    text = _text_arg(args.text)
    stage(args.name, text)
    if args.stage:
        emit({'staged': True, 'chat': args.name, 'text': text})
        return
    result = commit(args.name, text)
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


def _load_state(path):
    try:
        with open(path, encoding='utf-8') as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _save_state(path, state):
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(state, f, ensure_ascii=False)
    os.replace(tmp, path)


def cmd_watch(args):
    saved = _load_state(args.state) if args.state else {}
    state, groups = {}, {}

    def report(name, raws, **extra):
        sent = recently_sent(name) if raws else set()
        for raw in raws:
            msg = mark_own(parse_item(raw, name, groups[name]), sent)
            if msg.get('dir') == 'in' or msg.get('media') == 'call' or args.all:
                msg.pop('raw')
                emit({'event': 'message', 'chat': name, **extra, **msg})

    for name in args.names:
        win = chat_window(name, open_if_missing=not args.no_open)
        groups[name] = _is_group(win, name)
        names = read_names(win)
        state[name] = [norm_key(n) for n in names[-5:]]       # the last few identify the position
        missed = new_since(saved[name], names) if saved.get(name) else []
        emit({'event': 'watching', 'chat': name, 'items': len(names), 'group': groups[name],
              **({'resync': True} if missed is None else {})})
        report(name, missed or [], catchup=True)
    if args.state:
        _save_state(args.state, state)

    stop_at = time.time() + args.minutes * 60 if args.minutes else None
    down = {}                                           # chat -> last error, reported once
    while stop_at is None or time.time() < stop_at:
        time.sleep(args.interval)
        changed = False
        for name in args.names:
            try:
                added, names = added_since(chat_window(name, open_if_missing=args.reopen), state[name])
            except UIA_ERRORS as e:                     # window closed, or an item vanished mid-read
                if down.get(name) != str(e):
                    emit({'event': 'error', 'chat': name, 'why': str(e)})
                    down[name] = str(e)
                continue
            if down.pop(name, None) is not None:
                emit({'event': 'back', 'chat': name})
            if added is None:
                emit({'event': 'resync', 'chat': name})
                added = []
            keys = [norm_key(n) for n in names[-5:]]
            if keys != state[name]:
                changed = True
            state[name] = keys
            report(name, added)
        if changed and args.state:
            _save_state(args.state, state)
    emit({'event': 'stopped'})


def cmd_shot(args):
    emit(shot_item(chat_window(args.name), args.item, args.out))


def cmd_tree(args):
    for c, depth in auto.WalkControl(chat_window(args.name), maxDepth=40):
        emit({'d': depth, 'type': c.ControlTypeName, 'class': c.ClassName, 'name': c.Name})


RETRIES, RETRY_WAIT = 2, 2.0        # read-only commands, on a COM error


def main(argv=None):
    sys.stdout.reconfigure(encoding='utf-8')
    sys.stdin.reconfigure(encoding='utf-8')
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest='cmd', required=True)

    p = sub.add_parser('chats', help='chat list rows')
    p.add_argument('-n', type=int, default=20)
    p.set_defaults(fn=cmd_chats)

    p = sub.add_parser('read', help='messages of one chat')
    p.add_argument('name')
    p.add_argument('-n', type=int, default=30, help='last N items (0: all)')
    p.add_argument('--raw', action='store_true', help='include the accessible name as LINE wrote it')
    p.add_argument('--md', action='store_true', help='Markdown table instead of JSON lines')
    p.add_argument('--load', action='store_true', help='load older history first (scrolls the chat)')
    p.set_defaults(fn=cmd_read)

    p = sub.add_parser('load', help='scroll up until all history is loaded')
    p.add_argument('name')
    p.add_argument('--timeout', type=float, default=180)
    p.set_defaults(fn=cmd_load)

    p = sub.add_parser('send', help='send one line: type, check, Enter, confirm')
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
    p.add_argument('--item', type=int, default=-1, help='item index, negative from the end')
    p.add_argument('--out', required=True)
    p.set_defaults(fn=cmd_shot)

    p = sub.add_parser('tree', help="dump a chat window's UIA tree")
    p.add_argument('name')
    p.set_defaults(fn=cmd_tree)

    args = ap.parse_args(argv)
    # Commands that only read, and print nothing until they have read everything,
    # are retried when LINE does not answer for a moment. Nothing that types,
    # scrolls or prints as it goes is retried.
    retries = RETRIES if args.fn in (cmd_chats, cmd_read) and not getattr(args, 'load', False) else 0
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


if __name__ == '__main__':
    main()
