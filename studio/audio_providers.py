"""Provider-neutral speech and music generation contracts.

The default audio provider is intentionally unconfigured. Adapters can later
synthesize dialogue in script order while preserving each character's voice
profile, and optionally return a background music bed.
"""
from dataclasses import dataclass, field
from importlib.metadata import entry_points
import math
from pathlib import Path
from typing import Protocol, runtime_checkable


class AudioProviderError(RuntimeError):
    """Base exception for audio provider integration failures."""


class AudioProviderNotConfigured(AudioProviderError):
    """Raised when no audio synthesis adapter is configured."""


@dataclass(frozen=True)
class AudioGenerationRequest:
    episode_id: int
    dialogue_lines: tuple[dict, ...]
    voice_profiles: dict
    output_dir: Path
    language: str = "en"
    music_prompt: str | None = None
    metadata: dict = field(default_factory=dict)


@dataclass(frozen=True)
class AudioGenerationResult:
    provider: str
    dialogue_files: tuple[Path, ...]
    background_music: Path | None = None
    dialogue_timing: tuple[dict, ...] = ()
    metadata: dict = field(default_factory=dict)


@runtime_checkable
class AudioProvider(Protocol):
    name: str

    def generate_audio(self, request: AudioGenerationRequest) -> AudioGenerationResult:
        """Return one ordered audio file per dialogue line, plus optional music."""
        ...


class UnconfiguredAudioProvider:
    name = "unconfigured"

    def generate_audio(self, request: AudioGenerationRequest) -> AudioGenerationResult:
        raise AudioProviderNotConfigured(
            "No audio-generation provider is configured. Register an approved "
            "speech/music adapter before generating audio."
        )


_PROVIDERS: dict[str, AudioProvider] = {
    "unconfigured": UnconfiguredAudioProvider(),
}
_ENTRYPOINTS_LOADED = False
AUDIO_EXTENSIONS = {".wav", ".mp3", ".m4a", ".aac", ".ogg", ".flac"}


def register_audio_provider(provider: AudioProvider, *, replace: bool = False) -> None:
    name = str(getattr(provider, "name", "")).strip().lower()
    if not name or not name.replace("-", "").replace("_", "").isalnum():
        raise ValueError("Audio provider name must be a simple identifier.")
    if not callable(getattr(provider, "generate_audio", None)):
        raise TypeError("Audio provider must implement generate_audio(request).")
    if name in _PROVIDERS and not replace:
        raise ValueError(f"Audio provider '{name}' is already registered.")
    _PROVIDERS[name] = provider


def load_installed_audio_providers() -> tuple[str, ...]:
    global _ENTRYPOINTS_LOADED
    if _ENTRYPOINTS_LOADED:
        return tuple(sorted(_PROVIDERS))
    discovered = entry_points()
    selected = (
        discovered.select(group="trippie_ai_studio.audio_providers")
        if hasattr(discovered, "select") else
        discovered.get("trippie_ai_studio.audio_providers", [])
    )
    for entry in selected:
        try:
            candidate = entry.load()
            instance = (
                candidate()
                if callable(candidate) and not hasattr(candidate, "generate_audio")
                else candidate
            )
            register_audio_provider(instance, replace=True)
        except Exception as exc:
            raise AudioProviderError(
                f"Could not load audio provider entry point '{entry.name}': {exc}"
            ) from exc
    _ENTRYPOINTS_LOADED = True
    return tuple(sorted(_PROVIDERS))


def get_audio_provider(name: str | None = None) -> AudioProvider:
    load_installed_audio_providers()
    key = str(name or "unconfigured").strip().lower()
    try:
        return _PROVIDERS[key]
    except KeyError as exc:
        raise AudioProviderNotConfigured(
            f"Audio provider '{key}' is not registered."
        ) from exc


def _verified_audio_path(path: str | Path, root: Path) -> Path:
    supplied = Path(path)
    if supplied.is_symlink():
        raise AudioProviderError("Provider audio output cannot be a symbolic link.")
    try:
        resolved = supplied.resolve(strict=True)
        resolved.relative_to(root)
    except (OSError, ValueError) as exc:
        raise AudioProviderError(
            "Provider audio output must exist inside the configured output directory."
        ) from exc
    if (
        not resolved.is_file()
        or resolved.stat().st_size <= 0
        or resolved.suffix.lower() not in AUDIO_EXTENSIONS
    ):
        raise AudioProviderError("Provider audio output is empty or has an unsupported format.")
    return resolved


def validate_audio_result(
    result: AudioGenerationResult,
    output_root: str | Path,
    expected_dialogue_lines: int,
) -> dict:
    """Verify ordered dialogue clips and an optional background music file."""
    if not isinstance(result, AudioGenerationResult):
        raise TypeError("Audio provider must return AudioGenerationResult.")
    if (
        not isinstance(expected_dialogue_lines, int)
        or isinstance(expected_dialogue_lines, bool)
        or expected_dialogue_lines < 1
    ):
        raise ValueError("At least one dialogue line is required.")
    if len(result.dialogue_files) != expected_dialogue_lines:
        raise AudioProviderError(
            "Audio provider must return exactly one ordered file per dialogue line."
        )
    if not isinstance(result.provider, str) or not result.provider.strip():
        raise AudioProviderError("Audio provider name is missing.")
    if len(result.dialogue_timing) != expected_dialogue_lines:
        raise AudioProviderError(
            "Audio provider must return one timing record per dialogue file."
        )
    normalized_timing = []
    for index, timing in enumerate(result.dialogue_timing, start=1):
        if not isinstance(timing, dict):
            raise AudioProviderError(f"Dialogue timing {index} must be an object.")
        scene_number = timing.get("scene_number")
        offset = timing.get("offset_seconds")
        gain = timing.get("gain", 1.0)
        if (
            not isinstance(scene_number, int) or isinstance(scene_number, bool)
            or scene_number < 1
        ):
            raise AudioProviderError(f"Dialogue timing {index} has an invalid scene number.")
        if (
            isinstance(offset, bool) or not isinstance(offset, (int, float))
            or not math.isfinite(offset) or offset < 0
        ):
            raise AudioProviderError(f"Dialogue timing {index} has an invalid offset.")
        if (
            isinstance(gain, bool) or not isinstance(gain, (int, float))
            or not math.isfinite(gain) or not 0 <= gain <= 2
        ):
            raise AudioProviderError(f"Dialogue timing {index} has an invalid gain.")
        normalized_timing.append({
            "scene_number": scene_number,
            "offset_seconds": float(offset),
            "gain": float(gain),
        })
    root = Path(output_root).resolve()
    dialogue = tuple(
        _verified_audio_path(path, root) for path in result.dialogue_files
    )
    music = (
        _verified_audio_path(result.background_music, root)
        if result.background_music is not None else None
    )
    return {
        "provider": result.provider,
        "dialogue_files": dialogue,
        "background_music": music,
        "dialogue_timing": tuple(normalized_timing),
        "metadata": result.metadata,
    }
