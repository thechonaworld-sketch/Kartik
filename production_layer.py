import json, os, subprocess
from pathlib import Path

ROOT = Path.home() / "muse-worker"
MUSIC_DIR = ROOT / "assets" / "music"
COMPLETED = ROOT / "completed"
MUSIC_EXTS = {".mp3", ".m4a", ".aac", ".wav", ".ogg", ".flac"}

def run(cmd, timeout=1800):
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if p.returncode:
        raise RuntimeError((p.stderr or "FFmpeg failed")[-3000:])
    return p

def stamp(seconds):
    ms = max(0, int(round(float(seconds) * 1000)))
    h, ms = divmod(ms, 3600000)
    m, ms = divmod(ms, 60000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"

def write_srt(manifest, output):
    cues = []
    for scene in manifest.get("scenes", []):
        text = str(scene.get("narration") or "").strip()
        start = float(scene.get("start_seconds", 0))
        end = float(scene.get("end_seconds", start))
        if text and end > start:
            cues.append((start, end, text.replace("\r", " ").replace("\n", " ")))
    lines = []
    for i, (start, end, text) in enumerate(cues, 1):
        lines.extend([str(i), f"{stamp(start)} --> {stamp(end)}", text, ""])
    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    tmp = output.with_suffix(output.suffix + ".partial")
    tmp.write_text("\n".join(lines), encoding="utf-8")
    os.replace(tmp, output)
    return len(cues)

def probe(path):
    p = run(["ffprobe", "-v", "error", "-show_entries",
             "format=duration:stream=codec_type,codec_name,width,height",
             "-of", "json", str(path)], 60)
    data = json.loads(p.stdout)
    streams = data.get("streams", [])
    video = next((s for s in streams if s.get("codec_type") == "video"), None)
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    return data, video, audio

def mix_music(video, music, temp, duration):
    run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
         "-i", str(video), "-stream_loop", "-1", "-i", str(music),
         "-filter_complex",
         f"[1:a]volume=0.12,atrim=duration={float(duration)},asetpts=N/SR/TB[m];"
         "[0:a][m]amix=inputs=2:duration=first:dropout_transition=2[a]",
         "-map", "0:v:0", "-map", "[a]", "-c:v", "copy",
         "-c:a", "aac", "-b:a", "192k", "-t", str(float(duration)),
         "-movflags", "+faststart", str(temp)], 3600)

def finalize_production(final_output, manifest_path, job):
    final_output, manifest_path = Path(final_output), Path(manifest_path)
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    job_id = str(manifest["job_id"])
    duration = float(manifest["duration_seconds"])
    result = {"subtitles": "not_requested", "music": "not_requested", "final_qc": "pending"}

    if job.get("subtitles", True):
        srt = COMPLETED / f"{job_id}.srt"
        count = write_srt(manifest, srt)
        result.update({"subtitles": "sidecar_created", "subtitle_file": str(srt),
                       "subtitle_cues": count})

    if job.get("background_music", False):
        tracks = sorted(p for p in MUSIC_DIR.rglob("*")
                        if p.is_file() and p.suffix.lower() in MUSIC_EXTS) if MUSIC_DIR.exists() else []
        if tracks:
            requested = job.get("music_file")
            music = Path(requested) if requested else tracks[0]
            if music not in tracks:
                raise RuntimeError("music_file must refer to a file inside assets/music")
            temp = final_output.with_name(final_output.stem + ".music.partial.mp4")
            mix_music(final_output, music, temp, duration)
            probe(temp)
            os.replace(temp, final_output)
            result.update({"music": "mixed", "music_file": str(music)})
        else:
            result["music"] = "requested_but_no_track_found"

    data, video, audio = probe(final_output)
    actual = float(data.get("format", {}).get("duration", 0))
    if not video or video.get("codec_name") != "h264":
        raise RuntimeError("Master QC failed: final video is not H.264")
    if not audio or audio.get("codec_name") != "aac":
        raise RuntimeError("Master QC failed: final audio is not AAC")
    if abs(actual - duration) > 1.0:
        raise RuntimeError(f"Master QC duration mismatch: {actual:.3f}s vs {duration:.3f}s")
    result.update({"final_qc": "passed", "duration_seconds": actual,
                   "video_codec": video["codec_name"], "audio_codec": audio["codec_name"],
                   "file_size": final_output.stat().st_size})
    manifest["production_layer"] = result
    tmp = manifest_path.with_suffix(".json.partial")
    tmp.write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, manifest_path)
    return result
