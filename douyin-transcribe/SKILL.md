---
name: douyin-transcribe
description: "Turn a Douyin (抖音) video into a timestamped transcript from its share link - fetch the video's details through a headless browser, download only the audio track, then transcribe it locally with the speech-to-text skill (Whisper large-v3, optional speaker labels). Also gives a video's title, author and length, or just its audio file. Use this whenever the user pastes a v.douyin.com or douyin.com link, or the text the Douyin app copies (复制打开抖音，看看…), and wants to know what is said in it, a transcript, subtitles, a summary, or the audio - even when they never say 'transcribe'. Triggers include Traditional Chinese like 幫我把這個抖音轉文字稿, 這支抖音在講什麼, 抖音影片轉逐字稿, 先轉一分鐘看看, 下載抖音的聲音, 幫我標誰說的, and English like 'transcribe this Douyin video', 'what does this douyin say'. Not for TikTok, and not for posting to Douyin (that is the official douyin-open-cli)."
---

# Douyin transcribe

| | |
| --- | --- |
| Entry point | `scripts/douyin.py` in this skill |
| Python | `C:\dev-workspace\tools\douyin-transcribe\venv\Scripts\python.exe` (Playwright and PyAV) |
| Browser | Playwright's own headless shell if installed, else the installed Chrome, else Edge, always headless: no window, no focus taken |
| Transcription | the `speech-to-text` skill, with its own venv; `douyin.py transcribe` calls it |
| Output | `%USERPROFILE%\Downloads\douyin\` unless `--out-dir` is given |

```powershell
$py = "C:\dev-workspace\tools\douyin-transcribe\venv\Scripts\python.exe"
$dy = "$env:USERPROFILE\.claude\skills\douyin-transcribe\scripts\douyin.py"

& $py $dy info <link>...                          # title, author, length, sizes; no download
& $py $dy audio <link>... [--first 60]            # audio only
& $py $dy transcribe <link>... [--first 60] [--speakers 2] [--prompt "..."]
```

A link is a `v.douyin.com` short link, a `www.douyin.com/video/<id>` URL, a bare id, or
the whole text the app copies (`4.38 复制打开抖音，看看【…】 https://v.douyin.com/…/`).
Several links in one call are fetched one after another. stdout is a JSON list with, per
video, `id`, `url`, `author`, `desc`, `duration_s`, `audio` and `transcripts` (the file
paths), or `error`. Progress goes to stderr. The exit code is 1 if any video failed.

## Files

Named after the video's title, as the user asked, so they can be found by eye:

```
美股昨夜血洗芯片！下周三天定全年.info.json      id, url, author, title, length
美股昨夜血洗芯片！下周三天定全年.m4a            the audio (kept: re-transcribing costs no page visit)
美股昨夜血洗芯片！下周三天定全年.txt/.srt/.json the transcript
美股昨夜血洗芯片！下周三天定全年_speakers.*     the same with --speakers (_keep-loud.* with --keep-loud)
美股昨夜血洗芯片！下周三天定全年_first60s.*     a --first 60 test (audio as .wav)
```

`title_stem()` drops hashtags, turns characters Windows refuses (`<>:"/\|?*`) into
spaces and keeps 50 characters. No usable title gives `douyin_<id>`. A different video
with the same title gets the last 6 digits of its id appended; the same video run again
keeps its name and overwrites its files. A labelled run never overwrites the plain
transcript: transcribe.py writes into a scratch folder and the results are renamed.
The video id is always in `.info.json`.

## Running it

- **Start with a short test when the user asks for one** (先測一分鐘): `--first 60`
  downloads only the first part of the audio stream (a byte range, about 1.5 MB) and cuts
  exactly 60 s. Without `--first` the whole audio is downloaded; that takes seconds even
  for a long video.
- **Transcription takes 1.3 to 1.8 times the video's length** on this CPU (measured: 9:15
  took 12.5 min, 14:25 took 25 min; with `--speakers 2` the 9:15 one took 27 min). Tell
  the user the wait, and run anything over two minutes with `run_in_background`.
- **One transcription at a time.** The speech-to-text skill's memory rule applies; for
  several videos pass them all to one call, which transcribes them in turn.
- **Speaker labels**: pass `--speakers N` only when the user wants who-said-what and the
  headcount is known (an interview is 2). The rules in the speech-to-text skill apply:
  never `auto`, labels are letters in order of first appearance. Map A and B to roles from
  what is said (the one asking questions is the interviewer) and say so.
- `--prompt` takes a natural spoken sentence with the names and jargon the video will
  use, never a description of the recording.
- **The prompt decides Traditional or Simplified.** The user reads Traditional. The
  speech-to-text default prompt (`嗯，好的。那我們開始吧。`) contains 們 and gives
  Traditional output even for mainland speech. A custom prompt with no Traditional-only
  character (`嗯，好的。今天聊美股跟芯片股。`) gave Simplified for two whole videos. So
  write custom prompts in Traditional with at least one character such as 們, 這, 說,
  個: `嗯，好的。我們今天聊美股跟芯片股。`

## After transcribing

- Names come out differently between runs (the same speaker was 刘世欢 in one run and
  劉書寬 in another): treat a name as heard, not known.
- Homophones are common and the speech-to-text skill's advice holds: quote the transcript
  as it is, correct obvious ones only in your summary and say which. Seen on finance
  videos: 暗池 as 按值/按持, 议息 as 一息/一夕, 季报 as 记报/机报, 液冷 as 夜冷, 触发 as
  出发. On an interview: 面试官 as 美食官, 校招 as 校章, 智联 as 智链.
- With `--speakers`, the first few characters after a change of speaker often land on
  the previous speaker (`B: 了` / `A: 解了…`), and short replies (对对对, 嗯) go to
  whoever was talking around them. Long turns are right. Mention it when it matters.
- For a long transcript give the path and a summary, not the whole text. Numbers and
  claims in the video are the speaker's; say you have not checked them. Point out a sales
  pitch (paid groups and courses are common at the end of finance videos).

## How it gets the audio, and why this way

Verified 2026-12-05; Douyin changes this often, so re-check here first when it breaks.

1. The short link redirects to `www.iesdouyin.com/share/video/<id>/`. That mobile share
   page **no longer carries the video data** (`_ROUTER_DATA` has no `videoInfoRes`), and
   for some videos it only shows 抱歉出错了 / 请尝试在抖音内观看. The common third-party
   recipe (parse `_ROUTER_DATA`, swap `playwm` for `play`) is dead.
2. The data APIs (`/web/api/v2/aweme/iteminfo/`, `/aweme/v1/web/aweme/detail/`) answer
   200 with an **empty body** unless the request carries the `a_bogus` signature that
   ByteDance's security SDK computes in the page. Some projects reimplement that
   algorithm in Python; it breaks whenever ByteDance changes it.
3. So `douyin.py` opens the **desktop page** `www.douyin.com/video/<id>` in a headless
   browser, lets the page sign and make its own `aweme/detail` call, and reads that JSON.
4. The JSON lists an **audio-only DASH stream** (`video.bit_rate_audio`): 21 MB against
   175 MB of 1080p video for 14 minutes. The smallest video stream is the fallback. A
   DASH audio stream starts with its index, which is what makes `--first` possible.

## Douyin's bot check

The page runs an invisible check (verify center "nocaptcha"). Until it passes, the detail
call answers 403; on some visits it never passes, and the more visits from this IP in the
last hour, the more often. Measured: a fresh browser got the data on about 2 visits in 3;
after some 30 visits in an hour, 4 in a row failed.

What the script does about it: every attempt is a new browser, up to 4 attempts with
growing pauses, 5 s between videos, and each video's details are **cached for an hour**
in `%USERPROFILE%\.cache\douyin-transcribe\`, so `info` followed by `transcribe` costs one
visit. If the cached stream urls have expired, it visits once more.

When it still fails (`no video data in 4 visits`): wait 15 to 30 minutes and run it
again, or ask the user to save the video from the app and transcribe the file with the
speech-to-text skill directly. **Do not try to get past the check**: no stealth plugins,
no `--disable-blink-features=AutomationControlled`, no faked user agent for the browser,
no captcha solvers, no proxies. The browser keeps its own `HeadlessChrome` user agent. A
run that hid the automation was refused by the permission check, rightly.

## Traps

- **Read response bodies from the main flow.** Reading a body inside a Playwright
  sync-API `response` handler while the main flow waits in short steps lost it every time:
  three empty attempts in a row although the page had the data. The handler only collects
  the Response objects.
- **Do not wait for `domcontentloaded`.** With the installed Chrome it sometimes never
  fired within 45 s; the detail call comes long before. The script waits for `commit` and
  then watches the responses.
- **Do not download the video to get the audio.** The 175 MB video stream from the
  mainland CDN stalled past four minutes; the audio stream came in under a second.
- The skill's venv has no numpy, so `cut_to_wav` reads the PyAV frame plane directly;
  `to_ndarray()` raises `ModuleNotFoundError` there.
- Image posts (图文) have no speech and are refused with a clear error.
- **Privacy**: a share link the user copied redirects with their own account id in the
  query (`share_user_id`, `u_code`). Never put a user's share link into this repo; tests
  take the link as an argument. Transcripts and audio stay in the output folder, never
  in the repo.

## The official douyin-open-cli is not the tool for this

Douyin's open platform released `douyin-open-cli` on 2026-12-04, with an agent skill.
It is closed source, so GitHub only has unrelated third-party tools. It logs in to the
**user's own** account by QR code (valid one day) and works on their own works, comments,
uploads and watch history. It does not download other people's videos, and `video text`
returns a work's caption, not its speech. Its installer is at
`https://lf-aihub.douyinpic.com/obj/developer/douyin-open-cli/install.ps1` (source: a
third-party write-up; the official guide was not found). Use it only when the user wants
to post or manage their own Douyin account.

## Setup

```powershell
$dir = "C:\dev-workspace\tools\douyin-transcribe"
New-Item -ItemType Directory -Force $dir | Out-Null
python -m venv "$dir\venv"
& "$dir\venv\Scripts\python.exe" -m pip install playwright av
```

No browser download is needed when Chrome or Edge is installed. Otherwise run
`& "$dir\venv\Scripts\python.exe" -m playwright install chromium-headless-shell`.
Transcription also needs the `speech-to-text` skill installed (`STT_PYTHON` overrides
where its Python is).

## Tests

- `tests\run.py`: offline - link parsing, stream choice, summary, image posts, cutting.
- `tests\live.py <link> [seconds]`: one link end to end (one page visit, 20 s of audio,
  about a minute of transcription).

Run both with the skill's venv Python.
