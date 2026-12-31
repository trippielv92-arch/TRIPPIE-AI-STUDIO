"""Create real platform-sized thumbnail images from QC-approved episode video."""

import shutil
import subprocess
import textwrap
from pathlib import Path

from .cinematic_assembler import _safe_media_file


class ThumbnailRenderError(RuntimeError):
    """Raised when a safe, verified marketing thumbnail cannot be rendered."""


SIZES = {
    "youtube": (1280, 720),
    "tiktok": (1080, 1920),
    "instagram": (1080, 1920),
    "facebook": (1280, 720),
}


def _run(command, timeout=120):
    try:
        result = subprocess.run(
            command, capture_output=True, text=True, timeout=timeout, check=False
        )
    except FileNotFoundError as exc:
        raise ThumbnailRenderError(f"Required media tool is missing: {command[0]}") from exc
    except subprocess.TimeoutExpired as exc:
        raise ThumbnailRenderError("Thumbnail rendering timed out.") from exc
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "Unknown FFmpeg error")[-2000:]
        raise ThumbnailRenderError(f"{command[0]} failed: {detail}")
    return result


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
    raise ThumbnailRenderError(
        "No supported bold font was found. Install DejaVu Sans or Liberation Sans."
    )


def _filter_path(path):
    """Escape a filesystem path for FFmpeg filter option values."""
    return str(path).replace("\\", "\\\\").replace(":", "\\:").replace("'", "\\'")


def _headline(package):
    value = package.get("hook") or package.get("platforms", {}).get("youtube", {}).get("title")
    if not isinstance(value, str) or not value.strip():
        raise ThumbnailRenderError("Marketing package needs a short hook or title.")
    value = "".join(char for char in value if char.isprintable()).strip()
    return value[:100]


def _render_one(ffmpeg, source, output, text_file, font, width, height, duration):
    headline = text_file.read_text(encoding="utf-8").strip()
    if not headline:
        raise ThumbnailRenderError("Thumbnail headline is empty.")
    font_size = 54 if width > height else 76
    margin = max(32, round(width * 0.055))
    filter_chain = (
        f"scale={width}:{height}:force_original_aspect_ratio=increase,"
        f"crop={width}:{height},"
        "drawbox=x=0:y=ih*0.58:w=iw:h=ih*0.42:color=black@0.68:t=fill,"
        f"drawtext=fontfile='{_filter_path(font)}':"
        f"textfile='{_filter_path(text_file)}':"
        f"fontcolor=white:fontsize={font_size}:line_spacing=12:"
        f"x=(w-text_w)/2:y=h-text_h-{margin}:"
        "shadowcolor=black@0.85:shadowx=2:shadowy=2"
    )
    _run([
        ffmpeg, "-y", "-ss", f"{duration * 0.5:.3f}", "-i", str(source),
        "-frames:v", "1", "-vf", filter_chain,
        "-q:v", "2", str(output),
    ])
    if not output.is_file() or output.is_symlink() or output.stat().st_size <= 0:
        raise ThumbnailRenderError("FFmpeg did not create a valid thumbnail image.")


def render_episode_thumbnails(
    media_root,
    media_path,
    package,
    output_dir,
    project_root,
):
    """Render YouTube, TikTok, Instagram and Facebook thumbnail assets.

    Source media must be a regular MP4 inside media_root. All generated files
    are written under artifacts/marketing and returned as project-relative paths.
    """
    if not isinstance(package, dict):
        raise ThumbnailRenderError("Marketing package must be an object.")
    root = Path(media_root).resolve()
    try:
        source = _safe_media_file(root, media_path, extensions={".mp4"})
    except Exception as exc:
        raise ThumbnailRenderError(f"QC-approved source video is not safe: {exc}") from exc

    project = Path(project_root).resolve()
    supplied_output = Path(output_dir)
    raw_destination = supplied_output if supplied_output.is_absolute() else project / supplied_output
    raw_marketing_root = project / "artifacts" / "marketing"
    for candidate in (
        project / "artifacts",
        raw_marketing_root,
        raw_destination,
        *raw_destination.parents,
    ):
        if candidate.exists() and candidate.is_symlink():
            raise ThumbnailRenderError(
                "Symbolic links are not accepted in marketing output paths."
            )
    marketing_root = raw_marketing_root.resolve()
    destination = raw_destination.resolve()
    try:
        destination.relative_to(marketing_root)
    except ValueError as exc:
        raise ThumbnailRenderError(
            "Thumbnail output must stay inside artifacts/marketing."
        ) from exc
    destination.mkdir(parents=True, exist_ok=True)

    ffmpeg = shutil.which("ffmpeg")
    ffprobe = shutil.which("ffprobe")
    if not ffmpeg or not ffprobe:
        raise ThumbnailRenderError("FFmpeg and FFprobe must both be installed.")

    probe = _run([
        ffprobe, "-v", "error", "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1", str(source),
    ], timeout=30)
    try:
        duration = float(probe.stdout.strip())
    except (TypeError, ValueError) as exc:
        raise ThumbnailRenderError("Source video duration is invalid.") from exc
    if duration <= 0:
        raise ThumbnailRenderError("Source video duration must be positive.")

    font = _find_font()
    hook = _headline(package)
    assets = {}
    for platform, (width, height) in SIZES.items():
        max_line = 26 if width > height else 34
        lines = textwrap.wrap(hook, width=max_line, max_lines=3, placeholder="…")
        text_file = destination / f".{platform}_headline.txt"
        output = destination / f"{platform}_thumbnail.jpg"
        text_file.write_text("\n".join(lines), encoding="utf-8")
        try:
            _render_one(
                ffmpeg, source, output, text_file, font,
                width, height, duration,
            )
        finally:
            text_file.unlink(missing_ok=True)
        assets[platform] = {
            "path": output.relative_to(project).as_posix(),
            "width": width,
            "height": height,
            "format": "jpeg",
            "source": "qc_approved_episode_frame",
        }

    return {
        "status": "generated",
        "source_media_path": str(media_path),
        "assets": assets,
    }
