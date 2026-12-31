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

The Video Producer worker in `studio/production_worker.py` reads the reviewed
episode script and the saved generation/correction prompt, sends them to the
selected registered provider, validates the returned files, creates a scene
manifest and assembles the scenes. The final MP4 is submitted to the existing
technical verification and QC pipeline. A provider failure is recorded against
the episode without falsely moving it to QC.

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
joins clips in manifest order, optionally mixes a background music bed, and
validates the final MP4 with FFprobe. It stores the final result under
`media/incoming/assembled/` and returns a media-relative path suitable for
`submit_video_for_qc`.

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
between scenes; transitions, subtitle rendering, detailed sound design and
per-character dialogue timing are future enhancements. The supervisor now
runs active Thinker series-planning and creative-task workers. It only starts
Video Producer jobs when a registered provider ID is explicitly selected.

## Queue and worker

After the master story and episode script are explicitly reviewed, open the
series workspace and choose **Queue this episode for video production**. The
existing state machine enforces episode ordering and QC gating.

A registered provider can be invoked for one queued episode with:

```bash
python -m studio.production_worker --provider PROVIDER_ID
```

A provider adapter can be installed as a Python package entry point in the
`trippie_ai_studio.video_providers` group. Set the owner-selected adapter ID
in the local process environment as `TRIPPIE_VIDEO_PROVIDER` for supervisor
execution. The current repository deliberately has no AI provider registered.
Until a provider adapter is installed and selected, the worker reports a
blocked configuration state and does not make an external request. Provider selection,
credentials, API permissions, licensing, price and output quality must be
reviewed before integration. This milestone does not synthesize voices or
guarantee lip-sync, character identity, or scene continuity; those are QC
criteria and future provider-specific capabilities.

## Safety and workflow boundaries

- Only human-reviewed scripts can enter the generation queue.
- The pipeline still allows only one episode per series to generate or await QC.
- The final assembled MP4 enters technical verification and then the existing
  multimodal QC gate.
- QC rejection returns the correction prompt to the next provider generation.
- The three-revision cap and owner escalation remain in force.
- No provider credentials, external account connections or paid calls are
  included in this milestone.
