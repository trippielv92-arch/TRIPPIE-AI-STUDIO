"""Finish QC-bound episodes with burned dialogue subtitles and title/end cards."""

import json
import math
import shutil
import subprocess
import textwrap
from pathlib import Path

from .audio_assembler import dialogue_start_times
from .audio_providers import validate_audio_result
from .cinematic_assembler import _safe_media_file


class ProductionFinishingError(RuntimeError):
    """Raised when cinematic finishing cannot produce a verified MP4."""


def _run(command, timeout=900):
    try:
        result = subprocess.run(
            command, capture_output=True, text=True, timeout=timeout, check=False
        )
    except FileNotFoundError as exc:
        raise ProductionFinishingError(f"Required media tool is missing: {command[0]}") from exc
    except subprocess.TimeoutExpired as exc:
        raise ProductionFinishingError("Cinematic finishing timed out.") from exc
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "Unknown FFmpeg error")[-2500:]
        raise ProductionFinishingError(f"{command[0]} failed: {detail}")
    return result


def _filter_path(path):
    return str(path).replace("\\", "\\\\").replace(":", "\\:").replace("'", "\\'")


def _find_font():
    candidates = (
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
        Path("/usr/share/fonts/truetype/liberation2/LiberationSans-Bold.ttf"),
        Path("C:/Windows/Fonts/arialbd.ttf"),
        Path("/System/Library/Fonts/Supplemental/Arial Bold.ttf"),
    )
    for candidate in candidates:
        if candidate.is_file():
            return candidate.resolve()
    matcher = shutil.which("fc-match")
    if matcher:
        result = _run([matcher, "-f", "%{file}", "DejaVu Sans:style=Bold"], timeout=15)
        candidate = Path(result.stdout.strip())
        if candidate.is_file():
            return candidate.resolve()
    raise ProductionFinishingError(
        "No supported bold font was found. Install DejaVu Sans or Liberation Sans."
    )


def _probe_duration(ffprobe, path):
    result = _run([
        ffprobe, "-v", "error", "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1", str(path),
    ], timeout=45)
    try:
        duration = float(result.stdout.strip())
    except (TypeError, ValueError) as exc:
        raise ProductionFinishingError(f"Invalid media duration for {path.name}.") from exc
    if not math.isfinite(duration) or duration <= 0:
        raise ProductionFinishingError(f"Media duration must be positive for {path.name}.")
    return duration


def _timestamp(seconds):
    milliseconds = max(0, round(seconds * 1000))
    hours, milliseconds = divmod(milliseconds, 3_600_000)
    minutes, milliseconds = divmod(milliseconds, 60_000)
    whole_seconds, milliseconds = divmod(milliseconds, 1000)
    return f"{hours:02d}:{minutes:02d}:{whole_seconds:02d},{milliseconds:03d}"


def _safe_caption_text(value):
    return " ".join(str(value).replace("\r", " ").replace("\n", " ").split()).replace("-->", "—>")


def _write_text_file(path, value):
    path = Path(path)
    temporary = path.with_name(path.name + ".tmp")
    if path.is_symlink() or temporary.is_symlink():
        raise ProductionFinishingError("Symbolic links are not accepted for finishing text assets.")
    temporary.write_text(value, encoding="utf-8")
    temporary.replace(path)


def _write_subtitles(
    caption_path, text_dir, dialogue_lines, audio_files, dialogue_timing,
    scene_timeline, ffprobe, total_duration,
):
    if len(dialogue_lines) != len(audio_files) or len(audio_files) != len(dialogue_timing):
        raise ProductionFinishingError(
            "Dialogue lines, audio files and timing records must have equal counts."
        )
    starts = dialogue_start_times(scene_timeline, dialogue_timing)
    scenes = {scene["scene_number"]: scene for scene in scene_timeline}
    entries = []
    text_files = []
    for index, (line, audio_file, timing, start) in enumerate(
        zip(dialogue_lines, audio_files, dialogue_timing, starts), start=1
    ):
        scene = scenes[timing["scene_number"]]
        audio_duration = _probe_duration(ffprobe, audio_file)
        scene_end = float(scene["start_seconds"]) + float(scene["duration_seconds"])
        end = min(
            start["start_seconds"] + audio_duration,
            scene_end,
            total_duration,
        )
        if end <= start["start_seconds"]:
            raise ProductionFinishingError(
                f"Dialogue subtitle {index} has no visible duration inside its scene."
            )
        speaker = _safe_caption_text(line.get("character", ""))
        spoken = _safe_caption_text(line.get("text", ""))
        if not speaker or not spoken:
            raise ProductionFinishingError(f"Dialogue subtitle {index} is missing text or speaker.")
        subtitle = f"{speaker}: {spoken}"
        entries.append(
            f"{index}\n{_timestamp(start['start_seconds'])} --> {_timestamp(end)}\n{subtitle}\n"
        )
        text_file = text_dir / f"dialogue_{index:04d}.txt"
        wrapped = textwrap.wrap(subtitle, width=54, max_lines=3, placeholder="…")
        _write_text_file(text_file, "\n".join(wrapped))
        text_files.append((text_file, start["start_seconds"], end))
    caption_path.parent.mkdir(parents=True, exist_ok=True)
    _write_text_file(caption_path, "\n".join(entries))
    return text_files


def finish_episode_video(
    video_path,
    audio_result,
    dialogue_lines,
    scene_timeline,
    episode_metadata,
    media_root,
    output_path,
    project_root,
):
    """Burn dialogue captions and add an opening title plus a next-episode card."""
    root = Path(media_root).resolve()
    incoming = (root / "incoming").resolve()
    if not incoming.is_dir():
        raise ProductionFinishingError("media/incoming directory does not exist.")
    try:
        source = _safe_media_file(root, video_path, extensions={".mp4"})
    except Exception as exc:
        raise ProductionFinishingError(f"Source episode is not safe: {exc}") from exc

    supplied_output = Path(output_path)
    if supplied_output.is_absolute() or ".." in supplied_output.parts:
        raise ProductionFinishingError("Finished output must be relative to media/.")
    current = root
    for part in supplied_output.parts:
        current = current / part
        if current.is_symlink():
            raise ProductionFinishingError("Symbolic links are not accepted for finished media.")
    destination = (root / supplied_output).resolve()
    try:
        destination.relative_to(incoming)
    except ValueError as exc:
        raise ProductionFinishingError("Finished episode must remain inside media/incoming.") from exc
    if destination == source:
        raise ProductionFinishingError("Finished output must not overwrite its source.")
    destination.parent.mkdir(parents=True, exist_ok=True)

    project = Path(project_root).resolve()
    caption_root = project / "artifacts" / "captions"
    episode_id = int(episode_metadata["episode_id"])
    generation_count = int(episode_metadata["generation_count"])
    text_dir = caption_root / f"episode_{episode_id}_generation_{generation_count}" / "overlay_text"
    raw_caption_dir = caption_root / f"episode_{episode_id}_generation_{generation_count}"
    for candidate in (project / "artifacts", caption_root, raw_caption_dir, text_dir, *text_dir.parents):
        if candidate.exists() and candidate.is_symlink():
            raise ProductionFinishingError("Symbolic links are not accepted in caption output paths.")
    raw_caption_dir.mkdir(parents=True, exist_ok=True)
    text_dir.mkdir(parents=True, exist_ok=True)
    caption_path = raw_caption_dir / f"episode_{episode_id}_generation_{generation_count}.srt"

    verified_audio = validate_audio_result(
        audio_result, incoming, len(dialogue_lines)
    )
    ffmpeg = shutil.which("ffmpeg")
    ffprobe = shutil.which("ffprobe")
    if not ffmpeg or not ffprobe:
        raise ProductionFinishingError("FFmpeg and FFprobe must both be installed.")
    source_duration = _probe_duration(ffprobe, source)
    subtitle_files = _write_subtitles(
        caption_path,
        text_dir,
        dialogue_lines,
        verified_audio["dialogue_files"],
        verified_audio["dialogue_timing"],
        scene_timeline,
        ffprobe,
        source_duration,
    )
    font = _find_font()

    series_title = _safe_caption_text(episode_metadata.get("series_title", ""))
    episode_title = _safe_caption_text(episode_metadata.get("episode_title", ""))
    episode_number = int(episode_metadata.get("episode_number", 1))
    planned_count = int(episode_metadata.get("planned_episode_count", episode_number))
    if not series_title or not episode_title:
        raise ProductionFinishingError("Series and episode titles are required for the opening card.")

    title_file = text_dir / "opening_title.txt"
    _write_text_file(
        title_file,
        "\n".join([series_title, f"Episode {episode_number}: {episode_title}"]),
    )
    final_card_file = text_dir / "final_card.txt"
    _write_text_file(
        final_card_file,
        "SEASON FINALE\nThanks for watching" if episode_number >= planned_count
        else "NEXT EPISODE\nFollow to continue",
    )

    filters = [
        "drawbox=x=0:y=0:w=iw:h=ih*0.22:color=black@0.58:t=fill:"
        "enable='between(t,0.25,4.25)'",
        f"drawtext=fontfile='{_filter_path(font)}':"
        f"textfile='{_filter_path(title_file)}':fontcolor=white:fontsize=44:"
        "line_spacing=10:x=(w-text_w)/2:y=h*0.075:"
        "shadowcolor=black@0.85:shadowx=2:shadowy=2:"
        "enable='between(t,0.25,4.25)'",
    ]
    for text_file, start, end in subtitle_files:
        filters.append(
            f"drawtext=fontfile='{_filter_path(font)}':"
            f"textfile='{_filter_path(text_file)}':fontcolor=white:fontsize=34:"
            "line_spacing=8:box=1:boxcolor=black@0.66:boxborderw=12:"
            "x=(w-text_w)/2:y=h-text_h-150:"
            f"shadowcolor=black@0.85:shadowx=1:shadowy=1:"
            f"enable='between(t,{start:.3f},{end:.3f})'"
        )

    card_start = max(0.0, source_duration - 5.0)
    filters.extend([
        f"drawbox=x=0:y=0:w=iw:h=ih:color=black@0.86:t=fill:"
        f"enable='between(t,{card_start:.3f},{source_duration:.3f})'",
        f"drawtext=fontfile='{_filter_path(font)}':"
        f"textfile='{_filter_path(final_card_file)}':fontcolor=white:fontsize=54:"
        "line_spacing=16:x=(w-text_w)/2:y=(h-text_h)/2:"
        "shadowcolor=black@0.85:shadowx=2:shadowy=2:"
        f"enable='between(t,{card_start:.3f},{source_duration:.3f})'",
    ])

    _run([
        ffmpeg, "-y", "-i", str(source),
        "-vf", ",".join(filters),
        "-map", "0:v:0", "-map", "0:a:0",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
        "-pix_fmt", "yuv420p", "-c:a", "copy",
        "-movflags", "+faststart", str(destination),
    ], timeout=1800)
    if not destination.is_file() or destination.is_symlink() or destination.stat().st_size <= 0:
        raise ProductionFinishingError("FFmpeg did not create the finished MP4.")
    probe = _run([
        ffprobe, "-v", "error",
        "-show_entries", "format=duration:stream=codec_type,codec_name",
        "-of", "json", str(destination),
    ], timeout=90)
    try:
        metadata = json.loads(probe.stdout)
        final_duration = float(metadata["format"]["duration"])
        stream_types = {item.get("codec_type") for item in metadata.get("streams", [])}
    except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
        raise ProductionFinishingError("Finished MP4 failed FFprobe validation.") from exc
    if (
        not math.isfinite(final_duration)
        or final_duration <= 0
        or abs(final_duration - source_duration) > max(1.0, source_duration * 0.02)
        or not {"video", "audio"}.issubset(stream_types)
    ):
        raise ProductionFinishingError("Finished MP4 duration or streams do not match the source.")

    return {
        "status": "finished",
        "media_path": destination.relative_to(root).as_posix(),
        "caption_path": caption_path.relative_to(project).as_posix(),
        "duration_seconds": final_duration,
        "subtitle_count": len(subtitle_files),
        "opening_title": f"{series_title} — Episode {episode_number}: {episode_title}",
        "end_card": "season_finale" if episode_number >= planned_count else "next_episode",
        "verification": "ffprobe",
    }
