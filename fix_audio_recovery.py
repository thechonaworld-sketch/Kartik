from pathlib import Path
import re
import shutil
import py_compile
from datetime import datetime

p = Path.home() / "muse-worker/engine/worker.py"
s = p.read_text()

pattern = r'terminal_statuses\s*=\s*\{\s*"completed"\s*,\s*"rendered_without_audio"\s*,\s*"failed"\s*\}'
replacement = 'terminal_statuses = {"completed", "failed"}'

updated, count = re.subn(pattern, replacement, s, count=1)
if count != 1:
    raise SystemExit("ERROR: Expected terminal_statuses block not found; no changes made.")

backup = p.with_name(
    "worker.py.pre_recovery_fix_" + datetime.now().strftime("%Y%m%d_%H%M%S") + ".bak"
)
shutil.copy2(p, backup)
p.write_text(updated)

try:
    py_compile.compile(str(p), doraise=True)
except Exception:
    shutil.copy2(backup, p)
    raise

print("RECOVERY CONDITION FIXED")
print("Backup:", backup)
print("Terminal statuses:", replacement)
print("Syntax: PASSED")
