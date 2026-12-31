"""Timeline-aware dialogue and music mixing for assembled episodes."""
import json
import math
import shutil
import subprocess
from pathlib import Path

from .audio_providers import AudioGenerationResult, validate_audio_result
from .cinematic_assembler import _safe_media_file


class AudioAssemblyError(RuntimeError):
    """Raised when dialogue timing or audio mixing fails."""


def dialogue_start_times(scene_timeline, dialogue_timing):
    """Convert scene-relative dialogue offsets to episode-relative start times."""
    if not isinstance(scene_timeline, list) or not scene_timeline:
        raise AudioAssemblyError("A non-empty scene timeline is required.")
    scenes = {}
    for scene in scene_timeline:
        if not isinstance(scene, dict):
            raise AudioAssemblyError("Scene timeline entries must be objects.")
        number = scene.get("scene_number")
        start = scene.get("start_seconds")
        duration = scene.get("duration_seconds")
        if (
            not isinstance(number, int) or isinstance(number, bool) or number < 1
            or isinstance(start, bool) or not isinstance(start, (int, float))
            or not math.isfinite(start) or start < 0
            or isinstance(duration, bool) or not isinstance(duration, (int, float))
            or not math.isfinite(duration) or duration <= 0
            or number in scenes
        ):
            raise AudioAssemblyError("Scene timeline contains invalid or duplicate timing.")
        scenes[number] = {"start": float(start), "duration": float(duration)}

    if not isinstance(dialogue_timing, (list, tuple)) or not dialogue_timing:
        raise AudioAssemblyError("Dialogue timing records are required.")
    starts = []
    for index, timing in enumerate(dialogue_timing, start=1):
        if not isinstance(timing, dict):
            raise AudioAssemblyError(f"Dialogue timing {index} must be an object.")
        number = timing.get("scene_number")
        offset = timing.get("offset_seconds")
        gain = timing.get("gain", 1.0)
        scene = scenes.get(number)
        if scene is None:
            raise AudioAssemblyError(f"Dialogue timing {index} references an unknown scene.")
        if (
            isinstance(offset, bool) or not isinstance(offset, (int, float))
            or not math.isfinite(offset) or offset < 0 or offset >= scene["duration"]
        ):
            raise AudioAssemblyError(f"Dialogue timing {index} falls outside its scene.")
        if (
            isinstance(gain, bool) or not isinstance(gain, (int, float))
            or not math.isfinite(gain) or not 0 <= gain <= 2
        ):
            raise AudioAssemblyError(f"Dialogue timing {index} has an invalid gain.")
        starts.append({
            "scene_number": number,
            "start_seconds": round(scene["start"] + float(offset), 3),
            "gain": float(gain),
        })
    return tuple(starts)


def _run(command, timeout=900):
    try:
        result = subprocess.run(
            command, capture_output=True, text=True, timeout=timeout, check=False
        )
    except FileNotFoundError as exc:
        raise AudioAssemblyError(f"Required media tool is missing: {command[0]}") from exc
    except subprocess.TimeoutExpired as exc:
        raise AudioAssemblyError(f"Audio mixing timed out: {command[0]}") from exc
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "Unknown FFmpeg error")[-2000:]
        raise AudioAssemblyError(f"{command[0]} failed: {detail}")
    return result


def assemble_dialogue_audio(
    video_path,
    audio_result: AudioGenerationResult,
    scene_timeline,
    media_root,
    output_path,
    original_audio_volume=0.65,
    music_volume=0.12,
):
    """Mix ordered dialogue clips onto the assembled episode using scene offsets.

    The audio provider supplies one file per script dialogue line and a
    scene-relative offset for each line. This function converts those offsets
    to episode time and mixes them with the scene audio and optional music.
    """
    root = Path(media_root).resolve()
    incoming = (root / "incoming").resolve()
    if not incoming.is_dir():
        raise AudioAssemblyError("media/incoming directory does not exist.")
    if (
        isinstance(original_audio_volume, bool)
        or not isinstance(original_audio_volume, (int, float))
        or not 0 <= original_audio_volume <= 2
        or isinstance(music_volume, bool)
        or not isinstance(music_volume, (int, float))
        or not 0 <= music_volume <= 1
    ):
        raise AudioAssemblyError("Audio mix volumes are outside their supported ranges.")

    source = _safe_media_file(root, video_path, extensions={".mp4"})
    supplied_output = Path(output_path)
    if supplied_output.is_absolute() or ".." in supplied_output.parts:
        raise AudioAssemblyError("Output path must be relative to media/.")
    output_candidate = root / supplied_output
    current = root
    for part in supplied_output.parts:
        current = current / part
        if current.is_symlink():
            raise AudioAssemblyError("Symbolic links are not accepted for audio output.")
    destination = output_candidate.resolve()
    try:
        destination.relative_to(incoming)
    except ValueError as exc:
        raise AudioAssemblyError("Mixed episode must be saved inside media/incoming.") from exc
    if destination == source:
        raise AudioAssemblyError("Mixed output must not overwrite the source episode.")
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.is_symlink():
        raise AudioAssemblyError("Output path cannot be a symbolic link.")

    verified = validate_audio_result(
        audio_result, incoming, len(audio_result.dialogue_files)
    )
    starts = dialogue_start_times(scene_timeline, verified["dialogue_timing"])
    if len(starts) != len(verified["dialogue_files"]):
        raise AudioAssemblyError("Dialogue timing and audio file counts do not match.")

    ffmpeg = shutil.which("ffmpeg")
    ffprobe = shutil.which("ffprobe")
    if not ffmpeg or not ffprobe:
        raise AudioAssemblyError("FFmpeg and FFprobe must both be installed.")

    command = [ffmpeg, "-y", "-i", str(source)]
    for audio_file in verified["dialogue_files"]:
        command += ["-i", str(audio_file)]
    music = verified["background_music"]
    if music:
        command += ["-stream_loop", "-1", "-i", str(music)]

    filters = [f"[0:a:0]volume={float(original_audio_volume):.3f}[base]"]
    labels = ["[base]"]
    for index, timing in enumerate(starts, start=1):
        delay_ms = round(timing["start_seconds"] * 1000)
        filters.append(
            f"[{index}:a:0]adelay=delays={delay_ms}|{delay_ms}:all=1,"
            f"volume={timing['gain']:.3f}[dialogue{index}]"
        )
        labels.append(f"[dialogue{index}]")
    if music:
        music_index = len(verified["dialogue_files"]) + 1
        filters.append(
            f"[{music_index}:a:0]volume={float(music_volume):.3f}[music]"
        )
        labels.append("[music]")
    filters.append(
        "".join(labels)
        + f"amix=inputs={len(labels)}:duration=first:dropout_transition=2,"
        "alimiter=limit=0.95[aout]"
    )
    command += [
        "-filter_complex", ";".join(filters),
        "-map", "0:v:0", "-map", "[aout]",
        "-c:v", "copy", "-c:a", "aac", "-b:a", "192k",
        "-shortest", "-movflags", "+faststart", str(destination),
    ]
    _run(command)

    if not destination.is_file() or destination.stat().st_size <= 0:
        raise AudioAssemblyError("FFmpeg did not create the mixed episode.")
    probe = _run([
        ffprobe, "-v", "error",
        "-show_entries", "format=duration:stream=codec_type,codec_name",
        "-of", "json", str(destination),
    ], timeout=90)
    try:
        metadata = json.loads(probe.stdout)
        duration = float(metadata["format"]["duration"])
        stream_types = {item.get("codec_type") for item in metadata.get("streams", [])}
    except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
        raise AudioAssemblyError("Mixed episode failed FFprobe validation.") from exc
    if duration <= 0 or not {"video", "audio"}.issubset(stream_types):
        raise AudioAssemblyError("Mixed episode must contain valid video and audio streams.")
    return {
        "status": "audio_mixed",
        "output_path": str(destination),
        "media_path": destination.relative_to(root).as_posix(),
        "duration_seconds": duration,
        "dialogue_line_count": len(verified["dialogue_files"]),
        "music_mixed": bool(music),
        "dialogue_start_times": starts,
        "verification": "ffprobe",
    }
