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
- Technical incoming-video verification using FFmpeg/ffprobe.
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

Planning, master-story generation and episode-script generation call the configured Gemini text service and may consume API quota. They are owner-triggered actions. A failed task is recorded and does not count as a completed series plan.

Human-reviewed scripts are still not video-QA-passed or production-approved. This milestone does not activate the Video Producer, enqueue production, select a video provider, generate media, connect social accounts, publish or spend money. The existing video-production integrations remain future work.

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

## Not implemented / not connected

- No video-generation provider is integrated; FFmpeg rendering is an assembly/verification capability, not generative video.
- No complete scene-to-video production adapter or voice-generation provider is connected.
- The autonomous episode pipeline is an orchestration foundation; no video/audio generator is connected yet.\n- A Gemini multimodal QC worker now inspects sampled frames and audio against the approved episode script, records evidence and sends rejection corrections back to production.
- The Marketing Agent prepares platform-specific captions, descriptions, hashtags, thumbnail briefs and teasers only after a passing QC result.
- The Distribution Agent processes QC-approved marketing packages, tracks each platform separately and records publication only after platform confirmation.
- The Analytics Agent stores real platform metrics, records data coverage and generates measured performance reports without inventing missing values.
- The Marketing Agent generates validated YouTube, TikTok, Instagram and Facebook metadata after QC approval; actual publishing integrations are still pending.
- The Analytics Agent now collects supported YouTube, TikTok, Instagram and Facebook metrics when valid OAuth scopes are configured, stores metric snapshots and creates evidence-based reports.
- No automatic creative approval or child-safety certification exists. Automated QC cannot certify child safety.
- Video generation, voice generation, publishing and platform analytics remain unconnected.

Provider selection must account for actual API availability, licensing, quality, data handling and cost. No paid service, publishing action or agent activation should happen without owner approval.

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
- Do not publish, connect accounts, spend money or activate agents without owner approval.
- Technical QA cannot certify creative quality or child safety. A human must review content before approval.

Before hosting, implement authentication, CSRF protection, backup/recovery, audit controls and deployment hardening. Do not change the bind address to `0.0.0.0` as a shortcut.

## Next milestones

1. Expose story creation, master-story generation and one-episode scripting through guarded dashboard workflows.
2. Add stronger canon-aware validation for every generated character and location reference.
3. Add scene production packages and continuity-aware visual/voice specifications.
4. Evaluate one replaceable video provider against cost, quality, licensing and API access.
5. Build video assembly and frame/audio QA with human review.
6. Add authorized publishing and analytics integrations only after explicit approval.
