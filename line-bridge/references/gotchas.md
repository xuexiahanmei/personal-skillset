# Gotchas

Every item here was hit for real. The tree layout, the message formats and the
focus measurements are in `uia-tree.md`.

## Contents

- [Focus and the user's desktop](#focus-and-the-users-desktop)
- [Sending](#sending)
- [Opening and finding chats](#opening-and-finding-chats)
- [Watching](#watching)
- [Reading](#reading)
- [Away from the screen: disconnected or locked](#away-from-the-screen-disconnected-or-locked)
- [Encoding](#encoding)
- [Coordinates and DPI](#coordinates-and-dpi)

## Focus and the user's desktop

**`ValuePattern.SetValue` on the message box activates the chat window.** On
2026-12-04 it pulled the user from their virtual desktop to the one LINE was on.
Later, with LINE on their second monitor, their typing went into LINE. A box
holding stray keystrokes is one Enter away from sending them. Type with posted
`WM_CHAR` only; `line_uia.py` never calls `SetValue` or `SetFocus`.

**Test any new input step for focus before relying on it.** Read
`GetForegroundWindow` and the cursor position before and after, starting with
the user's own window in front. A step that starts with LINE already in front
proves nothing. One test went wrong exactly that way: the step before it had
already activated LINE.

**The user works on two monitors** with LINE on the one they are not using, and
may move LINE to another virtual desktop. Both are fine for reading and sending.
Closing LINE to the tray is not: hidden windows cannot be read at all.

**A posted click on a chat-list filter tab activated LINE's main window.**
Clicks on the message box and the search box were quiet, so "posted means
quiet" holds only for targets already measured. Do not click tabs, menus or
buttons in LINE without measuring first. If a step needs one, ask the user to do
it.

**Backspace did not erase text that `SetValue` had put in the box**, because the
caret sat before the text. `erase_box` presses End first.

## Sending

**Typing a greeting can open the sticker-suggestion panel.** Words like 你好 make
LINE offer matching stickers. Enter in that state may send a sticker instead of
the text. `commit` then reports `ok: false` / `unconfirmed`, because no bubble
with the text appears. Read the chat before trying again. (`你好～照片看起來好好吃`
went through normally on 2026-12-04.)

**Escape closes the pop-out chat window when nothing is open to dismiss.** In the
old PowerShell flow, Escape sent "just in case" before Enter closed the window,
and the send silently went nowhere. Never post Escape unless a capture shows a
popup to dismiss.

**Never report a send without the bubble.** Posting Enter proves nothing. `commit`
waits for a new outgoing item with exactly the text, and for an empty box.

**Newlines cannot be typed.** LINE sends on Enter and inserts a newline on
Shift+Enter. A posted message cannot carry the Shift state, because Qt reads it
with `GetKeyState`, and `WM_CHAR 0x0A` is swallowed. Send each line as its own
message, and say the bubbles will be separate.

**Unsend and Delete need confirmation dialogs**, which close when their window
loses activation, and right-click menus need the window active. That cannot be
done without taking focus. Ask the user to do it.

## Opening and finding chats

**Opening a chat marks its messages read, and LINE raises the new window.** Say so
before opening a chat whose unread badge the user may want to keep. Open the
chats a task needs once, at the start, and keep their windows open.

**A chat missing from the chat list usually means a filter tab is on.** With
"Groups" selected, the list held 30 groups and nothing else, so neither HY nor an
OpenChat could be found (2026-12-04). UIA does not say which tab is selected,
and clicking one takes focus: ask the user to select "All". The search box does
not find OpenChats at all.

**The main window cannot show a conversation.** It snaps back to a narrow layout
with only the chat list. Every conversation is read from its pop-out.

**Pop-out windows do not survive.** When the user closes one, its handle is dead.
`line_uia.py` looks windows up again on every call. Do not cache handles in your
own code.

**A chat whose header has no call button** usually means the other person is not
a mutual friend: they added the user, or the user has not added them back. Useful
context before answering an unfamiliar sender.

## Watching

**`watch` reports only incoming messages.** Messages the user sends from their
phone count as outgoing and are not reported (`--all` adds them). This is by
design, but it can look like the watch missed something.

**A Monitor lives 30 minutes at most.** Run `watch --minutes 29 --state FILE` and
start it again on expiry. The state file holds the last few message names of each
chat, so the next run reports what arrived in between (`catchup: true`). Without
`--state`, those messages are silently skipped. The file holds message text: keep
it in the scratchpad.

**An own message containing `, ` looks like someone else's.** Own messages carry
no sender, so `測試, 含逗號` in a group parses as "測試" saying "含逗號". A watch
would report it as incoming, and an auto-reply could answer itself. `send` logs
what it sent, and `watch` / `read` match against that log for an hour. Verified
on 2026-12-05: a comma message sent during a watch was not reported. Text the
user types on their phone is not in the log.

**A closed chat window is reported once** (`error`), then `back` when it returns.
`--reopen` reopens it, which raises the window: only with the user's agreement.

**Reading the whole list on every poll gets slow.** Each name costs about 2 ms
(measured on 32 items), so with 1000 items of an OpenChat loaded, one read would
take about 2 s, longer than the 1.5 s poll. `watch` and `send` read only the
last 30 items, and fall back to the whole list after a burst. Use `read_tail` in
new polling code too.

## Reading

**A wheel aimed near the top of the list can hit a banner.** An OpenChat's
notice image covers the top of its message list. A wheel posted 60 px below the
list's top landed on it, and `load` scrolled nothing for 60 s. `post_wheel` now
aims at the middle-left of the list.

**Names contain newlines.** Multi-line messages keep their `\n`. A dump written
one name per line was split into fragments, and they looked like messages with no
sender. Save names as JSON.

**A busy LINE used to hang a command for minutes.** On 2026-12-09 a `read` gave no
output for several minutes, then failed with COM error `-2147220991`
(`EVENT_E_ALL_SUBSCRIBERS_FAILED`, "事件無法啟動任何訂閱者"). A second `read`
started meanwhile hung behind it. A few minutes later the same `read` took
0.3 s. The window title matched and nothing in the tool was wrong: LINE did not
answer for a while. The real fault was that uiautomation's `CUIAutomation`
object has no timeouts: it does not offer `IUIAutomation2`, so each call waits
as long as the app does. `line_uia.py` now swaps in `CUIAutomation8` at import
(connection 2 s, transaction 10 s, `UIA_TIMEOUTS` is True when it worked). A
stuck call now fails in about 10 s. `chats` and `read` (without `--load`) retry
twice, 2 s apart. If `commit` hits an error after Enter, it reports
`unconfirmed`, never a plain error, because the message may already be out. Do
not start a second command while one is hung: it only queues behind it.

## Away from the screen: disconnected or locked

**Switched away (disconnected) works.** On 2026-12-05 the user chose "Switch
user", which disconnected their session from the console and gave the console to
a new session showing the sign-in screen. LINE's windows stayed open in the
disconnected session. UIA reads, `send` (posted click, `WM_CHAR`, Enter, bubble
confirmed) and `shot` (PrintWindow, a normal picture) all worked.

**During the switch, a send failed safely.** In the seconds while the session
was being switched away, reads worked, but the typed text never reached the
box: `stage` refused, and nothing was sent. Once the session was disconnected,
the same send went through.

**Locked (Win+L) has not been tested**: the user's Win+L did nothing. The old
PowerShell flow had posted input and PrintWindow working while locked. Check
`send`'s result as always, and do not promise the user it works while locked.

**Do not detect the lock from the input desktop.** The lock screen (`LockApp`)
runs on the `Default` desktop, so `OpenInputDesktop` names `Default` while it
shows. It fails (error 5) only on the sign-in screen. A test that waited for
"not `Default`" saw the lock come and go. Ask the session instead:
`WTSQuerySessionInformation(WTSSessionInfoEx)` gives `SessionFlags` (0 = locked,
1 = unlocked, on Windows 10 and later) and `SessionState` (0 = active,
4 = disconnected). `WTSGetActiveConsoleSessionId` tells whether another session
holds the console.

## Encoding

**Python here prints cp1252 by default.** `line_uia.py` reconfigures its own
stdout. Other scripts that print CJK need `PYTHONIOENCODING=utf-8`.

**curl.exe reads its command line in the ANSI code page** (Big5 here), so CJK
arguments arrive mangled. Pass text to Python on stdin through a quoted heredoc.

**PowerShell 5.1 reads BOM-less UTF-8 as ANSI.** Read files with
`[IO.File]::ReadAllText($p, [Text.Encoding]::UTF8)`.

**`grep -P` does not work in this Git Bash locale.** Use Python for anything
involving non-ASCII.

## Coordinates and DPI

**Importing `uiautomation` makes the process per-monitor DPI aware**, so UIA
rectangles and Win32 coordinates are both physical pixels (display scaling is
150% here). Mixing in coordinates read by a process that is not DPI aware puts
clicks in the wrong place.

**Click messages take client coordinates, `WM_MOUSEWHEEL` takes screen
coordinates.** On two monitors, screen coordinates can be negative. Pack them with
`& 0xFFFF`, never `<<` on a raw negative number.

**`uiautomation` logs failed searches to stdout and to `@AutomationLog.txt` in
the working directory.** One appeared in the repository root, with a window class
in it. Its stdout lines would also break the JSON lines a Monitor parses.
`line_uia.py` sends the logger to stderr, turns its file off, and cuts the search
timeout to 2 s. Do the same in any new script that imports the package, and
import `line_uia` (or copy `_use_uia8`) so UIA calls time out (Reading, "A busy
LINE").

**`uiautomation`'s own searches start from the desktop root.** They miss windows on
other virtual desktops, and they wait 10 s before raising `LookupError` when an
element is gone. Find windows with `find_window` (enumeration), and catch
`LookupError` in long-running loops.
