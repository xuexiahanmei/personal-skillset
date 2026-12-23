# WeChat's UI Automation tree

Measured on 2026-12-22 and 23 with WeChat for Windows 4.2.1.11 (Qt 5.15.14, Traditional
Chinese UI, 125% display scaling), in File Transfer only. The screen was locked,
except where Focus says otherwise. `wechat_uia.py tree [NAME]` dumps the tree to check this when WeChat
updates.

## Windows

Top-level windows have the Win32 class `Qt51514QWindowIcon` (the number follows the
Qt version) and belong to `Weixin.exe`. UIA's `ClassName` tells them apart:

| UIA class | Title | What |
| --- | --- | --- |
| `mmui::MainWindow` | `WeChat` | tabs, chat list, one chat |
| `mmui::ChatSingleWindow` | the chat's name | one chat in its own window |

The tool reads and sends only in a chat's own window. The main window shows one
chat at a time, and switching it would disturb the user. Once a chat has its own
window, the main window shows an empty page for it, also after that window closes.

The tree was there without a screen reader running (`SPI_GETSCREENREADER` was 0).
If an update hides it, `tree` prints only a few lines.

## Chat list (main window)

`List` with AutomationId `session_list`. Each row is a `ListItem`,
`mmui::ChatSessionCell`, AutomationId `session_item_<chat name>`, and its name is
one line per field: `<name>\n<preview>\n<time>\n`. A preview may hold line breaks.
A chat without messages has empty fields. The official-accounts row starts its
preview with `[10則] `; how a normal unread count looks has not been seen.

Only the rows on screen are in the tree; the wheel scrolls the list. **A long fast
burst is mostly lost** to the scroll animation: 200 notches 1 ms apart moved the
list by about 7 rows, while 4 notches 20 ms apart moved it 377 px. So `rows_to_top`
repeats short bursts until nothing moves.

- UIA `Invoke` on a row only selects the chat in the main window. It does nothing
  while the window is minimized.
- **A posted double-click opens the chat's own window**, also while the main window
  is minimized. The new window becomes WeChat's active window: this takes focus.

## Chat window

| What | How to find it |
| --- | --- |
| title | `Text` whose AutomationId ends in `.current_chat_name_label` |
| kind of chat | `mmui::ChatTitleBarChatSingleView` for a 1:1 chat |
| messages | `List` `chat_message_list` |
| message box | `Edit` `chat_input_field`, with a Value pattern |

Message items:

| Class | What | Name |
| --- | --- | --- |
| `mmui::ChatTextItemView` | text | the text, line breaks kept, emoji as `[微笑]` |
| `mmui::ChatItemView` | time separator | `23:33`; after midnight the same one reads `昨天 23:33` (other forms are guesses) |

System notes are taken to be `ChatItemView` too, and any other class to be media.
Neither has been seen.

**No property tells who sent a message**: not the name, value, help text,
`LegacyIAccessible` fields or children (there are none). Every item is as wide as
the list.

## Who sent it: the avatar's side

`PrintWindow` captures the window behind others, though not minimized. In pixels at
100% scaling, the avatar is 22-58 from the list's edge and 8-44 below the item's
top; the bubble starts at 66. `avatar_side` compares how much of the left and
right avatar columns differs from the background, in either theme. Both or neither
filled gives `unknown`. A capture can lag behind the tree, so `snapshot` wants two
equal rounds 0.12 s apart. An item cut off above its avatar is `unknown` until the
next scroll step shows it.

Checked on 8 real messages (all `out`) and on the same capture mirrored (all `in`).

## The list is virtualized

Only the items on screen are in the tree, about 8 in a default window. Rectangles
are not clipped: an item half above the view reports its real top.

- **Runtime ids** stay with an item while it is on screen, and **are reused** once it
  has left - even in the same scroll, for the item coming in at the other end. With
  the same text, id and name both match a different message.
- **When a page of older messages loads** (about every 45 items in a window opened
  just before), **all ids on screen are dealt out anew**, while the scrolling goes on
  smoothly. So two screens are joined by geometry (`in_common`): a distance counts
  only if every item that should then be on both screens is there with the same
  text. Ids, then the distance the same wheel step moved before, choose between
  several.
- **A message sent while the list is scrolled up makes it jump to the bottom.** The
  new message can then have the id and the text of an earlier one, and two screens
  far apart look joined. So when a step up ends at the bottom of the list,
  `_collect` checks with one notch down, and starts over if nothing moves.
- **New messages** go by geometry and ids on one screen (`new_on_screen`). After a
  restart, a large batch or anything unclear, the last six messages are looked for
  by their texts (`find_tail`); up to two may be missing (recalled). One matching
  text is never enough: it also occurs in older messages, which would come out as
  new. Separators are left out, as they change at midnight.
- **What remains.** After a restart, new messages can be missed when the last six were
  all the same text, or when the last one was recalled and sent again. More than a
  screenful of the same text between two polls is counted short, and `read` can
  miscount a long run of identical messages where a page loads.
- **The wheel** (`WM_MOUSEWHEEL`, screen coordinates) does nothing while minimized.
  One notch moves 46 px at 125%, two 133, three 256, settled after 0.3 s. Qt hands it to whichever
  WeChat window lies under the point, so `_wheel_point` avoids points covered by
  another WeChat window.

## Input

| Step | Result |
| --- | --- |
| `WM_CHAR` to the window, no click | typed into the message box, minimized too |
| `WM_CHAR` with a surrogate pair (😀) | dropped, also behind a posted `WM_KEYDOWN` |
| `WM_CHAR` `❤️`, `☺` | typed |
| `WM_CHAR` U+000A | dropped |
| `WM_CHAR` U+2028 | a line break; the box and the message then hold `\n` |
| `WM_KEYDOWN` Return | sent; bubble after 0.2-0.4 s, minimized too |
| typed `[微笑]` | sent as WeChat's emoji |

A minimized window sits at -32000 for Windows but keeps its rectangles in UIA, so
client coordinates are taken relative to the window's own UIA rectangle.

## Focus

`GetForegroundWindow` read every 10 ms, with the user's own window (VS Code) in front:

| Step | Foreground |
| --- | --- |
| `send`, chat window open behind / minimized | unchanged |
| `read` with scrolling, chat window open behind / minimized | unchanged |
| opening a chat's window | takes focus: it becomes WeChat's active window (seen with the screen locked) |

The cursor did not move either. A minimized chat window was minimized again after
each step. Reading, sending, watching and `shot` also worked with the screen locked.

## What was run

All in File Transfer, on the final code unless noted: `read -n 0` over 161 messages,
compared one by one, across page loads; a watch restarted after 9 messages, with 12
more and two equal ones sent while it polled every 4 s (all 23 reported once, in
order); `shot` 20 items up; `chats` over a list of 37; `send` with the main window
minimized and no chat window open. The refusals (box not empty, other text in the
box, unknown chat, 😀) and `--stage` / `clear` were run on an earlier version, and are
in the unit tests.

## Setup

`uiautomation` makes the process per-monitor DPI aware, so UIA rectangles, captures
and Win32 coordinates are all physical pixels. It logs failed searches to stdout and
to a file in the working directory; the script redirects the first and turns off the
second. `line-bridge/references/gotchas.md` has more traps that apply here too
(encoding, UIA timeouts, the Monitor's 30 minutes).
