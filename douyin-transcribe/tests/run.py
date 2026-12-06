"""Offline tests for scripts/douyin.py: link parsing, stream choice, summary, cutting.

Run with the skill's venv (it needs PyAV):
  C:\\dev-workspace\\tools\\douyin-transcribe\\venv\\Scripts\\python.exe tests\\run.py

Nothing here touches the network. The live path (page visit, download,
transcription) is checked by tests/live.py, which takes a link argument.
The detail fixture is synthetic: field names follow the real aweme_detail,
values are made up.
"""
import importlib.util
import math
import struct
import sys
import tempfile
import wave
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("douyin", HERE.parent / "scripts" / "douyin.py")
douyin = importlib.util.module_from_spec(spec)
spec.loader.exec_module(douyin)

failures = 0


def check(name, got, want):
    global failures
    ok = got == want
    failures += not ok
    print(f"{'ok  ' if ok else 'FAIL'} {name}" + ("" if ok else f"\n     got  {got!r}\n     want {want!r}"))


VID = "7000000000000000001"

# ---- parse_id: what can be read without a request
check("bare id", douyin.parse_id(VID), VID)
check("desktop url", douyin.parse_id(f"https://www.douyin.com/video/{VID}?previous_page=app"), VID)
check("share page url", douyin.parse_id(f"https://www.iesdouyin.com/share/video/{VID}/?from_ssr=1"), VID)
check("note url", douyin.parse_id(f"https://www.douyin.com/note/{VID}"), VID)
check("modal_id", douyin.parse_id(f"https://www.douyin.com/user/self?modal_id={VID}"), VID)
check("short link needs a request", douyin.parse_id("https://v.douyin.com/AbCdEfG/"), None)
check("app share text needs a request",
      douyin.parse_id("4.38 复制打开抖音，看看【某人的作品】标题 https://v.douyin.com/AbCdEfG/ x@G.vs 01/12"), None)
try:
    douyin.resolve_id("no link here")
    check("text without a link raises", "no error", "ValueError")
except ValueError:
    check("text without a link raises", "ValueError", "ValueError")

# ---- streams: audio-only first, then the smallest video, then play_addr
detail = {
    "aweme_id": VID,
    "desc": "测试标题 #话题",
    "create_time": 1700000000,
    "author": {"nickname": "测试作者"},
    "images": None,
    "video": {
        "duration": 61500,
        "play_addr": {"data_size": 90_000_000, "url_list": ["https://v.example/play"]},
        "bit_rate": [
            {"bit_rate": 2_000_000, "play_addr": {"data_size": 80_000_000, "url_list": ["https://v.example/1080"]}},
            {"bit_rate": 500_000, "play_addr": {"data_size": 20_000_000, "url_list": ["https://v.example/540"]}},
        ],
        "bit_rate_audio": [{"audio_meta": {
            "bitrate": 128_000, "size": "1500000",
            "url_list": {"main_url": "https://a.example/main", "backup_url": "https://a.example/backup",
                         "fallback_url": ""}}}],
    },
}
got = [(k, b, u) for k, b, u in douyin.streams(detail)]
check("stream order", [(k, u[0]) for k, _, u in got],
      [("audio", "https://a.example/main"), ("video", "https://v.example/540"), ("video", "https://v.example/play")])
check("audio urls skip empty fallback", got[0][2], ["https://a.example/main", "https://a.example/backup"])
check("audio bitrate", got[0][1], 128_000)

no_audio = {**detail, "video": {**detail["video"], "bit_rate_audio": None}}
check("no audio stream falls back to video", next(douyin.streams(no_audio))[2], ["https://v.example/540"])

# ---- summary
s = douyin.summary(VID, detail)
check("summary fields", (s["author"], s["duration_s"], s["audio_stream_mb"], s["video_mb"], s["is_image_post"]),
      ("测试作者", 61.5, 1.5, 90.0, False))
check("summary url", s["url"], f"https://www.douyin.com/video/{VID}")

# ---- image posts are refused before any download
image_post = {**detail, "images": [{"url_list": ["https://p.example/1.jpg"]}], "video": {"duration": 0}}
try:
    douyin.download_audio(VID, image_post, Path(tempfile.gettempdir()))
    check("image post raises", "no error", "RuntimeError")
except RuntimeError as e:
    check("image post raises", "image post" in str(e), True)

# ---- title_stem: file names from the title
def stem(desc, out_dir=Path(tempfile.gettempdir()) / "no-such-douyin-dir", vid=VID):
    return douyin.title_stem(vid, {"desc": desc}, out_dir)


check("hashtags dropped", stem("美股昨夜大跌！下周怎么走 #美股 #财经"), "美股昨夜大跌！下周怎么走")
check("stuck hashtags dropped", stem("做猎头不简单 #内容太过真实 #找工作#创作灵感"), "做猎头不简单")
check("windows-illegal characters", stem('A/B: "测试"? <好> | 吗*'), "A B 测试 好 吗")
check("trailing dots and spaces", stem("标题... "), "标题")
check("length cap", len(stem("长" * 80)), 50)
check("only hashtags", stem("#话题 #另一个"), f"douyin_{VID}")
check("no title", stem(None), f"douyin_{VID}")
check("reserved name", stem("con"), f"douyin_{VID}")
with tempfile.TemporaryDirectory() as tmp:
    (Path(tmp) / "同名标题.info.json").write_text('{"id": "7000000000000999999"}', encoding="utf-8")
    check("other video with the same title", stem("同名标题", Path(tmp)), f"同名标题_{VID[-6:]}")
    check("same video again keeps the name", stem("同名标题", Path(tmp), "7000000000000999999"), "同名标题")


class Args:
    speakers = keep_loud = None


a = Args()
check("plain transcript suffix", douyin.transcript_suffix(a), "")
a.speakers = "2"
check("speakers suffix", douyin.transcript_suffix(a), "_speakers")
a.speakers, a.keep_loud = None, "2"
check("keep-loud suffix", douyin.transcript_suffix(a), "_keep-loud")

# ---- cut_to_wav: 5 s of tone in, first 2 s out as 16 kHz mono
with tempfile.TemporaryDirectory() as tmp:
    src, dst = Path(tmp) / "tone.wav", Path(tmp) / "cut.wav"
    with wave.open(str(src), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(44100)
        w.writeframes(b"".join(struct.pack("<hh", v, v) for v in
                               (int(8000 * math.sin(2 * math.pi * 440 * i / 44100)) for i in range(44100 * 5))))
    secs = douyin.cut_to_wav(src, dst, 2)
    with wave.open(str(dst)) as w:
        check("cut length", round(w.getnframes() / w.getframerate(), 2), 2.0)
        check("cut format", (w.getnchannels(), w.getframerate()), (1, 16000))
    check("cut return value", round(secs, 2), 2.0)

print(f"\n{'all passed' if not failures else f'{failures} failed'}")
sys.exit(1 if failures else 0)
