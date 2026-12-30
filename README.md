# TRIPPIE_AI_STUDIO

A local-first foundation for an AI entertainment production studio.

## Current scope

- Local web dashboard.
- SQLite database and activity log.
- Starter agent registry.
- CEO instruction screen that prepares agent proposals.
- Owner approval required before an agent is created.
- New agents start paused.
- Agent activation, pausing and deletion (CEO core agent protected).
- Sequential video queue: one video can be in production at a time.
- Content categories for the first-month experiment.
- Manual marketing QA record with an 85/100 suggested threshold and critical-failure rejection.
- Clear placeholders for the single video generator and social publishing integrations.

## Important: what is not connected yet

This is the project foundation, not an operational AI video factory yet.

- No Gemini or other LLM API is connected.
- No video-generation provider has been selected.
- No actual video generation occurs yet.
- QA decisions are manual; the application does not inspect video frames or audio yet.
- TikTok, YouTube, Instagram and Facebook are not connected.
- No video is automatically published.
- No API keys are requested or stored yet.

We will choose and cost the AI tools before adding provider integrations. The design starts with one video generator for all content categories.

## Run on Windows 11 (PowerShell)

1. Extract the ZIP.
2. Open PowerShell in the extracted `TRIPPIE_AI_STUDIO` folder.
3. Run:

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python app.py
```

4. Open this address in your browser:

```text
http://127.0.0.1:5000
```

If PowerShell blocks activation, use:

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

## Data and folders

- `data/studio.db` — local SQLite database (created on first run).
- `media/incoming/` — generated or imported source videos.
- `media/approved/` — videos approved by marketing QA.
- `media/rejected/` — rejected videos and revisions.
- `logs/` — future application logs.

## Current CEO planner

The CEO agent proposal screen currently uses a small local rule-based prototype so the UI can be tested without an API key. It is not an LLM and should not be mistaken for autonomous AI. Once a language model is selected, we will connect it to the CEO while keeping owner approval gates.

## Security notes

- The server binds to `127.0.0.1` only.
- Do not expose this prototype to the internet or a shared network.
- Do not paste real API keys into chat prompts or agent instructions.
- Before hosting, we must implement authentication, CSRF protection, encrypted credential storage, backups, audit controls and deployment hardening.
- Do not change the bind address to `0.0.0.0` as a shortcut.

## Next development milestones

1. Inspect and test this foundation on your computer.
2. Design CEO agent creation, permissions and secure credential vault.
3. Compare one AI video generator and its actual costs/free limits.
4. Connect one selected provider through a replaceable adapter.
5. Add real video file handling and automated frame/audio QA.
6. Add authorized publishing and analytics integrations.
7. Add month-one experiment reporting and category prioritization.
