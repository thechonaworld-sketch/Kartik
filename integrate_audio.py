from pathlib import Path
from datetime import datetime
import re
import shutil
import sys

root = Path.home() / "muse-worker" / "engine"
worker = root / "worker.py"
source = worker.read_text()

stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
backup = worker.with_name(f"worker.py.pre_audio_{stamp}.bak")
shutil.copy2(worker, backup)

# 1. Import the tested audio engine.
if "from audio_engine import generate as generate_audio" not in source:
    anchor = "from renderer import render"
    if anchor not in source:
        raise RuntimeError("Could not locate renderer import")
    source = source.replace(
        anchor,
        anchor + "\nfrom audio_engine import generate as generate_audio",
        1
    )

# 2. Add muxing and final-output verification helpers.
helper = r'''

def mux_audio_video(video_path, audio_path, output_path, expected_duration):
    """Publish a final H.264/AAC MP4 only after full verification."""
    video_path = Path(video_path)
    audio_path = Path(audio_path)
    output_path = Path(output_path)
    temp_path = output_path.with_name(output_path.stem + ".audio.partial.mp4")

    if not video_path.exists() or video_path.stat().st_size == 0:
        raise RuntimeError("Silent video source is missing or empty")
    if not audio_path.exists() or audio_path.stat().st_size == 0:
        raise RuntimeError("Narration WAV is missing or empty")

    if temp_path.exists():
        temp_path.unlink()

    command = [
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
        "-i", str(video_path),
        "-i", str(audio_path),
        "-map", "0:v:0", "-map", "1:a:0",
        "-c:v", "copy",
        "-c:a", "aac", "-b:a", "192k",
        "-t", str(float(expected_duration)),
        "-movflags", "+faststart",
        str(temp_path)
    ]

    result = subprocess.run(
        command, capture_output=True, text=True, timeout=1800
    )
    if result.returncode != 0:
        raise RuntimeError("Audio mux failed: " + result.stderr[-2000:])

    probe = subprocess.run(
        [
            "ffprobe", "-v", "error",
            "-show_entries",
            "format=duration,size:stream=codec_type,codec_name,width,height",
            "-of", "json", str(temp_path)
        ],
        capture_output=True, text=True, timeout=60
    )
    if probe.returncode != 0:
        raise RuntimeError("Final MP4 ffprobe verification failed")

    import json
    data = json.loads(probe.stdout)
    streams = data.get("streams", [])
    video = next(
        (s for s in streams if s.get("codec_type") == "video"), None
    )
    audio = next(
        (s for s in streams if s.get("codec_type") == "audio"), None
    )
    actual = float(data.get("format", {}).get("duration", 0))

    if not video or video.get("codec_name") != "h264":
        raise RuntimeError("Final MP4 has no verified H.264 video")
    if not audio or audio.get("codec_name") != "aac":
        raise RuntimeError("Final MP4 has no verified AAC audio")
    if abs(actual - float(expected_duration)) > 1.0:
        raise RuntimeError(
            f"Final duration mismatch: {actual:.3f}s vs "
            f"{float(expected_duration):.3f}s"
        )

    # Atomic publish: the existing silent source remains untouched
    # until the new audio-video file has passed verification.
    os.replace(temp_path, output_path)

    return {
        "status": "completed",
        "output": str(output_path),
        "duration": actual,
        "video_codec": "h264",
        "audio_codec": "aac",
        "file_size": output_path.stat().st_size
    }


def inspect_completed_output(output, job):
    """Only accept a verified video that also contains AAC audio."""
    video_result = inspect_existing_video(output, job)
    if video_result is None:
        return None

    try:
        probe = subprocess.run(
            [
                "ffprobe", "-v", "error",
                "-show_entries",
                "format=duration:stream=codec_type,codec_name",
                "-of", "json", str(output)
            ],
            capture_output=True, text=True, timeout=30
        )
        if probe.returncode != 0:
            return None

        data = json.loads(probe.stdout)
        streams = data.get("streams", [])
        has_aac = any(
            s.get("codec_type") == "audio"
            and s.get("codec_name") == "aac"
            for s in streams
        )
        if not has_aac:
            return None

        video_result["status"] = "completed"
        video_result["audio_codec"] = "aac"
        return video_result
    except Exception:
        return None

'''

if "def mux_audio_video(" not in source:
    anchor = "\ndef reconcile_existing_output("
    if anchor not in source:
        raise RuntimeError("Could not locate recovery function")
    source = source.replace(anchor, helper + anchor, 1)

# 3. Recovery must accept only a final video that already has audio.
start = source.index("def reconcile_existing_output(")
end = source.index("\ndef stop(", start)

recovery = r'''def reconcile_existing_output(job_id, job, plan, manifest, manifest_path):
    """Reconcile only a fully verified audio-video final output."""
    output = COMPLETED / f"{job_id}.mp4"
    result = inspect_completed_output(output, job)

    if result is None:
        return False

    audio_manifest_path = (
        ROOT / "assets" / "audio" / job_id / "audio_manifest.json"
    )
    if not audio_manifest_path.exists():
        log(f"RECOVERY: Final MP4 has audio but audio manifest is missing: {job_id}")
        return False

    for scene in manifest.get("scenes", []):
        visual = scene.get("visual", {})
        scene["render_status"] = "passed"
        scene["audio_status"] = "generated"
        scene["visual_status"] = (
            "asset_used" if visual.get("selected_asset")
            else "procedural_fallback"
        )

    manifest["renderer_status"] = "passed"
    manifest["audio_status"] = "generated"
    manifest["audio_manifest"] = str(audio_manifest_path)
    manifest["audio_file"] = str(
        ROOT / "assets" / "audio" / job_id / "narration.wav"
    )
    save_json(manifest_path, manifest)

    plan["status"] = "completed"
    plan["video_status"] = "rendered"
    plan["audio_status"] = "generated"
    plan["video_qc"] = "passed"
    plan["audio_qc"] = "passed"
    plan["render_result"] = result
    plan["rendered_at"] = plan.get("rendered_at") or now()
    plan["completed_at"] = plan.get("completed_at") or now()
    plan["last_error"] = None
    plan["retry_after"] = None
    save_json(JOBS / f"{job_id}.json", plan)

    log(f"RECOVERY: Existing audio-video output verified: {job_id}")
    return True

'''
source = source[:start] + recovery + source[end:]

# 4. Replace render-only success path with render -> audio -> mux -> QC.
process_start = source.index("def process_job(")
start = source.index("        result = render(manifest_path)", process_start)
end = source.index("    except Exception as error:", start)

pipeline = r'''        result = render(manifest_path)

        if result.get("status") != "rendered":
            raise RuntimeError(f"Unexpected renderer result: {result}")

        silent_output = Path(result["output"])
        if not silent_output.exists() or silent_output.stat().st_size <= 0:
            raise RuntimeError("Rendered silent video missing or empty")

        manifest = json.loads(manifest_path.read_text())

        for scene in manifest.get("scenes", []):
            visual = scene.get("visual", {})
            scene["render_status"] = "passed"
            scene["visual_status"] = (
                "asset_used" if visual.get("selected_asset")
                else "procedural_fallback"
            )

        manifest["renderer_status"] = "passed"
        manifest["audio_status"] = "generating"
        save_json(manifest_path, manifest)

        log(f"AUDIO GENERATION START: {job_id}")
        generate_audio(manifest_path)

        manifest = json.loads(manifest_path.read_text())
        audio_output = Path(manifest.get("audio_file", ""))

        if not audio_output.exists():
            raise RuntimeError("Audio engine did not publish narration WAV")

        final_output = COMPLETED / f"{job_id}.mp4"
        mux_result = mux_audio_video(
            silent_output,
            audio_output,
            final_output,
            float(job_data["duration_seconds"])
        )

        # Final output is now verified to contain H.264 + AAC.
        manifest = json.loads(manifest_path.read_text())
        manifest["renderer_status"] = "passed"
        manifest["audio_status"] = "generated"
        manifest["final_output"] = str(final_output)

        for scene in manifest.get("scenes", []):
            scene["render_status"] = "passed"
            scene["audio_status"] = "generated"

        save_json(manifest_path, manifest)

        plan["status"] = "completed"
        plan["video_status"] = "rendered"
        plan["visual_status"] = "rendered_with_fallbacks"
        plan["audio_status"] = "generated"
        plan["video_qc"] = "passed"
        plan["audio_qc"] = "passed"
        plan["render_result"] = mux_result
        plan["rendered_at"] = plan.get("rendered_at") or now()
        plan["completed_at"] = now()
        plan["last_error"] = None
        plan["retry_after"] = None
        save_json(plan_path, plan)

        accepted_path = ACCEPTED / f"{job_id}.json"
        if path.exists() and path.resolve() != accepted_path.resolve():
            os.replace(path, accepted_path)

        log(
            f"JOB COMPLETED WITH AUDIO: {job_id}; "
            f"output={final_output}; size={mux_result['file_size']}"
        )

'''
source = source[:start] + pipeline + source[end:]

# 5. An audio-incomplete job must not be treated as terminal.
source = source.replace(
    'terminal_statuses = {"completed", "rendered_without_audio", "failed"}',
    'terminal_statuses = {"completed", "failed"}'
)

worker.write_text(source)

# 6. Compile before allowing restart.
import py_compile
try:
    py_compile.compile(str(worker), doraise=True)
except Exception:
    shutil.copy2(backup, worker)
    print("PATCH FAILED: original worker.py restored")
    raise

print("AUDIO INTEGRATION PATCHED")
print("Backup:", backup)
print("Worker syntax: PASSED")
print("Recovery: requires verified AAC audio")
print("Pipeline: render -> narration -> mux -> final QC")
print("Worker has NOT been stopped or restarted.")
