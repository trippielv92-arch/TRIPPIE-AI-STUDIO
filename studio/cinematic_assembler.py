"""Deterministic FFmpeg scene assembly for provider-generated or imported clips.

The assembler is provider-agnostic: AI services create source scenes later,
while this module normalizes, orders, joins and optionally scores the clips.
It does not claim to generate footage, dialogue or music.
"""
import json
import re
import shutil
import subprocess
import tempfile
from pathlib import Path


class CinematicAssemblyError(RuntimeError):
    """Raised when a scene manifest or assembly operation is invalid."""


PRESETS = {
    "9:16": (1080, 1920),
    "16:9": (1920, 1080),
    "1:1": (1080, 1080),
}
DEFAULT_FPS = 30
MAX_SCENES = 100

# Fixed, reviewed filter chains; manifest input cannot inject FFmpeg expressions.
THEMES = {
    "cinematic_drama": "eq=contrast=1.08:saturation=0.92:brightness=-0.02,vignette=PI/5",
    "bright_animation": "eq=contrast=1.05:saturation=1.28:brightness=0.025",
    "fantasy": "eq=contrast=1.10:saturation=1.12:brightness=0.01,colorbalance=rs=0.025:bs=0.05",
    "documentary": "eq=contrast=1.03:saturation=0.96:brightness=0",
    "clean_education": "eq=contrast=1.04:saturation=1.06:brightness=0.01",
    "comedy": "eq=contrast=1.06:saturation=1.18:brightness=0.02",
}


def _safe_media_file(media_root: Path, relative: str, *, extensions: set[str]) -> Path:
    if not isinstance(relative, str) or not relative.strip():
        raise CinematicAssemblyError("A media file path is required.")
    supplied = Path(relative)
    if supplied.is_absolute() or ".." in supplied.parts:
        raise CinematicAssemblyError("Media paths must stay inside the media directory.")
    candidate = media_root / supplied
    current = media_root
    for part in supplied.parts:
        current = current / part
        if current.is_symlink():
            raise CinematicAssemblyError("Symbolic links are not accepted for media inputs.")
    try:
        resolved = candidate.resolve(strict=True)
        resolved.relative_to(media_root.resolve(strict=True))
    except (OSError, ValueError) as exc:
        raise CinematicAssemblyError("Media input does not exist inside the media directory.") from exc
    if not resolved.is_file() or resolved.suffix.lower() not in extensions:
        raise CinematicAssemblyError("Media input is not a supported regular file.")
    if resolved.stat().st_size <= 0:
        raise CinematicAssemblyError("Media input is empty.")
    return resolved


def validate_manifest(manifest: dict) -> dict:
    """Validate and normalize a version-1 scene manifest."""
    if not isinstance(manifest, dict):
        raise CinematicAssemblyError("Scene manifest must be a JSON object.")
    if manifest.get("version", 1) != 1:
        raise CinematicAssemblyError("Only scene manifest version 1 is supported.")
    title = manifest.get("title", "Untitled episode")
    if not isinstance(title, str) or not title.strip() or len(title) > 200:
        raise CinematicAssemblyError("Manifest title must contain 1–200 characters.")
    aspect = manifest.get("aspect_ratio", "9:16")
    if aspect not in PRESETS:
        raise CinematicAssemblyError("aspect_ratio must be 9:16, 16:9 or 1:1.")
    fps = manifest.get("fps", DEFAULT_FPS)
    if isinstance(fps, bool) or not isinstance(fps, int) or not 12 <= fps <= 60:
        raise CinematicAssemblyError("fps must be an integer between 12 and 60.")
    theme = manifest.get("theme", "cinematic_drama")
    if theme not in THEMES:
        raise CinematicAssemblyError(
            f"Unknown cinematic theme. Choose one of: {', '.join(THEMES)}."
        )
    scenes = manifest.get("scenes")
    if not isinstance(scenes, list) or not 1 <= len(scenes) <= MAX_SCENES:
        raise CinematicAssemblyError(f"Manifest must contain 1–{MAX_SCENES} scenes.")
    normalized = []
    for index, scene in enumerate(scenes, start=1):
        if not isinstance(scene, dict):
            raise CinematicAssemblyError(f"Scene {index} must be an object.")
        source = scene.get("video")
        if not isinstance(source, str) or not source.strip():
            raise CinematicAssemblyError(f"Scene {index} needs a video path.")
        label = scene.get("label", f"Scene {index}")
        if not isinstance(label, str) or len(label) > 200:
            raise CinematicAssemblyError(f"Scene {index} label is invalid.")
        normalized.append({"video": source, "label": label})
    output_name = manifest.get("output_name", "episode_assembled.mp4")
    if (
        not isinstance(output_name, str)
        or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,119}\.mp4", output_name)
    ):
        raise CinematicAssemblyError("output_name must be a safe MP4 filename.")
    music = manifest.get("music")
    if music is not None and not isinstance(music, str):
        raise CinematicAssemblyError("music must be a media-relative path or null.")
    return {
        "version": 1,
        "title": title.strip(),
        "aspect_ratio": aspect,
        "fps": fps,
        "theme": theme,
        "scenes": normalized,
        "output_name": output_name,
        "music": music,
    }


def _run(command: list[str], *, timeout: int = 900) -> subprocess.CompletedProcess:
    try:
        result = subprocess.run(
            command, capture_output=True, text=True, timeout=timeout, check=False
        )
    except FileNotFoundError as exc:
        raise CinematicAssemblyError(
            f"Required media tool is not installed: {command[0]}"
        ) from exc
    except subprocess.TimeoutExpired as exc:
        raise CinematicAssemblyError(f"Media command timed out: {command[0]}") from exc
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "Unknown FFmpeg error")[-2000:]
        raise CinematicAssemblyError(f"{command[0]} failed: {detail}")
    return result


def _has_audio(path: Path) -> bool:
    result = _run([
        "ffprobe", "-v", "error", "-select_streams", "a",
        "-show_entries", "stream=index", "-of", "csv=p=0", str(path),
    ], timeout=60)
    return bool(result.stdout.strip())


def assemble_episode(manifest: dict | str | Path, media_root: str | Path,
                     output_dir: str | Path | None = None) -> dict:
    """Normalize and concatenate ordered scene clips into a verified MP4.

    All source paths are relative to media_root. The optional music bed is
    mixed at a conservative level and trimmed to the assembled video duration.
    """
    if isinstance(manifest, (str, Path)):
        try:
            manifest = json.loads(Path(manifest).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise CinematicAssemblyError(f"Could not read scene manifest: {exc}") from exc
    spec = validate_manifest(manifest)
    root = Path(media_root).resolve()
    if not root.is_dir():
        raise CinematicAssemblyError("Media root directory does not exist.")
    incoming_root = (root / "incoming").resolve()
    if not incoming_root.is_dir():
        raise CinematicAssemblyError("media/incoming directory does not exist.")
    destination = Path(output_dir) if output_dir else incoming_root / "assembled"
    destination.mkdir(parents=True, exist_ok=True)
    destination = destination.resolve()
    try:
        destination.relative_to(incoming_root)
    except ValueError as exc:
        raise CinematicAssemblyError(
            "Assembled output must be stored inside media/incoming for QC hand-off."
        ) from exc
    output = destination / spec["output_name"]
    if output.exists() and output.is_symlink():
        raise CinematicAssemblyError("Output path cannot be a symbolic link.")

    sources = [
        _safe_media_file(root, scene["video"], extensions={".mp4", ".mov", ".mkv", ".webm"})
        for scene in spec["scenes"]
    ]
    music_path = (
        _safe_media_file(root, spec["music"], extensions={".mp3", ".wav", ".m4a", ".aac", ".ogg"})
        if spec["music"] else None
    )
    width, height = PRESETS[spec["aspect_ratio"]]
    ffmpeg = shutil.which("ffmpeg")
    ffprobe = shutil.which("ffprobe")
    if not ffmpeg or not ffprobe:
        raise CinematicAssemblyError("FFmpeg and FFprobe must both be installed.")

    with tempfile.TemporaryDirectory(prefix="trippie-assembly-") as temp_name:
        temp = Path(temp_name)
        normalized = []
        scene_durations = []
        for index, source in enumerate(sources, start=1):
            duration_result = _run([
                ffprobe, "-v", "error", "-show_entries", "format=duration",
                "-of", "default=noprint_wrappers=1:nokey=1", str(source),
            ], timeout=60)
            try:
                duration = float(duration_result.stdout.strip())
            except (TypeError, ValueError) as exc:
                raise CinematicAssemblyError(f"Scene {index} has invalid duration metadata.") from exc
            if duration <= 0:
                raise CinematicAssemblyError(f"Scene {index} has zero duration.")
            target = temp / f"scene_{index:03d}.mp4"
            command = [
                ffmpeg, "-y", "-i", str(source),
                "-vf",
                f"scale={width}:{height}:force_original_aspect_ratio=decrease,"
                f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps={spec['fps']},{THEMES[spec['theme']]}",
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
                "-pix_fmt", "yuv420p",
            ]
            if _has_audio(source):
                command += ["-af", "aresample=48000,apad", "-c:a", "aac", "-ar", "48000", "-ac", "2", "-shortest"]
            else:
                command += [
                    "-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=48000",
                    "-map", "0:v:0", "-map", "1:a:0", "-c:a", "aac", "-ar", "48000",
                    "-ac", "2", "-shortest",
                ]
            command += ["-movflags", "+faststart", str(target)]
            _run(command)
            if not target.is_file() or target.stat().st_size <= 0:
                raise CinematicAssemblyError(f"FFmpeg did not create normalized scene {index}.")
            normalized.append(target)
            scene_durations.append(duration)

        concat_file = temp / "scenes.txt"
        concat_file.write_text(
            "".join(f"file '{path.as_posix()}'\n" for path in normalized),
            encoding="utf-8",
        )
        joined = temp / "joined.mp4"
        _run([
            ffmpeg, "-y", "-f", "concat", "-safe", "0", "-i", str(concat_file),
            "-c", "copy", "-movflags", "+faststart", str(joined),
        ])
        if not joined.is_file() or joined.stat().st_size <= 0:
            raise CinematicAssemblyError("FFmpeg did not create the joined episode.")

        if music_path:
            _run([
                ffmpeg, "-y", "-i", str(joined), "-stream_loop", "-1", "-i", str(music_path),
                "-filter_complex", "[0:a:0][1:a:0]amix=inputs=2:duration=first:dropout_transition=2,volume=1.0[a]",
                "-map", "0:v:0", "-map", "[a]", "-c:v", "copy", "-c:a", "aac",
                "-shortest", "-movflags", "+faststart", str(output),
            ])
        else:
            shutil.copy2(joined, output)

    if not output.is_file() or output.stat().st_size <= 0:
        raise CinematicAssemblyError("Final episode output is missing or empty.")
    probe = _run([
        ffprobe, "-v", "error", "-show_entries", "format=duration,size",
        "-show_entries", "stream=codec_type,codec_name,width,height",
        "-of", "json", str(output),
    ], timeout=90)
    try:
        metadata = json.loads(probe.stdout)
        duration = float(metadata["format"]["duration"])
        streams = metadata.get("streams", [])
    except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
        raise CinematicAssemblyError("Final episode failed FFprobe validation.") from exc
    if duration <= 0 or not any(item.get("codec_type") == "video" for item in streams):
        raise CinematicAssemblyError("Final episode has no valid video stream.")
    scene_timeline = []
    cursor = 0.0
    for index, scene_duration in enumerate(scene_durations, start=1):
        scene_timeline.append({
            "scene_number": index,
            "start_seconds": round(cursor, 3),
            "duration_seconds": round(scene_duration, 3),
        })
        cursor += scene_duration

    return {
        "status": "assembled",
        "title": spec["title"],
        "output_path": str(output),
        "media_path": output.relative_to(root).as_posix(),
        "duration_seconds": duration,
        "width": width,
        "height": height,
        "fps": spec["fps"],
        "theme": spec["theme"],
        "scene_count": len(sources),
        "scene_timeline": scene_timeline,
        "music_mixed": bool(music_path),
        "verification": "ffprobe",
    }
