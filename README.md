# TRIPPIE_AI_STUDIO

A local-first AI entertainment studio foundation for developing original series, scripts and production assets across human drama, animation, comedy, fantasy and educational content.

## Implemented foundation

- Local Flask dashboard, SQLite persistence and activity log.
- CEO proposal workflow with owner approval safeguards.
- Agent registry and task execution framework.
- Gemini text-generation integration with verified completion checks and OS keyring credential storage.
- Resumable series-planning worker that creates a series bible and episode roadmap in batches.
- Story/episode database, roadmap registration, continuity records and ordered production queue.
- Master-story canon generator with character profiles, voice guidance, world rules, locations, themes and continuity constraints.
- Episode script generator with scene breakdowns, direct character dialogue, cliffhangers and continuity hand-off.
- Script/master-story structural validation and Markdown artifacts.
- Technical incoming-video verification using FFmpeg/ffprobe, plus final cinematic finishing with timed dialogue subtitles, opening titles, episode-aware end cards and SRT sidecars.
- Manual creative review and owner approval remain separate from technical QA.

## Story-to-script workflow

The planning worker creates the series bible and episode roadmap. After the full roadmap has been registered, generate a master story:

```python
from studio.story_engine import generate_master_story

result = generate_master_story(
    db_path="data/studio.db",
    story_id=1,
)
print(result)
```

The master story is saved under `artifacts/stories/` and its path is recorded against the story. Review the document for creative quality and continuity before proceeding.

Generate one episode at a time:

```python
from studio.episode_writer import generate_episode_script

result = generate_episode_script(
    db_path="data/studio.db",
    story_id=1,
    episode_number=1,
)
print(result)
```

Scripts are saved under `artifacts/scripts/`. Each script includes at least four scenes, a minimum of twelve dialogue lines, a cliffhanger and a continuity record for the next episode. The script writer uses the previous episode's saved continuity record when available.

Replace `1` with the actual story ID returned by the planning worker. These functions use the configured Gemini text service and may consume API quota. They do not create video, voice or image assets, and they do not approve scripts. Human creative review is still required.


## Creative production dashboard

Open **Creative Studio** from the local navigation to use the story-development workflow:

1. Create a series with its category, premise, audience, format and planned episode count. The active Thinker Agent creates the series bible and complete episode roadmap as a resumable task.
2. Open a series to inspect its bible and roadmap.
3. Generate the master story from the saved bible and registered roadmap.
4. Read and edit the master-story Markdown, save changes, then explicitly mark it as human-reviewed. Regeneration or later edits reset the review gate.
5. Generate one episode script at a time. Script generation is locked until the master story is human-reviewed. The writer uses the canon and previous episode continuity.
6. Edit and save each episode script, then explicitly mark it as human-reviewed. Editing resets that episode's review flag.

Planning, master-story generation and episode-script generation call the configured Gemini text service and may consume API quota. By default, these are owner-triggered actions. The opt-in autonomous episode mode can generate the next script after the owner has reviewed the master story. A failed task is recorded and does not count as a completed series plan.

Human-reviewed scripts are still not video-QA-passed or production-approved. The autonomous mode is off by default; when explicitly enabled with both providers selected, only newly generated and structurally validated scripts receive a distinct autonomous-approval flag; they are not mislabeled as human-reviewed. Existing manually edited scripts remain subject to owner review. No provider is installed or activated by this setting.

## Autonomous production pipeline foundation

A persistent episode-production state machine now defines the agreed autonomous
handoff: generator → technical media verification → creative QC → correction
loop or approval → marketing → distribution → owner report. QC rejection sends
specific findings back as a generator correction prompt. Three failed revisions
block the episode and request owner intervention rather than creating an
unbounded retry loop.

Only one episode per series may be generating or waiting for QC. Once an episode
passes QC, the Thinker can start the next episode while Marketing and Distribution
continue processing the approved episode. A video can only be marked published
when a platform result includes a confirmed post URL or post ID.

The pipeline uses FFprobe to verify the incoming MP4 before creative QC. Passing
QC requires every check to pass and no critical/major issue to remain. This is a
workflow gate, not proof that a real multimodal QC model has inspected the video.

See [Autonomous Production Pipeline](docs/AUTONOMOUS_PRODUCTION_PIPELINE.md)
for states, function contracts, retry behaviour and remaining integrations.

## Autonomous episode production (opt-in)

The Thinker can continue an owner-created series automatically after the master
story has been reviewed. It generates one eligible episode script, checks the
script structure, queues video plus character dialogue production, and waits
for QC before moving to the next episode. QC corrections take priority.

Autonomy is disabled by default. Enable it only after reviewing provider
pricing, quotas, licensing and commercial rights:

```bash
export TRIPPIE_AUTONOMOUS_PRODUCTION=1
export TRIPPIE_VIDEO_PROVIDER=YOUR_APPROVED_VIDEO_ADAPTER
export TRIPPIE_AUDIO_PROVIDER=YOUR_APPROVED_AUDIO_ADAPTER
python -m studio.worker_service
```

The scheduler never auto-approves the master story or an existing manually
edited script. It does not create new series without an owner-provided brief,
connect social accounts, or publish. See
[Autonomous Episode Production](docs/AUTONOMOUS_EPISODE_PRODUCTION.md).

## Implemented autonomous departments

- **Intelligent QC:** samples actual video frames and audio, compares them with the approved episode script, validates evidence, and sends rejected episodes back for corrections.
- **Marketing Agent:** generates validated YouTube, TikTok, Instagram and Facebook metadata, hooks, teasers and alt text after QC approval; it also renders four real platform-sized JPEG thumbnails from the approved episode video before releasing the package to distribution.
- **Distribution Agent:** maintains independent platform jobs, uses official API adapters, tracks asynchronous publishing and records success only after platform confirmation.
- **Analytics Agent:** collects supported YouTube, TikTok, Instagram and Facebook metrics when the required OAuth scopes are available; stores measured snapshots and generates evidence-based reports.
- **Communications/Report Agent:** creates owner reports, a local notification inbox and desktop/email/webhook delivery options.
- **Background supervisor:** runs active workers on a schedule without activating paused agents; a database-scoped OS lock prevents duplicate supervisors, and failed cycles are checkpointed before the service retries.

See [Background Worker Operations](docs/WORKER_OPERATIONS.md) for singleton locking, recovery behavior and restart limitations.

## Still to connect or build

- The Video Producer now requires both an explicitly selected video adapter and audio adapter. It generates scene/episode footage, requests canon-bound dialogue audio, validates each dialogue file and timing record, mixes the dialogue into a separate final MP4, and submits that mixed file for technical verification and QC. No real provider is registered by default, so no AI footage or voice generation is claimed until adapters are installed and selected.
- Social developer apps, OAuth authorization, platform scopes and account credentials have not been connected. Credentials are entered locally through the OS keyring CLI.
- Instagram and Facebook URL-pull publishing require publicly reachable HTTPS media hosting; this local-only project does not expose local files to the internet.
- TikTok Direct Post requires per-post platform consent and app approval. This is a platform authorization requirement, not a creative re-review.
- YouTube publishing requires OAuth scopes and an explicit privacy policy.
- Analytics collectors require platform-specific read permissions; reports clearly mark unavailable data.
- Sampled multimodal QC is not exhaustive frame-by-frame lip-sync verification and cannot certify child safety.

See [Video Generation & Cinematic Assembly](docs/VIDEO_GENERATION_AND_CINEMATIC_ASSEMBLY.md), [Autonomous Production Pipeline](docs/AUTONOMOUS_PRODUCTION_PIPELINE.md), [Intelligent Video QC](docs/INTELLIGENT_VIDEO_QC.md), [Marketing Automation](docs/MARKETING_AUTOMATION.md), [Social Publishing](docs/SOCIAL_PUBLISHING.md), [Platform Analytics](docs/PLATFORM_ANALYTICS.md) and [Reporting & Notifications](docs/REPORTING_NOTIFICATIONS.md).

Provider selection must account for real API availability, licensing, quality, data handling and cost. No paid service, account connection or agent activation is performed without owner approval. After QC approval, configured distribution adapters may publish automatically subject to each platform's own consent and policy requirements.

## Run on Windows 11 (PowerShell)

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python app.py
```

Open `http://127.0.0.1:5000`.

If PowerShell blocks activation:

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
.\.venv\Scripts\Activate.ps1
```

## Run on Linux / Parrot OS

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python app.py
```

Then open `http://127.0.0.1:5000`.

## Run the background supervisor

The local background process runs active Thinker series-planning and creative-task workers, QC, Marketing, Distribution, Analytics and Report workers on their configured schedule. Video Producer jobs run only when an installed provider is explicitly selected with `TRIPPIE_VIDEO_PROVIDER`. It does not activate paused agents.

```bash
cd ~/Desktop/TRIPPIE_AI_STUDIO
source .venv/bin/activate
python -m studio.worker_service
```

Run a single cycle for verification:

```bash
python -m studio.worker_service --once
```

The Communications Agent writes owner reports to `artifacts/reports/`. The Reports & Alerts dashboard contains the report archive and local notification inbox. Configure optional SMTP or HTTPS webhook delivery using `python -m studio.notification_credentials`; secrets are stored in the OS keyring.

The supervisor is local, not hosted. Your computer, network connection and process must stay running while you are away. It resumes when restarted after downtime. See [Video Generation & Cinematic Assembly](docs/VIDEO_GENERATION_AND_CINEMATIC_ASSEMBLY.md) for the provider entry-point contract and curated cinematic themes.

## Run tests

```bash
python -m unittest discover -s tests -v
python -m compileall -q studio tests
```

## Data and folders

- `data/studio.db` — local SQLite database.
- `artifacts/stories/` — generated master-story documents.
- `artifacts/scripts/` — generated episode scripts.
- `media/incoming/` — generated or imported source videos.
- `media/approved/` — videos that have passed the applicable approval process.
- `media/rejected/` — rejected videos and revisions.
- `logs/` — local application logs.

## Security and operating boundaries

- The Flask server binds to `127.0.0.1` only.
- Do not expose this prototype to the internet or a shared network.
- Do not paste real API keys into prompts, source files, logs or chat.
- Credentials should remain in the OS keyring; never commit local databases, generated media or secrets.
- New agents remain paused until explicitly approved.
- Do not connect accounts, spend money or activate paused agents without owner approval.
- The Distribution Agent can publish only QC-approved episodes through authorized official APIs; TikTok's per-post consent and platform privacy requirements still apply.
- Multimodal QC samples media and cannot certify every frame, perfect lip sync or child safety. Three unsuccessful corrections trigger owner intervention.

Before hosting, implement authentication, CSRF protection, backup/recovery, audit controls and deployment hardening. Do not change the bind address to `0.0.0.0` as a shortcut.

## Next milestones

1. Select and connect one free-first universal video/audio generation provider after comparing quality, licensing, API access and cost.
2. Complete cinematic finishing (transitions, subtitles, opening/end cards and sound design), then validate the full script-to-QC pipeline with real provider outputs.
3. Complete platform OAuth app review, account authorization and public media hosting where required.
4. Start the background supervisor as a user-level system service after local testing and security hardening.
