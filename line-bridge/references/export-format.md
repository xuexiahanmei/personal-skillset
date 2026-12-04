# LINE "Save chat" export

LINE desktop's `...` menu -> **Save chat** writes a whole conversation as text, and
`parse_export.py` turns that file into JSONL. Use it as ground truth to check
something against, or for a very long chat that `line_uia.py load` would have to
scroll through for minutes.

**The user saves the file themselves.** Opening the menu and the Save As dialog
needs the chat window active, so automating it takes focus. That is against this
skill's rule, which is why the old PowerShell automation was removed. Ask the user
to do `...` -> Save chat and tell you the path. Keep exports out of any repository:
they are private conversations.

```bash
python scripts/parse_export.py "$PRIVATE/wang.txt"            # -> wang.jsonl + summary
python scripts/parse_export.py "$PRIVATE/wang.txt" --sender "王小明" --sender "李小華"
```

The same export repeated gave byte-identical files. A two-year chat of 1019
messages was 40 KB.

## Format

UTF-8 without a BOM, CRLF line endings, and fields separated by a plain **space**.
The phone export uses the same layout; neither is tab-separated.

```
2024.09.18 Wednesday          date header
18:48 王小明 你考試考得怎樣        HH:MM <sender> <body>
還在等成績                     continuation of the previous message (Shift+Enter)
15:50 Message unsent.         unsent message - no sender field at all
```

A display name can contain spaces, so the sender is not "the first token".
`parse_export.py` learns the set of senders from the whole file first, then matches
the longest known name at the start of each line.

| Content | Appears as |
| --- | --- |
| Text | verbatim |
| Multi-line text | following lines with no `HH:MM` |
| Sticker | `Stickers` |
| Photo / video / file | `Photos` / `Videos` / `Files` |
| Call | its duration, e.g. `00:14` |
| Unsent message | `HH:MM Message unsent.` |
| Location | the Google Maps URL |

## What it drops

- **Reply quotes**, confirmed three ways. A reply is written as a plain line with
  nothing pointing at what it answered. The phone export does the same, and
  right-click -> Copy on a reply copies only the body. The UIA tree does carry
  them (`uia-tree.md`).
- Reactions, which the UIA tree does not carry either.
- Read receipts, and anything finer than the minute.

## Dead ends - do not re-investigate

- **The local database** `%LOCALAPPDATA%\LINE\Data\db\<id>.edb` is
  SQLCipher-encrypted: its header is not `SQLite format 3`. Reading it would mean
  pulling the key out of LINE.exe's memory.
- **Network capture**: certificates are pinned, and chats are end-to-end encrypted
  (Letter Sealing).
- **Windows notification DB** (`wpndatabase.db`) is plain SQLite with sender and
  text. But muted chats never notify, rows vanish when a toast is dismissed, and
  there are no quotes.
- **The LINE Chrome extension** is being discontinued. Its DOM bridge was removed
  from this skill.

(UI Automation used to be on this list: before 26.x the tree had no names. It is
now the main way in.)
