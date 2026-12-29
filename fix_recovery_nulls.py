from pathlib import Path
from datetime import datetime
import shutil
import py_compile

p = Path.home() / "muse-worker/engine/worker.py"
s = p.read_text()
original = s

replacements = [
    (
        'expected_duration = float(job["duration_seconds"])',
        'expected_duration = float(job.get("duration_seconds") or job.get("request", {}).get("duration_seconds") or 0)'
    ),
    (
        'retry_after = float(plan.get("retry_after", 0))',
        'retry_after = float(plan.get("retry_after") or 0)'
    ),
    (
        'float(job_data["duration_seconds"])',
        'float(job_data.get("duration_seconds") or job_data.get("request", {}).get("duration_seconds") or 0)'
    ),
]

for old, new in replacements:
    count = s.count(old)
    if count != 1:
        raise SystemExit(f"STOP: Expected exactly 1 match, found {count}: {old}")
    s = s.replace(old, new, 1)

backup = p.with_name(
    "worker.py.pre_null_fix_" + datetime.now().strftime("%Y%m%d_%H%M%S") + ".bak"
)
shutil.copy2(p, backup)
p.write_text(s)

try:
    py_compile.compile(str(p), doraise=True)
except Exception:
    p.write_text(original)
    raise

print("NULL RECOVERY PATCH PASSED")
print("Backup:", backup)
print("Duration fallback: request.duration_seconds")
print("retry_after fallback: 0")
print("Python syntax: PASSED")
