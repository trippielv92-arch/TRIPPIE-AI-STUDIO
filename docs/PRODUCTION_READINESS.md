# Production readiness preflight

Run this check before attempting an end-to-end episode:

```bash
python -m studio.readiness
python -m studio.readiness --json
```

The command is deliberately read-only. It does not activate agents, change
provider settings, send prompts to external services, spend credits, inspect
social accounts, or publish anything. A non-zero exit code means one or more
production blockers remain.

The preflight checks:

- The existing studio database and production tables.
- Thinker, Video Producer, and Marketing & QA agent activation.
- FFmpeg and FFprobe availability.
- The selected video and audio provider names against registered adapters.
- Whether dialogue synthesis is actually executed by the production worker.

## Important current limitation

The production worker now invokes the selected audio adapter, validates one
clip and timing record per approved dialogue line, checks scene-relative timing,
mixes dialogue and optional music, burns subtitles, adds opening/end cards,
writes an SRT sidecar, verifies the finished MP4, and submits that finished file
to technical verification and QC. Both video and audio providers must be
registered and selected. The preflight does not contact either provider or
verify provider billing, licensing, or output quality.

A passing preflight is necessary but not sufficient: a real episode must still
be generated, technically verified, inspected by creative QC, and reviewed
for character continuity, voice consistency and dialogue synchronization. Social account setup
is intentionally outside this preflight and remains a later milestone.
