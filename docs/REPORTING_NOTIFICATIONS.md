# Owner reports, notifications and background supervisor

## Owner reports

The Communications/Report Agent generates a Markdown owner report containing:
- episode pipeline state and QC decision/summary;
- local preview file path and confirmed platform publication references;
- per-platform distribution queue status;
- current agent status and recent studio activity;
- the latest analytics report and metric snapshot count;
- clear warnings when media or platform data is unavailable.

Reports are saved under `artifacts/reports/`, registered in SQLite and visible
from **Reports & Alerts** in the dashboard. Preview paths are local workspace
paths; they are not public URLs.

## Notification channels

Every report creates an in-app inbox notification. If the OS supports
`notify-send`, a desktop notification is also queued. Email and HTTPS webhook
notifications are queued only when configured.

Configure SMTP or webhook values through the no-echo keyring CLI:

```bash
python -m studio.notification_credentials status
python -m studio.notification_credentials set smtp_host
python -m studio.notification_credentials set smtp_port
python -m studio.notification_credentials set smtp_from
python -m studio.notification_credentials set smtp_to
python -m studio.notification_credentials set smtp_username
python -m studio.notification_credentials set smtp_password
python -m studio.notification_credentials set webhook_url
python -m studio.notification_credentials set webhook_token
```

Only HTTPS webhook URLs are accepted. SMTP passwords and webhook tokens are
stored in the OS keyring, never in SQLite or source files. Unconfigured channels
are not repeatedly retried. Transient delivery errors receive at most three
attempts. The in-app inbox remains available even when external notifications
cannot be delivered.

## Background supervisor

Start the local background process in a separate terminal:

```bash
cd ~/Desktop/TRIPPIE_AI_STUDIO
source .venv/bin/activate
python -m studio.worker_service
```

Run one cycle for testing:

```bash
python -m studio.worker_service --once
```

The supervisor checks for QC-pending episodes, marketing-pending episodes,
distribution work, scheduled analytics, daily owner reports and queued
notifications. It only runs agents already marked active. It never activates
the Distribution Manager or Analytics Agent, connects accounts, spends money,
or starts the unimplemented video generator.

The supervisor is a local process. Your computer, internet connection and
process must remain running for work and notifications to continue while you
are away. If the computer is off or offline, processing resumes after restart
and reconnection; this is not a hosted always-on service.
