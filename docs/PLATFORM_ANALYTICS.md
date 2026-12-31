# Platform analytics agent

The Analytics Agent stores real metrics in SQLite and creates evidence-based
reports. It never fabricates missing values.

## Supported collectors

- YouTube Analytics API: video-level views, likes, comments, shares, estimated
  minutes watched and average view duration over a requested date range.
- TikTok Display API: video-level view, like, comment and share counts for
  published posts. Requires the authorized user's `video.list` scope.
- Instagram Insights: Reels views, reach, likes, comments, shares, saves and
  total interactions where the account/media and app permissions support them.
- Facebook video insights: average watch time and completed organic views where
  the Page/video permissions and metric availability support them.

Some platforms return lifetime snapshots while YouTube returns date-range
totals. The database records the metric scope and report caveats so the Agent
does not pretend these are directly equivalent.

## Required permissions

- YouTube OAuth must include YouTube Analytics read access
  (`youtube.readonly` / `yt-analytics.readonly`, depending on the API consent
  configuration).
- TikTok access token must include `video.list`.
- Instagram requires a supported Professional account and the appropriate
  Instagram Insights permissions.
- Facebook requires Page access and Insights permissions such as
  `read_insights` and the relevant Page read permissions.

The credentials are stored in the OS keyring using the social credential
manager. No account is connected by this module.

## Use

```python
from studio.analytics_worker import run_once

result = run_once(
    db_path="data/studio.db",
    agent_id=6,  # Analytics Agent; must be active
)
print(result)
```

If there are no confirmed published posts or no metrics can be retrieved, the
worker reports that no data is available and does not ask Gemini to invent an
analysis. It saves raw metric snapshots and an owner-facing Markdown report
under `artifacts/analytics/`.

Strategic recommendations are preliminary until there is at least a month of
comparable, measured data. The Agent cannot authorize spending or paid boosts.
