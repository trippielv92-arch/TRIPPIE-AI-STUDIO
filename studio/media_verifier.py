"""Technical verification for incoming video files.

A successful result means the file is readable by FFmpeg.
It does not certify creative quality, child safety, or owner approval.
"""

import json
import subprocess
from pathlib import Path


class MediaVerificationError(ValueError):
    """Raised when a media file fails technical verification."""


def verify_incoming_video(relative_path, media_root, timeout=90):
    """Verify a video stored beneath media/incoming.

    Args:
        relative_path: Path relative to media_root, e.g. incoming/episode.mp4.
        media_root: The studio media directory.
        timeout: Maximum seconds allowed for each FFmpeg process.

    Returns:
        A dictionary containing verified technical metadata.
    """
    if not isinstance(relative_path, str) or not relative_path.strip():
        raise MediaVerificationError("A media path is required.")

    supplied = Path(relative_path)

    if supplied.is_absolute() or ".." in supplied.parts:
        raise MediaVerificationError("Unsafe media path.")

    if supplied.suffix.lower() != ".mp4":
        raise MediaVerificationError("Only MP4 files are accepted currently.")

    root = Path(media_root).resolve()
    incoming = root / "incoming"

    if not incoming.is_dir():
        raise MediaVerificationError("Incoming media directory is missing.")

    candidate = root / supplied

    # Reject symbolic links in the supplied path and its parent directories.
    current = root
    for part in supplied.parts:
        current = current / part
        if current.is_symlink():
            raise MediaVerificationError("Symbolic links are not accepted.")

    try:
        resolved = candidate.resolve(strict=True)
    except (FileNotFoundError, OSError):
        raise MediaVerificationError("Media file does not exist.")

    try:
        resolved.relative_to(incoming.resolve(strict=True))
    except ValueError:
        raise MediaVerificationError(
            "Media must be stored inside media/incoming."
        )

    if not resolved.is_file():
        raise MediaVerificationError("Media path is not a regular file.")

    size = resolved.stat().st_size
    if size <= 0:
        raise MediaVerificationError("Media file is empty.")

    try:
        probe = subprocess.run(
            [
                "ffprobe",
                "-v", "error",
                "-show_entries",
                "format=duration:stream=codec_type,codec_name,width,height",
                "-of", "json",
                str(resolved),
            ],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except FileNotFoundError:
        raise MediaVerificationError("FFprobe is not installed.")
    except subprocess.TimeoutExpired:
        raise MediaVerificationError("FFprobe timed out.")

    if probe.returncode != 0:
        raise MediaVerificationError("FFprobe could not read the video.")

    try:
        metadata = json.loads(probe.stdout)
        streams = metadata.get("streams", [])
        video_streams = [
            stream for stream in streams
            if stream.get("codec_type") == "video"
        ]
        duration = float(metadata.get("format", {}).get("duration", 0))
    except (ValueError, TypeError, AttributeError):
        raise MediaVerificationError("FFprobe returned invalid metadata.")

    if not video_streams:
        raise MediaVerificationError("No video stream was found.")

    if duration <= 0:
        raise MediaVerificationError("Video duration is invalid.")

    video = video_streams[0]

    try:
        width = int(video.get("width", 0))
        height = int(video.get("height", 0))
    except (ValueError, TypeError):
        raise MediaVerificationError("Video dimensions are invalid.")

    if width < 16 or height < 16:
        raise MediaVerificationError("Video dimensions are too small.")

    try:
        decode = subprocess.run(
            [
                "ffmpeg",
                "-v", "error",
                "-i", str(resolved),
                "-f", "null",
                "-",
            ],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except FileNotFoundError:
        raise MediaVerificationError("FFmpeg is not installed.")
    except subprocess.TimeoutExpired:
        raise MediaVerificationError("FFmpeg decoding timed out.")

    if decode.returncode != 0:
        raise MediaVerificationError("FFmpeg could not decode the complete video.")

    return {
        "verified": True,
        "path": supplied.as_posix(),
        "size_bytes": size,
        "duration_seconds": duration,
        "width": width,
        "height": height,
        "video_codec": video.get("codec_name", "unknown"),
        "audio_present": any(
            stream.get("codec_type") == "audio"
            for stream in streams
        ),
        "verification_method": "ffprobe_metadata_and_ffmpeg_decode",
    }
