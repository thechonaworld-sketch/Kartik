from pathlib import Path
import py_compile
import shutil

p = Path.home() / "muse-worker/engine/worker.py"
source = p.read_text()

backup = p.with_name("worker.py.pre_recovery.bak")
shutil.copy2(p, backup)

if "def inspect_existing_video(" in source:
    print("Recovery patch already installed. No changes made.")
    raise SystemExit(0)

# Add subprocess import.
source = source.replace(
    "import signal\n",
    "import signal\nimport subprocess\n",
    1
)

# Add existing-output verification.
anchor = "\ndef stop(signum, frame):\n"

helper = r'''

def inspect_existing_video(output, job):
    """Return verified video metadata, or None if output is unsuitable."""
    output = Path(output)
    if not output.exists() or output.stat().st_size <= 0:
        return None

    try:
        result = subprocess.run(
            [
                "ffprobe", "-v", "error",
                "-show_entries",
                "format=duration,size:stream=codec_type,codec_name,width,height,r_frame_rate",
                "-of", "json", str(output)
            ],
            capture_output=True, text=True, timeout=30
        )
        if result.returncode != 0:
            return None

        data = json.loads(result.stdout)
        video = next(
            s for s in data.get("streams", [])
            if s.get("codec_type") == "video"
        )

        expected_duration = float(job["duration_seconds"])
        actual_duration = float(data["format"]["duration"])

        resolution = str(job.get("resolution", "source"))
        match = re.fullmatch(r"(\d+)x(\d+)", resolution)

        if match:
            expected_width, expected_height = map(int, match.groups())
        else:
            aspect = str(job.get("aspect_ratio", "16:9"))
            try:
                a, b = map(float, aspect.split(":"))
            except Exception:
                a, b = 16, 9

            if a > b:
                expected_width, expected_height = 1920, 1080
            elif a < b:
                expected_width, expected_height = 1080, 1920
            else:
                expected_width, expected_height = 1280, 720

        fps_text = video.get("r_frame_rate", "0/1")
        numerator, denominator = map(float, fps_text.split("/"))
        actual_fps = numerator / denominator if denominator else 0

        expected_fps = float(job.get("fps", 30))

        if video.get("codec_name") != "h264":
            return None
        if video.get("width") != expected_width:
            return None
        if video.get("height") != expected_height:
            return None
        if abs(actual_duration - expected_duration) > 1.0:
            return None
        if abs(actual_fps - expected_fps) > 0.1:
            return None

        return {
            "status": "rendered",
            "output": str(output),
            "duration": actual_duration,
            "resolution": f"{expected_width}x{expected_height}",
            "fps": actual_fps,
            "file_size": output.stat().st_size,
            "recovered_existing_output": True
        }

    except Exception:
        return None


def reconcile_existing_output(job_id, job, plan, manifest, manifest_path):
    """Repair metadata without rendering a video that already passed QC."""
    output = COMPLETED / f"{job_id}.mp4"
    result = inspect_existing_video(output, job)

    if result is None:
        return False

    for scene in manifest.get("scenes", []):
        visual = scene.get("visual", {})
        scene["render_status"] = "passed"
        scene["audio_status"] = "not_generated"
        scene["visual_status"] = (
            "asset_used" if visual.get("selected_asset")
            else "procedural_fallback"
        )

    manifest["renderer_status"] = "passed"
    manifest["audio_status"] = "not_generated"
    save_json(manifest_path, manifest)

    plan["status"] = "rendered_without_audio"
    plan["video_status"] = "rendered"
    plan["visual_status"] = "rendered_with_fallbacks"
    plan["audio_status"] = "not_generated"
    plan["video_qc"] = "passed"
    plan["render_result"] = result
    plan["rendered_at"] = plan.get("rendered_at") or now()
    plan["last_error"] = None
    plan["retry_after"] = None
    save_json(JOBS / f"{job_id}.json", plan)

    log(f"RECOVERY: Existing valid video reconciled: {job_id}")
    return True

'''

if anchor not in source:
    raise SystemExit("Could not locate stop() insertion point.")

source = source.replace(anchor, helper + anchor, 1)

# Reconcile an existing output before starting another render.
anchor = "    # Respect retry limit and backoff.\n"

reconcile = '''    # Reconcile an existing valid output before rendering again.
    try:
        job_data = plan.get("request") or json.loads(path.read_text())

        if reconcile_existing_output(
            job_id, job_data, plan, manifest, manifest_path
        ):
            accepted_path = ACCEPTED / f"{job_id}.json"
            if path.exists() and path.resolve() != accepted_path.resolve():
                os.replace(path, accepted_path)
            ACTIVE_JOB = None
            return

    except Exception as error:
        log(f"OUTPUT RECOVERY CHECK ERROR: {job_id}: {error}")

'''

if anchor not in source:
    raise SystemExit("Could not locate render-attempt insertion point.")

source = source.replace(anchor, reconcile + anchor, 1)

# Do not call the generic quality_check a full production QC.
source = source.replace(
    'plan["quality_check"] = "passed"',
    'plan["video_qc"] = "passed"',
    1
)

# Scan accepted payloads for unfinished jobs.
anchor = '''            update_status()

        except Exception as error:
'''

accepted_scan = '''            # Recover accepted jobs that were waiting for later engines.
            terminal_statuses = {
                "completed",
                "rendered_without_audio",
                "failed"
            }

            for source in sorted(ACCEPTED.glob("*.json")):
                if not RUNNING:
                    break

                try:
                    plan_path = JOBS / source.name
                    if plan_path.exists():
                        existing_plan = json.loads(plan_path.read_text())
                        if existing_plan.get("status") in terminal_statuses:
                            continue

                    log(f"ACCEPTED JOB RECOVERY: {source.stem}")
                    process_job(source)

                except Exception as error:
                    log(
                        f"ACCEPTED RECOVERY ERROR: {source.stem}: "
                        f"{type(error).__name__}: {error}"
                    )

            update_status()

        except Exception as error:
'''

if anchor not in source:
    raise SystemExit("Could not locate main-loop insertion point.")

source = source.replace(anchor, accepted_scan, 1)

# Write atomically and compile.
temp = p.with_suffix(".py.new")
temp.write_text(source)
py_compile.compile(str(temp), doraise=True)
temp.replace(p)

print("RECOVERY PATCH INSTALLED")
print("Backup:", backup)
print("Syntax compilation: PASSED")
print("Accepted-job recovery: ENABLED")
print("Existing-video verification: ENABLED")
