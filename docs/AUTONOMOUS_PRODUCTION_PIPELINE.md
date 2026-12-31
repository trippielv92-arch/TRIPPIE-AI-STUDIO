# Autonomous episode production pipeline

## Intended operating flow

1. The Thinker supplies an approved episode script and generation prompt.
2. The universal video/audio generator claims the episode through
   `start_episode_generation`.
3. The generator writes its MP4 into `media/incoming/`.
4. `submit_video_for_qc` runs the existing FFprobe-based technical verifier
   before the asset can enter creative QC.
5. A multimodal QC adapter submits a structured report to
   `record_qc_result`.
6. A rejected episode returns a concrete correction prompt to the generator.
   The generator must call `start_episode_generation` again for that same
   episode and preserve the approved canon.
7. After three failed QC revisions, the pipeline blocks the episode and
   escalates it for owner intervention rather than looping indefinitely.
8. A passing QC report moves the episode to `marketing_pending`. This releases
   the next episode to the Thinker; marketing and distribution may continue
   independently for the already-approved episode.
9. Marketing submits its platform package through `save_marketing_package`.
10. Distribution records success only after it receives a real platform post
    URL or post ID, through `record_distribution_result`.
11. The Report Agent can assemble an owner-facing summary with
    `build_episode_report`, including preview path, QC result, retry count,
    and confirmed publication references.

## State machine

- `ready`: script and master-story prerequisites are satisfied.
- `generating`: the generator owns the current episode.
- `qc_pending`: a technically verified MP4 is awaiting creative QC.
- `revision_requested`: QC supplied a correction prompt; generator may retry.
- `qc_approved`: retained as a valid state for migrations and integrations.
- `marketing_pending`: QC passed; Thinker may start the next episode.
- `distribution_pending`: marketing package is ready for authorized platforms.
- `published`: at least one platform result has a confirmed URL or post ID.
- `blocked`: three failed QC revisions; owner intervention is required.

Only one episode per series may be in generation, correction, or QC at a time.
After QC approval, the next episode can begin while marketing/distribution for
the previous episode continues.

## QC contract

The QC adapter must provide a JSON object containing:

- `decision`: `pass` or `revise`.
- `summary`: concise findings.
- `checks`: named checks with `pass` or `fail` status and evidence.
- `issues`: severity (`critical`, `major`, `minor`, or `suggestion`),
  description, and a concrete suggested fix.

Any failed check or critical/major issue forces rejection even if the adapter
returns `pass`. A report is not evidence that a video was actually inspected;
the future QC adapter must perform real frame, audio, script, character and
continuity analysis before submitting it. Technical FFprobe verification is
only a media-integrity gate, not a creative-quality assessment or child-safety
certification.

## Integration boundaries not yet implemented

This milestone is the durable orchestration/state-machine foundation. It does
not connect or activate any external service. Still required:

- A universal video/audio generation provider adapter.
- A real multimodal video/audio QC adapter that produces the structured report.
- Scene assembly, character/voice consistency and lip-sync analysis.
- Marketing generation and thumbnail rendering.
- Official TikTok, Instagram, YouTube and Facebook publishing adapters and
  account authorization.
- Platform analytics collection and actual Report Agent notifications.
- A background scheduler/worker supervisor, retry recovery and monitoring.
- Hosting hardening, authentication, secrets management and durable backups.

No provider, social account, paid service, agent status, or publishing
permission is changed by this module. Publishing remains impossible until an
authorized integration is configured. Existing master-story and episode-script
review gates remain in place as pre-production creative gates; this pipeline
removes the manual final video recheck after QC.
