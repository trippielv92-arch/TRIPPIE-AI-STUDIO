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

The provider-neutral video/audio interfaces and audio mixer are not proof of
an operational generation pipeline. The current production worker invokes the
video adapter, but it does not yet execute the audio adapter and pass generated
dialogue through the audio mixer. The preflight therefore reports end-to-end
dialogue execution as blocked until that integration is implemented and tested.

A passing preflight is necessary but not sufficient: a real episode must still
be generated, technically verified, inspected by creative QC, and reviewed
for character continuity and dialogue synchronization. Social account setup
is intentionally outside this preflight and remains a later milestone.
