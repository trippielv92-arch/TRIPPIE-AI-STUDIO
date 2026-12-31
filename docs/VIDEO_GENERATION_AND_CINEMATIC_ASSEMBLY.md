# Video Generation & Cinematic Assembly

## Current implementation

TRIPPIE AI STUDIO now has a vendor-neutral provider contract in
`studio/video_providers.py`. A future adapter implements
`VideoProvider.generate(VideoGenerationRequest)` and returns a
`VideoGenerationResult` containing real media files. The default provider is
`unconfigured`; no vendor API is called and no generated output is fabricated.

Provider output is accepted only when each file:
- exists and is non-empty;
- is a regular file, not a symbolic link;
- is inside the generation job's output directory; and
- uses a supported video extension.

The Video Producer worker in `studio/production_worker.py` reads the approved
episode script and saved generation/correction prompt, sends them to the
selected registered provider, validates the returned files, creates a scene
manifest, assembles the scenes, synthesizes and mixes character dialogue, burns
subtitles, adds opening/end cards, and submits the finished MP4 to technical
verification and QC. A provider or finishing failure is recorded against the
episode without falsely moving it to QC.

## Structured scene and voice hand-off

Before a provider is called, the Video Producer parses the human-reviewed
episode Markdown into ordered scene records containing location, time of day,
visual description, action, dialogue lines, sound cues and transitions. The
provider request also receives the reviewed master-story canon and structured
character profiles (appearance, personality, role and voice guidance). If the
script structure or character canon is incomplete, generation stops before an
external provider is called.

A video adapter may return either:
- one complete episode file (`output_mode: "episode"`); or
- one clip for every scripted scene in exact scene order
  (`output_mode: "scene_clips"`).

For multiple returned clips, the worker verifies the count matches the
reviewed script's scene count before creating the assembly manifest.

## Audio provider contract

Speech and music integrations use `studio/audio_providers.py`. An adapter
implements `AudioProvider.generate_audio(AudioGenerationRequest)` and returns
one audio file for every dialogue line, in the exact script order, plus an
optional background music file and one scene-relative timing record per line. The request carries:
- the character name and exact spoken line;
- scene number, location and delivery direction;
- stable appearance/personality/voice-profile guidance extracted from the
  reviewed master-story Character Canon;
- the requested language and optional music direction.

Each timing record identifies the scene number, offset within that scene and
optional gain. The cinematic assembler returns a per-scene start/duration
timeline. `studio/audio_assembler.py` converts scene-relative offsets into
episode-relative timestamps and mixes dialogue, original scene sound and
optional background music into a final MP4. It validates every input path,
timing, output stream and final FFprobe result. The Video Producer now invokes the selected audio adapter after video assembly,
validates exactly one audio file and timing record per scripted dialogue line,
checks every scene-relative offset, mixes dialogue and optional music into a
separate final MP4, and submits that mixed MP4—not the silent intermediate—to
technical verification and creative QC. Audio synthesis is not attempted unless
both video and audio adapters are registered and selected.

The result validator rejects missing, extra, empty, unsupported or out-of-root
audio files and invalid timing records. Audio adapters are discovered through the
`trippie_ai_studio.audio_providers` Python entry-point group. The default
audio provider is unconfigured. No speech or music synthesis occurs until an adapter is installed and explicitly
selected. Set `TRIPPIE_AUDIO_PROVIDER` for supervisor execution, or pass
`--audio-provider PROVIDER_ID` to the one-shot worker.

## Cinematic scene manifest v1

A manifest describes the ordered source clips. Paths are relative to the
`media/` directory and must remain inside it.

```json
{
  "version": 1,
  "title": "Episode 1 — The First Signal",
  "aspect_ratio": "9:16",
  "fps": 30,
  "theme": "cinematic_drama",
  "scenes": [
    {"video": "incoming/provider_jobs/episode_1/scene_001.mp4", "label": "Opening"},
    {"video": "incoming/provider_jobs/episode_1/scene_002.mp4", "label": "Reveal"}
  ],
  "output_name": "episode_1_generation_1.mp4"
}
```

Supported output formats:
- `9:16` — 1080×1920 vertical video for short-form platforms.
- `16:9` — 1920×1080 landscape video.
- `1:1` — 1080×1080 square video.

Curated visual themes (fixed FFmpeg filters, not user-supplied filter expressions):
- `cinematic_drama` — restrained saturation, contrast and vignette.
- `bright_animation` — brighter, more saturated animation look.
- `fantasy` — richer color with a subtle cool/warm balance.
- `documentary` — restrained natural color.
- `clean_education` — clear, moderately saturated presentation.
- `comedy` — brighter, more vivid presentation.

The theme is selected in the scene manifest and applied consistently to each
scene before joining. These are starter color treatments, not a substitute for
per-show art direction, character-specific lighting or a professional colorist.

The assembler normalizes scene dimensions, frame rate, pixel format and audio,
joins clips in manifest order, returns a per-scene timing map for dialogue
synchronization, and validates the assembled MP4 with FFprobe. The dialogue
mixer adds canon-bound speech and optional music. The production finisher then
uses the same scene timing and audio-file durations to create a timed SRT
sidecar, burn dialogue subtitles, overlay the series/episode opening title and
add an episode-aware next-episode or season-finale end card. It re-encodes the
video while preserving the mixed audio stream, verifies the finished MP4 with
FFprobe, and stores it under `media/incoming/assembled/`. The SRT sidecar is
stored under `artifacts/captions/` for later platform caption upload.

Example:

```python
from studio.cinematic_assembler import assemble_episode

result = assemble_episode(
    {
        "version": 1,
        "title": "Pilot",
        "aspect_ratio": "9:16",
        "scenes": [
            {"video": "incoming/scene_001.mp4"},
            {"video": "incoming/scene_002.mp4"},
        ],
    },
    media_root="media",
)
print(result["media_path"])
```

Install FFmpeg and FFprobe on the local machine before assembling real media.
The assembler uses FFmpeg H.264/AAC encoding and currently performs hard cuts
between scenes. Dialogue subtitles, opening titles and episode-aware end cards
are now part of the finishing stage. Cross-scene transitions and detailed sound
design remain future enhancements.
For a provider that returns one complete episode file, it must also return an
accurate ordered `scene_timeline` in its result metadata; the worker refuses to
guess scene durations or assume equal-length scenes. The supervisor now
runs active Thinker series-planning and creative-task workers. It only starts
Video Producer jobs when a registered provider ID is explicitly selected.

## Queue and worker

After the master story and episode script are explicitly reviewed, open the
series workspace and choose **Queue this episode for video production**. The
existing state machine enforces episode ordering and QC gating.

A registered provider can be invoked for one queued episode with:

```bash
python -m studio.production_worker --provider VIDEO_PROVIDER_ID --audio-provider AUDIO_PROVIDER_ID
```

A provider adapter can be installed as a Python package entry point in the
`trippie_ai_studio.video_providers` group. Set the owner-selected adapter IDs
in the local process environment as `TRIPPIE_VIDEO_PROVIDER` and
`TRIPPIE_AUDIO_PROVIDER` for supervisor execution. The current repository deliberately has no AI provider registered.
Until a provider adapter is installed and selected, the worker reports a
blocked configuration state and does not make an external request. Provider selection,
credentials, API permissions, licensing, price and output quality must be
reviewed before integration. This integration synthesizes the approved dialogue through the selected audio
adapter, but it does not guarantee perfect lip-sync, persistent character
identity or scene continuity. Those still depend on provider capabilities and
must be evaluated by creative QC.

## Safety and workflow boundaries

- Only human-reviewed scripts or scripts carrying the explicit opt-in autonomous approval flag can enter the generation queue. The database never labels autonomous scripts as human-reviewed.
- The pipeline still allows only one episode per series to generate or await QC.
- The final assembled MP4 enters technical verification and then the existing
  multimodal QC gate.
- QC rejection returns the correction prompt to the next provider generation.
- The three-revision cap and owner escalation remain in force.
- No provider credentials, external account connections or paid calls are
  included in this milestone.
