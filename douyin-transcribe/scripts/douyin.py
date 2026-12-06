"""Douyin share link -> audio -> transcript.

How it gets the video (verified 2026-12-05):
  * The mobile share page (iesdouyin.com/share/video/<id>) no longer embeds the
    video data, and for some videos only shows 请尝试在抖音内观看.
  * Its data API (/web/api/v2/aweme/iteminfo/) and the desktop one
    (/aweme/v1/web/aweme/detail/) return an empty body unless the request
    carries the a_bogus signature that ByteDance's security SDK computes in
    the page.
  * So a plain headless browser opens the desktop page
    (www.douyin.com/video/<id>), the page signs and makes its own detail call,
    and we read that JSON response. No signature is reimplemented and nothing
    hides that the browser is automated.
  * The detail JSON lists an audio-only DASH stream (bit_rate_audio), about a
    tenth of the video's size (21 MB against 175 MB for 14 minutes). That is
    all transcription needs; the smallest video stream is the fallback.

usage:
  douyin.py info <link>...
  douyin.py audio <link>... [--first SEC] [--out-dir DIR]
  douyin.py transcribe <link>... [--first SEC] [--speakers N | --keep-loud N]
                                 [--prompt TEXT] [--language zh] [--out-dir DIR]
A <link> is a v.douyin.com short link, a www.douyin.com/video/<id> URL, a bare
video id, or the whole text the app copies when you tap 分享 -> 复制链接.
"""
import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.request
import wave
from pathlib import Path

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/142.0.0.0 Safari/537.36")
DETAIL_PATH = "/aweme/v1/web/aweme/detail/"
DEFAULT_OUT = Path.home() / "Downloads" / "douyin"
# Every page visit counts against Douyin's bot check, which refuses more
# often after a few dozen visits in an hour. Reuse a fetched detail for an
# hour; its stream urls carry an expiry a few hours out.
CACHE_DIR = Path(os.environ.get("DOUYIN_CACHE", Path.home() / ".cache" / "douyin-transcribe"))
CACHE_TTL_S = 3600
STT_PYTHON = Path(os.environ.get(
    "STT_PYTHON", r"C:\dev-workspace\tools\speech-to-text\venv\Scripts\python.exe"))


def log(*a):
    print(*a, file=sys.stderr, flush=True)


# ---------------------------------------------------------------- links

def parse_id(text):
    """Return the video id if it can be read from the text alone, else None."""
    text = text.strip()
    if re.fullmatch(r"\d{15,21}", text):
        return text
    m = re.search(r"(?:/(?:video|note|slides)/|[?&](?:modal_id|vid|aweme_id)=)(\d{15,21})", text)
    return m.group(1) if m else None


def resolve_id(text):
    vid = parse_id(text)
    if vid:
        return vid
    m = re.search(r"https?://[^\s，。]+", text)
    if not m:
        raise ValueError(f"no Douyin link or video id in: {text!r}")
    req = urllib.request.Request(m.group(0), headers={"User-Agent": UA})
    for n in range(3):
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                final = r.geturl()
            break
        except OSError as e:
            if n == 2:
                raise RuntimeError(f"could not open {m.group(0)}: {e}") from None
            time.sleep(3)
    vid = parse_id(final)
    if not vid:
        raise ValueError(f"the link did not lead to a video page: {final[:120]}")
    return vid


# ---------------------------------------------------------------- browser

def launch(p):
    """Playwright's own headless shell if installed, else the installed Chrome or Edge."""
    errors = []
    for kw in ({}, {"channel": "chrome"}, {"channel": "msedge"}):
        try:
            return p.chromium.launch(headless=True, **kw)
        except Exception as e:
            errors.append(f"{kw.get('channel', 'bundled')}: {str(e).splitlines()[0]}")
    raise RuntimeError("no browser could start headless:\n  " + "\n  ".join(errors))


def cache_path(vid):
    return CACHE_DIR / f"{vid}.detail.json"


def cached_detail(vid):
    path = cache_path(vid)
    try:
        if time.time() - path.stat().st_mtime < CACHE_TTL_S:
            return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pass
    return None


def get_details(ids, refresh=False):
    """{id: aweme_detail}, from the cache when fresh, otherwise from the page."""
    out = {} if refresh else {v: d for v in ids if (d := cached_detail(v))}
    missing = [v for v in ids if v not in out]
    if missing:
        fresh = fetch_details(missing)
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        for vid, d in fresh.items():
            cache_path(vid).write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
        out.update(fresh)
    return out


def fetch_details(ids, attempts=4, wait_s=20):
    """Open www.douyin.com/video/<id> for each id and return {id: aweme_detail}.

    Douyin runs an invisible bot check (verify center "nocaptcha") on the page.
    Until it passes, the detail call answers 403; on some visits it never
    passes. Measured 2026-12-05: about 2 visits in 3 succeed, and a browser
    that has already visited fails more often. So every attempt is a fresh
    browser, as a new visitor would be, with a growing pause in between. The
    browser keeps its own user agent (HeadlessChrome): nothing here hides the
    automation, and that would not be acceptable anyway.
    """
    from playwright.sync_api import sync_playwright

    out = {}
    with sync_playwright() as p:
        for i, vid in enumerate(ids):
            if i:
                time.sleep(5)  # one visit at a time, a little apart
            for n in range(1, attempts + 1):
                browser = launch(p)
                try:
                    detail = _one_detail(browser, vid, wait_s)
                finally:
                    browser.close()
                if detail:
                    out[vid] = detail
                    break
                log(f"{vid}: attempt {n} got no video data" + (", retrying" if n < attempts else ""))
                if n < attempts:
                    time.sleep(5 * n)
            else:
                log(f"{vid}: FAILED - no video data in {attempts} visits. Either Douyin's bot "
                    "check kept refusing the browser (wait 15-30 minutes and run it again), or "
                    "the video is deleted, private or region-locked (open the link yourself).")
    return out


def _one_detail(browser, vid, wait_s):
    # Only collect Response objects in the handler. Reading a body inside a
    # sync-API event handler while the main flow waits in short steps loses it
    # (seen on 2026-12-05: three empty attempts in a row). Read bodies here.
    hits = []
    ctx = browser.new_context(viewport={"width": 1280, "height": 800}, locale="zh-CN")
    page = ctx.new_page()
    page.on("response", lambda r: hits.append(r) if DETAIL_PATH in r.url else None)
    try:
        # The detail call is made long before the page settles, and with the
        # installed Chrome DOMContentLoaded sometimes never fired within 45 s.
        # Wait only for the navigation to start, then watch for the response.
        try:
            page.goto(f"https://www.douyin.com/video/{vid}", wait_until="commit", timeout=30000)
        except Exception as e:
            log(f"  page did not open: {str(e).splitlines()[0]}")
            return None
        seen = 0
        for _ in range(int(wait_s * 2)):
            page.wait_for_timeout(500)
            while seen < len(hits):
                try:
                    d = json.loads(hits[seen].text()).get("aweme_detail")
                    if d:
                        return d
                except Exception:
                    pass
                seen += 1
    finally:
        ctx.close()
    return None


# ---------------------------------------------------------------- streams

def summary(vid, item):
    v = item.get("video") or {}
    audio = next(iter(v.get("bit_rate_audio") or []), {}).get("audio_meta") or {}
    return {
        "id": vid,
        "url": f"https://www.douyin.com/video/{vid}",
        "author": (item.get("author") or {}).get("nickname"),
        "desc": item.get("desc"),
        "create_time": item.get("create_time"),
        "duration_s": round((v.get("duration") or 0) / 1000, 1),
        "is_image_post": bool(item.get("images")),
        "audio_stream_mb": round(int(audio.get("size") or 0) / 1e6, 1) or None,
        "video_mb": round(int((v.get("play_addr") or {}).get("data_size") or 0) / 1e6, 1) or None,
    }


def streams(item):
    """Yield (kind, bitrate_bps, urls), audio-only first, then the smallest video."""
    v = item.get("video") or {}
    for a in v.get("bit_rate_audio") or []:
        m = a.get("audio_meta") or {}
        ul = m.get("url_list") or {}
        urls = [ul[k] for k in ("main_url", "backup_url", "fallback_url") if ul.get(k)]
        if urls:
            yield "audio", int(m.get("bitrate") or 0), urls
    rates = sorted(v.get("bit_rate") or [],
                   key=lambda b: (b.get("play_addr") or {}).get("data_size") or float("inf"))
    for b in rates[:1]:
        urls = (b.get("play_addr") or {}).get("url_list") or []
        if urls:
            yield "video", int(b.get("bit_rate") or 0), urls
    urls = (v.get("play_addr") or {}).get("url_list") or []
    if urls:
        yield "video", 0, urls


def fetch(urls, path, max_bytes=None):
    """Stream the first url that works into path; stop after max_bytes if given."""
    last = None
    for u in urls:
        headers = {"User-Agent": UA, "Referer": "https://www.douyin.com/"}
        if max_bytes:
            headers["Range"] = f"bytes=0-{max_bytes - 1}"
        try:
            req = urllib.request.Request(u, headers=headers)
            total = 0
            with urllib.request.urlopen(req, timeout=60) as r, open(path, "wb") as f:
                while chunk := r.read(1 << 20):
                    f.write(chunk)
                    total += len(chunk)
                    if max_bytes and total >= max_bytes:
                        break
            if total > 50_000:
                return total
            last = f"only {total} bytes"
        except Exception as e:
            last = e
    raise RuntimeError(f"every url failed, last error: {last}")


def cut_to_wav(src, dst, seconds):
    """Decode the first `seconds` of src into 16 kHz mono wav. Tolerates a truncated file."""
    import av

    rate, limit, n = 16000, int(seconds * 16000), 0
    with av.open(str(src)) as inp, wave.open(str(dst), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(rate)
        res = av.AudioResampler(format="s16", layout="mono", rate=rate)
        try:
            for frame in inp.decode(inp.streams.audio[0]):
                for f in res.resample(frame):
                    # packed s16 mono: the plane holds the samples (plus padding);
                    # to_ndarray() would need numpy, which this venv does not have
                    data = bytes(f.planes[0])[: f.samples * 2]
                    take = min(f.samples, limit - n)
                    out.writeframes(data[: take * 2])
                    n += take
                    if n >= limit:
                        return n / rate
        except av.FFmpegError as e:  # the cut-off end of a partial download
            log(f"  decoding stopped at {n / rate:.1f} s ({type(e).__name__})")
    return n / rate


WIN_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}


def title_stem(vid, item, out_dir, max_len=50):
    """File name stem from the video's title, e.g. 美股昨夜血洗芯片！下周三天定全年.

    Hashtags go, characters Windows refuses become spaces, at most max_len
    characters. No usable title gives douyin_<id>. If another video already
    uses the stem in out_dir (its .info.json has a different id), the last 6
    digits of this id are appended. The same video run again keeps its stem.
    """
    title = re.sub(r"#\S+", " ", item.get("desc") or "")
    title = re.sub(r'[<>:"/\\|?*\x00-\x1f]', " ", title)
    title = re.sub(r"\s+", " ", title).strip(" .")[:max_len].rstrip(" .")
    if not title or title.upper() in WIN_RESERVED:
        return f"douyin_{vid}"
    try:
        other = json.loads((out_dir / f"{title}.info.json").read_text(encoding="utf-8")).get("id")
        if other != vid:
            return f"{title}_{vid[-6:]}"
    except (OSError, ValueError):
        pass
    return title


def download_audio(vid, item, out_dir, first=None, stem=None):
    """Save the audio of one video as <stem>.m4a (or _firstNs.wav). Returns the path to transcribe."""
    stem = stem or f"douyin_{vid}"
    if item.get("images") and not (item.get("video") or {}).get("bit_rate_audio"):
        raise RuntimeError(f"{vid} is an image post (图文); there is no speech to transcribe")
    for kind, bps, urls in streams(item):
        ext = "m4a" if kind == "audio" else "mp4"
        # A DASH audio stream starts with its index, so its first bytes play on
        # their own; a progressive mp4 may keep its index at the end.
        partial = first and kind == "audio" and bps
        max_bytes = int(bps / 8 * first * 1.2) + 300_000 if partial else None
        path = out_dir / (f"{stem}_head.{ext}" if partial else f"{stem}.{ext}")
        try:
            size = fetch(urls, path, max_bytes)
        except RuntimeError as e:
            log(f"  {kind} stream failed ({e}), trying the next one")
            continue
        log(f"  saved {kind}: {path} ({size / 1e6:.1f} MB)")
        if not first:
            return path
        wav = out_dir / f"{stem}_first{int(first)}s.wav"
        got = cut_to_wav(path, wav, first)
        if partial:
            path.unlink(missing_ok=True)
        log(f"  cut first {got:.1f} s: {wav}")
        return wav
    raise RuntimeError(f"{vid}: no audio or video stream could be downloaded")


# ---------------------------------------------------------------- transcribe

def stt_script():
    here = Path(__file__).resolve().parents[2] / "speech-to-text" / "scripts" / "transcribe.py"
    if here.exists():
        return here
    return Path.home() / ".claude" / "skills" / "speech-to-text" / "scripts" / "transcribe.py"


def transcript_suffix(args):
    """Labelled runs get their own names, so they never overwrite the plain transcript."""
    if getattr(args, "speakers", None):
        return "_speakers"
    if getattr(args, "keep_loud", None):
        return "_keep-loud"
    return ""


def transcribe(path, args):
    """Transcribe path into <stem><suffix>.txt/.srt/.json beside it. Returns the paths."""
    script = stt_script()
    if not STT_PYTHON.exists() or not script.exists():
        raise RuntimeError(f"speech-to-text is not installed (looked for {STT_PYTHON} and {script})")
    out_dir, suffix = path.parent, transcript_suffix(args)
    # transcribe.py names its files after the input; it writes into a scratch
    # folder on the same drive and the results are renamed from there.
    with tempfile.TemporaryDirectory(dir=out_dir, prefix=".transcribe-") as tmp:
        cmd = [str(STT_PYTHON), str(script), str(path), "--out-dir", tmp]
        for opt in ("speakers", "keep_loud", "prompt", "language"):
            val = getattr(args, opt)
            if val is not None:
                cmd += [f"--{opt.replace('_', '-')}", str(val)]
        log(f"  transcribing {path.name} ...")
        r = subprocess.run(cmd, stdout=subprocess.PIPE, text=True, encoding="utf-8")
        if r.returncode:
            raise RuntimeError(f"transcribe.py exited with {r.returncode}")
        moved = []
        for line in filter(None, (s.strip() for s in r.stdout.splitlines())):
            src = Path(line)
            dest = out_dir / f"{path.stem}{suffix}{src.suffix}"
            os.replace(src, dest)
            moved.append(str(dest))
    return moved


# ---------------------------------------------------------------- main

def main():
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("info", "audio", "transcribe"):
        sp = sub.add_parser(name)
        sp.add_argument("links", nargs="+")
        if name == "info":
            continue
        sp.add_argument("--out-dir", type=Path, default=DEFAULT_OUT)
        sp.add_argument("--first", type=float, help="only the first SEC seconds")
        if name == "transcribe":
            g = sp.add_mutually_exclusive_group()
            g.add_argument("--speakers", help="label lines A, B, ... for N people")
            g.add_argument("--keep-loud", help="keep only the N people nearest the microphone")
            sp.add_argument("--prompt", help="steers wording, e.g. a sentence with names and jargon")
            sp.add_argument("--language", help="zh (default in transcribe.py), en, ja, auto")
    args = ap.parse_args()

    ids, results = [], {}
    for link in args.links:
        try:
            vid = resolve_id(link)
        except (ValueError, RuntimeError) as e:
            log(f"FAILED: {e}")
            results[link] = {"link": link, "error": str(e)}
            continue
        if vid not in ids:
            ids.append(vid)
    from_cache = {v for v in ids if cached_detail(v)}
    details = get_details(ids)
    for vid in ids:
        if vid not in details:
            results[vid] = {"id": vid, "error": "the page never returned the video data"}

    if args.cmd == "info":
        for vid in ids:
            if vid in details:
                results[vid] = summary(vid, details[vid])
        finish(results)

    # Download everything first: page visits and stream urls are what can go
    # stale or be refused, while a transcription can run for half an hour.
    args.out_dir.mkdir(parents=True, exist_ok=True)
    for vid in [v for v in ids if v in details]:
        info = summary(vid, details[vid])
        stem = title_stem(vid, details[vid], args.out_dir)
        log(f"{vid}: {info['author']} | {info['desc']} | {info['duration_s']} s -> {stem}")
        (args.out_dir / f"{stem}.info.json").write_text(
            json.dumps(info, ensure_ascii=False, indent=2), encoding="utf-8")
        try:
            try:
                path = download_audio(vid, details[vid], args.out_dir, args.first, stem)
            except RuntimeError:
                if vid not in from_cache:
                    raise
                log("  stream urls from the cache failed, fetching the page again")
                fresh = get_details([vid], refresh=True)
                if vid not in fresh:
                    raise
                details.update(fresh)
                path = download_audio(vid, details[vid], args.out_dir, args.first, stem)
            results[vid] = {**info, "audio": str(path)}
        except RuntimeError as e:
            log(f"  FAILED: {e}")
            results[vid] = {**info, "error": str(e)}

    if args.cmd == "transcribe":
        for vid, entry in results.items():
            if "audio" in entry:
                try:
                    entry["transcripts"] = transcribe(Path(entry["audio"]), args)
                except RuntimeError as e:
                    log(f"  FAILED: {e}")
                    entry["error"] = str(e)
    finish(results)


def finish(results):
    print(json.dumps(list(results.values()), ensure_ascii=False, indent=2))
    sys.exit(1 if any("error" in r for r in results.values()) else 0)


if __name__ == "__main__":
    main()
