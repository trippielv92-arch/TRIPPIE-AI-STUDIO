# Intelligent multimodal video quality control

The Video QC worker inspects actual sampled media, not only file metadata.

## Inspection

- Re-runs FFprobe/FFmpeg technical verification against the incoming MP4.
- Samples up to 12 frames across the clip and extracts up to three short audio
  excerpts from the beginning, middle and end.
- Sends those samples and the approved episode script to the configured Gemini
  multimodal model.
- Requests evidence-based checks for image defects, visual consistency,
  script/style alignment, audio quality, broad dialogue match, framing and
  potentially unsafe content.
- Validates the structured report locally. A failed check or critical/major
  issue always forces rejection, even if the model says pass.
- On rejection, the existing episode pipeline supplies the correction prompt
  to the generator. Three unsuccessful revisions are escalated as already
  defined by the pipeline.

## Use

```python
from studio.video_qc_worker import run_once

result = run_once(
    db_path="data/studio.db",
    agent_id=4,          # Active Marketing & QA / quality agent
    episode_id=1,        # Must be in qc_pending
)
print(result)
```

The agent must be active and have a quality/QA role or name. The episode must
already have passed the incoming-media technical gate and be in `qc_pending`.

## Limits and safeguards

This is sampled multimodal inspection, not exhaustive frame-by-frame review.
Sparse samples cannot prove perfect lip sync, every-frame character consistency,
absence of all visual artifacts, platform acceptance, or child safety. The
report records its actual sample coverage and limitations. Missing scripts,
missing audio where the episode requires it, corrupt media, malformed model
responses, unavailable Gemini credentials, or inspection errors fail closed;
they do not silently approve the episode.

The worker does not publish, spend money, change agent states, or ask the owner
to recheck a video after a genuine QC pass. The three-revision escalation remains
the exception where automated inspection cannot resolve a quality problem.
