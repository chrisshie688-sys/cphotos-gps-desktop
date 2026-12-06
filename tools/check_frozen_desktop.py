"""Launch the actual frozen application; fail rather than publish an untested ZIP."""
import json
import subprocess
import sys
from pathlib import Path

# Windows CI pipes stdout as cp1252; Chinese text in a failure report must not crash the print.
sys.stdout.reconfigure(encoding='utf-8', errors='backslashreplace')
root = Path(__file__).resolve().parents[1]
executable = (root / 'dist' / 'CPhotos GPS.app' / 'Contents' / 'MacOS' / 'CPhotos GPS'
              if sys.platform == 'darwin' else root / 'dist' / 'CPhotos GPS' / 'CPhotos GPS.exe')
report = root / 'build' / 'desktop-smoke.json'
# A report left by an earlier build must never stand in for this one.
report.unlink(missing_ok=True)
completed = subprocess.run([str(executable), '--smoke-test', str(report)], timeout=180)
if not report.exists():
    raise SystemExit(f'Frozen app did not produce a report (exit {completed.returncode})')
result = json.loads(report.read_text(encoding='utf-8'))
print(json.dumps(result, ensure_ascii=False, indent=2))
assert completed.returncode == 0 and result['ok'], 'Frozen desktop verification failed'
