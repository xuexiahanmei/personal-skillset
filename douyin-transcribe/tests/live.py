"""Live check: one Douyin link through page visit, partial download and transcription.

  C:\\dev-workspace\\tools\\douyin-transcribe\\venv\\Scripts\\python.exe tests\\live.py <link> [seconds]

Takes the link as an argument on purpose: a share link the user copied leads
to a redirect that carries their own account id, so none is kept in the repo.
Costs one page visit (or none, if the detail is cached) and about a minute of
transcription for the default 20 seconds. Results go to a temporary folder.
"""
import json
import subprocess
import sys
import tempfile
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
if len(sys.argv) < 2:
    sys.exit(__doc__)
link, secs = sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else "20"
script = Path(__file__).resolve().parent.parent / "scripts" / "douyin.py"

with tempfile.TemporaryDirectory() as tmp:
    r = subprocess.run([sys.executable, "-I", str(script), "transcribe", link, "--first", secs, "--out-dir", tmp],
                       stdout=subprocess.PIPE, text=True, encoding="utf-8")
    print(r.stdout)
    results = json.loads(r.stdout or "[]")
    txt = next((Path(p) for e in results for p in e.get("transcripts", []) if p.endswith(".txt")), None)
    lines = txt.read_text(encoding="utf-8").splitlines() if txt and txt.exists() else []
    print("\n".join(lines[:5]))
    ok = r.returncode == 0 and len(lines) > 0
    print(f"\n{'PASS' if ok else 'FAIL'}: exit {r.returncode}, {len(lines)} transcript lines")
    sys.exit(0 if ok else 1)
