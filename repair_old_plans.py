import os
import re
import json
import time
import shutil
import signal
import py_compile
from pathlib import Path

ROOT = Path.home() / "muse-worker"
ENGINE = ROOT / "engine"
WORKER = ENGINE / "worker.py"

JOB_ID = "953d3d94-a294-48a5-b3ac-2f1f28eb631b"

# 1. Gracefully stop the currently running worker.
for proc in Path("/proc").glob("[0-9]*"):
    try:
        cmd = (proc / "cmdline").read_bytes().replace(b"\0", b" ").decode()
        if "/muse-worker/engine/worker.py" in cmd:
            pid = int(proc.name)
            if pid != os.getpid():
                print("Stopping worker:", pid)
                os.kill(pid, signal.SIGTERM)
    except (OSError, ValueError):
        pass

for _ in range(15):
    alive = False
    for proc in Path("/proc").glob("[0-9]*"):
        try:
            cmd = (proc / "cmdline").read_bytes()
            if b"/muse-worker/engine/worker.py" in cmd:
                alive = True
                break
        except OSError:
            pass
    if not alive:
        break
    time.sleep(1)

if alive:
    raise SystemExit("Worker did not stop safely. No files changed.")

# 2. Backup worker.
backup = WORKER.with_name("worker.py.pre_old_plan_repair.bak")
shutil.copy2(WORKER, backup)

source = WORKER.read_text()

old = '''        if plan_path.exists():
            plan = json.loads(plan_path.read_text())
            log(f"RECOVERY: Existing scene plan loaded: {job_id}")
        else:
'''

new = '''        if plan_path.exists():
            plan = json.loads(plan_path.read_text())
            log(f"RECOVERY: Existing scene plan loaded: {job_id}")

            # Detect and rebuild incomplete legacy scene plans.
            required_scene_fields = (
                "scene_number", "narration", "start_seconds",
                "end_seconds", "duration_seconds",
                "visual_prompt", "visual_settings"
            )

            scenes = plan.get("scenes")
            stale_plan = (
                not isinstance(scenes, list)
                or not scenes
                or any(
                    not isinstance(scene, dict)
                    or any(
                        field not in scene or scene[field] is None
                        for field in required_scene_fields
                    )
                    or not isinstance(scene.get("visual_prompt"), str)
                    or not scene.get("visual_prompt", "").strip()
                    for scene in scenes
                )
            )

            if stale_plan:
                request = plan.get("request")
                if not isinstance(request, dict):
                    raise ValueError("Legacy plan has no valid original request")

                request = dict(request)
                defaults = {
                    "visual_style": "cinematic",
                    "language": "English",
                    "title": "Untitled",
                    "resolution": "source",
                    "fps": "source"
                }
                for key, value in defaults.items():
                    if request.get(key) is None:
                        request[key] = value

                validate(request)
                rebuilt_scenes = build_scene_plan(request)

                plan.update({
                    "request": request,
                    "status": "scene_plan_created",
                    "scene_count": len(rebuilt_scenes),
                    "scenes": rebuilt_scenes,
                    "render_attempts": int(plan.get("render_attempts", 0))
                })

                save_json(plan_path, plan)
                log(
                    f"RECOVERY: Legacy scene plan rebuilt: {job_id}; "
                    f"scenes={len(rebuilt_scenes)}"
                )

        else:
'''

if old not in source:
    raise SystemExit("Expected worker code block not found. Backup preserved; patch not applied.")

source = source.replace(old, new, 1)
WORKER.write_text(source)

# 3. Syntax verification.
py_compile.compile(str(WORKER), doraise=True)
print("Worker syntax: PASSED")
print("Backup:", backup)

# 4. Restore the failed job under its original ID.
failed = ROOT / "failed" / f"{JOB_ID}.json"
processing = ROOT / "processing" / f"{JOB_ID}.json"
error_file = ROOT / "failed" / f"{JOB_ID}.error.json"
history = ROOT / "logs" / f"{JOB_ID}.previous_error.json"

if not failed.exists():
    raise SystemExit("Original failed job payload not found.")

if processing.exists():
    raise SystemExit("A processing copy already exists; refusing to overwrite.")

os.replace(failed, processing)

if error_file.exists():
    os.replace(error_file, history)

print("Original job restored:", processing)
print("Previous error preserved:", history.exists())
print("REPAIR PATCH INSTALLED")
