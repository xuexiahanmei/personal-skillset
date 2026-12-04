# LINE's UI Automation tree

Measured on LINE for Windows 26.6.0.4004 with the English UI (2026-12-04). Older
builds exposed about 78 elements, none of them named. Since 26.x the Qt
accessibility bridge names everything a screen reader needs. `line_uia.py tree
NAME` dumps a chat window to check this when LINE updates.

## Contents

- [Windows](#windows)
- [Chat list](#chat-list-main-window)
- [Chat window](#chat-window)
- [Message names](#message-names)
- [Not exposed](#not-exposed)
- [History loading](#history-loading)
- [Focus: what activates a window](#focus-what-activates-a-window)

## Windows

Each top-level LINE window is a Win32 window of class `Qt663QWindowIcon` (the
number follows the Qt version) in `LINE.exe`. UIA's `ClassName` gives the Qt class:

| UIA class | Title | What |
| --- | --- | --- |
| `AllInOneWindow` | `LINE` | main window: tabs and the chat list |
| `ChatWindow` | the chat's name | one pop-out per open chat; several can be open |

Each window has eight `shadow_corner_*` / `shadow_side_*` helper windows around it.
They are not LINE content.

**Virtual desktops.** A window on another virtual desktop is cloaked
(`DWMWA_CLOAKED` = 2). It is missing from the children of the UIA desktop root, but
`EnumWindows` lists it, and `ControlFromHandle(hwnd)` reads its whole tree. So
`line_uia.py` finds windows by enumeration, never by searching from the UIA root.
**Closed to the tray**, the windows are hidden (`IsWindowVisible` false) and
nothing can be read.

## Chat list (main window)

```
AllInOneWindow
  ... TabItem "Friends" / "Chats, 36" / "Add friends" ...
  Group MainChatPanel
    Edit LcTextField "Search for chats and messages"
    List LcListView
      Button "HY, <last message>, October 1, 2026"
      Button "讀書會, 140, 3, 明天見, December 4, 2026, 讀書會"
      ...
```

- Each row is a `Button` with `InvokePattern`. Invoking it opens the chat's
  pop-out, as a double-click would. That marks the chat read, and LINE brings the
  new window to the front.
- All rows of the current filter are in the tree, offscreen ones too (148 under
  "All", not virtualized). **The filter tabs** (All / Friends / Groups / Official
  accounts / OpenChats) restrict the list to their kind. Under "Groups" there were
  30 rows: no friends, and no OpenChats. UIA does not say which tab is selected,
  and clicking one activates the main window (see Focus). If a chat is missing,
  ask the user to select "All".
- The search box (`LcTextField`) takes posted typing without taking focus, but
  **it does not find OpenChats**: searching for one returned "No results found."
- Row names put the chat name first. Groups add a member count and an unread
  count, and some rows repeat the name at the end. The fields are comma-separated,
  but names can contain commas, so a row is matched by `name` or `name + ", "` as a
  prefix and refused when two rows match.

## Chat window

```
ChatWindow "HY"
  Group LcTitleBar: Minimize / Maximize / Close
  Group ChatMessagePanel
    Button "HY"                       <- header: the chat's name
    Button "Mute chat" / "Search chat" / "Call" / "Notes" / "More"
    Group ChatMessageView
      List LcListView                 <- the messages, oldest first
        Text "April 7, 2026"
        Text "<message name>"         <- one Text per bubble; InvokePattern only, no children
        ...
      Group ChatAnnouncementPanel     <- pinned announcement, if any
    Group MessageInputPanel
      Edit AutoSuggestTextArea "Enter a message"   <- Value + Text patterns; Value '' when empty
      Button "Send file" / "Keep Memo" / "Capture screen" / "Stickers"
```

A group's header (OpenChats included) is different. An unnamed avatar button comes
first, then `Button "技術交流, 518 people"`, then "Favorite threads" among the
others. A group with one member says `食, 1 person`. `header_kind` tells the two
apart, and `read` / `watch` pick the parser from it. An OpenChat may cover the
top of the message list with a notice image (`LcImage`).

**Reading cost.** Each item's name is a cross-process UIA call, about 2 ms
(`GetChildren` plus `Name`: 58 ms for 32 items). At that rate, an OpenChat with
1000 items loaded would take about 2 s per full read. Walking back from
`GetLastChildControl` with `GetPreviousSiblingControl` gives the same last
items, in the same order, for a fixed cost (6 ms for 8). So `watch` and `send`
read only the last 30 items (`read_tail`). They read the whole list only when
the last known items are not well inside those 30.

Every message item spans the full width of the list. Neither its rectangle,
`HelpText` nor `LegacyIAccessible` (`Role` 41, empty `Description` / `Value`) tells
who sent it. Only the name does.

## Message names

| Item | Name |
| --- | --- |
| Incoming, 1:1 | `蕭炎, 你好, 4:55 PM` |
| Outgoing, read | `早安～今天也順利, 9:34 AM, Read` |
| Outgoing, not yet read | `1, 9:47 AM` |
| Reply (outgoing, unread) | `A reply to 蕭炎's message. 蕭炎's original message: 你在讀訊息的時候會搶滑鼠嗎. Reply: 我回對方., 10:23 PM, ` |
| Reply to a message since unsent | `A reply to 's message. 's original message: . Reply: 1., 8:21 PM, ` |
| Incoming reply | `A reply from 蕭炎 to 王小明's message. 王小明's original message: 在嗎. Reply: 在., 10:40 PM` |
| Photo | `蕭炎, Photos, 10:31 PM` |
| Call | `Missed call, 12:49 AM`, `Canceled, 12:37 AM`: no sender, though both were the contact's |
| Sticker | `, 10:24 PM` (outgoing; no text at all) |
| Date separator | `December 4, 2026` |
| Unsent message | `Message unsent. How to unsend discreetly` |
| Unread divider | `Unread messages below` |

In a group (an OpenChat with 518 members, about 1000 items loaded):

| Item | Name |
| --- | --- |
| Member's message | `Alice_在家, 我也用 Docker 一樣跑得動, 4:53 PM` |
| Member's reply | `A reply from Bob to Alice's message. Alice's original message: 你們都用什麼部署. Reply: 我用 Docker., 4:53 PM` |
| Reply quoting a photo, sticker or unsent message | `... Frank's original message: . Reply: ...` (empty quote) |
| Member's sticker / photo | `dan9090, , 5:30 PM` / `Frank, Photos, 5:45 PM` |
| The user's own message | `1, 11:53 PM` (no sender) |
| ... once read, in a group of 4 | `週末見, 7:51 PM, Read 2` (how many have read it) |
| The user's own sticker / photo | `, 7:57 PM, Read 2` / `Photos, 11:09 PM` |
| The user's own reply | `A reply to Frank's message. Frank's original message: . Reply: ?., 12:44 AM, ` |
| System | `Cat unsent a message.`, `Gina joined the chat.`, `Eve was banned from the OpenChat by Hank.` |

- Every one of 739 plain messages carried a sender field, and all 247 replies were
  the `A reply from S to X` form. **An OpenChat shows no read status at all.**
- Multi-line text keeps its `\n` in the name. Store names as JSON, never one per
  line.
- A LINE emoji is `U+FFFC` inside a message. Inside a reply's quoted text it is a
  raw tag, `<img src="sticon://..." alt="(funny Moon)" ...></img>`, which
  `clean_text` turns into its alt text.

Parsing (`parse_item`) works from the right end of the name:

1. Strip `, Read` (1:1) or `, Read N` (group). An unread reply ends in a bare
   `, ` instead. Any status at all means the message is outgoing. (`Read by N` is
   accepted too, though not seen.)
2. Match `, <h:mm AM|PM>` at the end. No time means a date separator or a system
   item.
3. In a 1:1 chat, a body starting with `<chat name>, ` is incoming. In a group,
   the first field is the sender. Anything else is outgoing.
4. Read the reply wrapper; `A reply from S` names the sender. Then the media
   markers: an empty text is a sticker, `Photos` is a photo.

The read status changes the name, so `norm_key` (the name without the status) is
what identifies an item between polls. Reply quotes give the sender's display
name: the user's own display name appears there, not "you".

**Limits of the format:**
- **The user's own message in a group has no sender field** (`1, 11:53 PM`, in a
  one-member group and in a group of four). Once someone reads it, `, Read N`
  marks it as outgoing. Until then, a text holding `, ` cannot be told from a
  member's message: `測試, 含逗號的群組訊息` read as a message from "測試".
  Texts that `line_uia.py` itself sent in the last hour are logged
  (`%TEMP%\line_uia_sent.json`), and `read` / `watch` turn such an item back into
  an outgoing one (`mark_own`). Texts the user typed themselves still misread
  until read. The user's own reply in a group is `A reply to`, as in 1:1.
- A member nickname containing `, ` would be split wrongly.
- An outgoing message whose text begins with `<contact>, ` would read as incoming,
  and a typed `Photos` reads as a photo.
- **An incoming reply in a 1:1 chat** is `A reply from <contact> to ...`, as in
  groups (seen on 2026-12-05). `<contact>, A reply to ...` is handled too.
- **Calls carry no sender field**, whichever side made them. A `Missed call`
  and a `Canceled` both sat on the contact's side in a capture, with the
  contact's picture. `parse_item` gives `dir: unknown`; only `shot` tells. A
  typed message reading exactly `Canceled` or `Missed call`, with no sender,
  reads as a call.
- Times only: the date comes from the last separator above (`with_dates`).
- English UI strings (`Read`, `A reply to`, `Photos`, month names). A Chinese UI
  would need new patterns.
- **Not seen yet:** videos, files, answered calls, links with previews,
  locations. (A 1:1 chat with 842 items from four days held none.)

## Not exposed

- **Reactions** (likes and other emoji): no item's name changes when one is added.
- **Which sticker it is**, and what a photo shows: use `line_uia.py shot`, which
  saves a picture of one item.
- **Who made a call**: the call item has no sender field. In a `shot`, the
  contact's side is left, with their picture.
- **Message ids**: new messages are found by matching the last 1-3 known names.
  Two identical messages sent in the same minute look like one.

## History loading

The list holds what LINE has loaded, not the whole chat. Scrolling to the top
loads older messages: a wheel posted over the list (`WM_MOUSEWHEEL`, screen
coordinates) took HY from 56 to 87 items, and an OpenChat from 32 to about 1000 in
90 s (not finished). The wheel is aimed at the middle-left of the list. Aimed near
the top, it landed on an OpenChat's notice image, and nothing scrolled. The first
four bursts of ten notches only reached the top, and the load came after that.
`load_history` keeps
scrolling until the first item is at the top of the view and the count has stayed
the same for three seconds, then scrolls back down. Loaded items stay in the
tree, above the view, with negative coordinates.

`shot` brings an item into view the same way, from any distance. It measures how
far one notch moved the item and sends the rest in proportion: an item about
58,000 px up (491 items back) was reached, captured, and the view returned to
the bottom in 35 s.

## Focus: what activates a window

Each step was measured on its own, starting with the user's own window in front,
with `GetForegroundWindow` and the cursor position read before and after:

| Step | Foreground | Cursor |
| --- | --- | --- |
| `PostMessage` click on the message box | unchanged | unchanged |
| `PostMessage` `WM_CHAR` typing | unchanged | unchanged |
| `PostMessage` Enter | unchanged | unchanged |
| `PostMessage` wheel over the list | unchanged | unchanged |
| UIA reads (names, values, rectangles) | unchanged | unchanged |
| PrintWindow capture | unchanged | unchanged |
| `PostMessage` click + typing in the main window's search box | unchanged | unchanged |
| **UIA `ValuePattern.SetValue` on the message box** | **chat window activated** | unchanged |
| **`PostMessage` click on a chat-list filter tab** (OpenChats) | **main window activated** | unchanged |
| Invoking a chat-list row (opens a window) | new window raised by LINE | unchanged |

So a posted click is not harmless in itself: on the message box and the search
box it was quiet, but on a filter tab LINE activated its own window. Measure each
new target before using it.

Qt's `SetValue` gives the box focus first, and that activates its window. When
LINE was on another virtual desktop, Windows switched the user to that desktop.
When it was on another monitor, the user's typing went into LINE. Nothing in
`line_uia.py` calls `SetValue` or `SetFocus`. Text goes in as `WM_CHAR`, and
erasing is End plus Backspace.

Backspace did not erase text put there by `SetValue`, because the caret was left
before the text. That is why `erase_box` presses End first.
