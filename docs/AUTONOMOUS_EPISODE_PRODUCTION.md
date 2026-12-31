# Autonomous episode production mode

TRIPPIE AI STUDIO supports an owner-controlled autonomous episode scheduler.
It is **off by default** and requires the local process environment variable:

```bash
export TRIPPIE_AUTONOMOUS_PRODUCTION=1
```

The scheduler also requires both registered provider IDs:

```bash
export TRIPPIE_VIDEO_PROVIDER=YOUR_APPROVED_VIDEO_ADAPTER
export TRIPPIE_AUDIO_PROVIDER=YOUR_APPROVED_AUDIO_ADAPTER
python -m studio.worker_service
```

Do not enable this mode until the provider's pricing, free quota, commercial
rights, data handling and account limits have been reviewed. Selecting an
adapter may result in billable API calls when production begins.

## What it does

On each supervisor cycle, the scheduler can:
1. Find an owner-created series whose master story has been explicitly reviewed.
2. Find the next episode whose earlier episodes have passed creative QC.
3. Generate a complete episode script using the registered episode summary,
   master-story canon and previous continuity record.
4. Require the script writer's structural validation to succeed.
5. Record a separate autonomous approval for that newly generated, validated
   script. The database does not claim a human reviewed it.
6. Queue the episode for the existing video + dialogue production worker.
7. Wait for technical verification and creative QC before proceeding to the
   next episode.
8. Prioritize a QC-requested correction over a new episode.

The scheduler processes at most one new episode per cycle and does not queue
another while an episode is generating or waiting for QC.

## What it does not do

- It does not invent or create new series without an owner-provided creative brief.
- It does not approve the master story; the owner must review that first.
- It does not auto-approve an existing script, including a manually edited one.
  Existing scripts without a human-review or autonomous-approval flag remain
  waiting for review.
- It does not bypass the three-revision QC limit or owner escalation.
- It does not activate agents, install providers, authorize paid plans, connect
  social accounts, publish content or change platform consent.
- It does not guarantee perfect character identity, lip-sync or child safety.

## Required conditions

- Thinker Agent is active.
- Video Producer is active.
- Both selected video and audio adapters are registered.
- The series master story has been reviewed.
- The next episode is registered and is eligible under the ordered QC gate.
- Gemini text generation and the selected media providers are reachable.

When the environment variable is absent or false, the scheduler returns
`disabled` and the existing manual workflow is unchanged.
