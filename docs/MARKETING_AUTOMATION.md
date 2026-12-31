# Marketing automation agent

The Marketing Agent processes an episode only after the QC worker has recorded
a passing decision. It reads the approved script and QC summary, then uses the
configured Gemini text model to create a platform-specific campaign package.

The package contains:
- campaign angle, target audience and conservative content rating;
- spoiler-safe hook and teaser;
- thumbnail concept and accessible alt text;
- four actual JPEG thumbnail assets rendered from the QC-approved episode video frame (YouTube/Facebook 16:9 and TikTok/Instagram 9:16);
- YouTube title, description, tags and hashtags;
- TikTok, Instagram and Facebook captions and hashtags;
- disclosure and platform-specific posting notes.

The worker validates required fields, hashtag syntax and platform text limits,
then renders and verifies all four thumbnail files before saving the package.
If thumbnail rendering fails, the episode remains in `marketing_pending` and
cannot enter the distribution queue. Successful packaging moves the episode
to `distribution_pending`. Thumbnail files are prepared locally; platform
upload of custom thumbnails remains a publishing-adapter follow-up.

## Use

```python
from studio.marketing_worker import run_once

result = run_once(
    db_path="data/studio.db",
    agent_id=4,  # active agent whose name includes Marketing
)
print(result)
```

Gemini use may consume API quota. This worker uses the already configured
Gemini connection; no new paid provider or external account is added.
