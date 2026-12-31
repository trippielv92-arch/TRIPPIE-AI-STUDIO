"""Provider-neutral contract for future AI video generation integrations.

No provider is selected by default. Implementations must return real files;
the studio never treats a prompt, task ID, or provider response as proof that
media was generated.
"""
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol, runtime_checkable


class VideoProviderError(RuntimeError):
    """Base exception for provider integration failures."""


class ProviderNotConfigured(VideoProviderError):
    """Raised when generation is requested without an installed provider."""


@dataclass(frozen=True)
class VideoGenerationRequest:
    episode_id: int
    prompt: str
    output_dir: Path
    aspect_ratio: str = "9:16"
    duration_seconds: int | None = None
    reference_images: tuple[Path, ...] = ()
    metadata: dict = field(default_factory=dict)


@dataclass(frozen=True)
class VideoGenerationResult:
    provider: str
    files: tuple[Path, ...]
    job_id: str | None = None
    metadata: dict = field(default_factory=dict)


@runtime_checkable
class VideoProvider(Protocol):
    """Interface implemented by each future provider adapter."""

    name: str

    def generate(self, request: VideoGenerationRequest) -> VideoGenerationResult:
        """Generate one or more actual video files for a request."""
        ...


class UnconfiguredVideoProvider:
    """Safe default: explicitly report that no real generator is connected."""

    name = "unconfigured"

    def generate(self, request: VideoGenerationRequest) -> VideoGenerationResult:
        raise ProviderNotConfigured(
            "No video-generation provider is configured. Connect an approved "
            "provider adapter before starting AI generation."
        )


_PROVIDERS: dict[str, VideoProvider] = {
    "unconfigured": UnconfiguredVideoProvider(),
}


def register_video_provider(provider: VideoProvider, *, replace: bool = False) -> None:
    """Register an adapter without coupling the studio to its vendor SDK."""
    name = str(getattr(provider, "name", "")).strip().lower()
    if not name or not name.replace("-", "").replace("_", "").isalnum():
        raise ValueError("Provider name must be a simple identifier.")
    if not callable(getattr(provider, "generate", None)):
        raise TypeError("Provider must implement generate(request).")
    if name in _PROVIDERS and not replace:
        raise ValueError(f"Video provider '{name}' is already registered.")
    _PROVIDERS[name] = provider


def get_video_provider(name: str | None = None) -> VideoProvider:
    """Return a registered provider; unconfigured is the safe default."""
    key = str(name or "unconfigured").strip().lower()
    try:
        return _PROVIDERS[key]
    except KeyError as exc:
        raise ProviderNotConfigured(
            f"Video provider '{key}' is not registered."
        ) from exc


def validate_generation_result(
    result: VideoGenerationResult,
    output_root: str | Path,
) -> tuple[Path, ...]:
    """Accept only non-empty regular files located inside the output root."""
    if not isinstance(result, VideoGenerationResult):
        raise TypeError("Provider must return VideoGenerationResult.")
    if not result.files:
        raise VideoProviderError("Provider returned no output files.")
    root = Path(output_root).resolve()
    verified = []
    for supplied in result.files:
        path = Path(supplied)
        if path.is_symlink():
            raise VideoProviderError("Provider output cannot be a symbolic link.")
        try:
            resolved = path.resolve(strict=True)
            resolved.relative_to(root)
        except (OSError, ValueError) as exc:
            raise VideoProviderError(
                "Provider output must exist inside the configured output directory."
            ) from exc
        if not resolved.is_file() or resolved.stat().st_size <= 0:
            raise VideoProviderError("Provider output is not a non-empty file.")
        if resolved.suffix.lower() not in {".mp4", ".mov", ".webm", ".mkv"}:
            raise VideoProviderError("Provider output has an unsupported video format.")
        verified.append(resolved)
    return tuple(verified)
