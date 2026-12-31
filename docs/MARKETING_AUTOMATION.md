# Marketing automation agent

The Marketing Agent processes an episode only after the QC worker has recorded
a passing decision. It reads the approved script and QC summary, then uses the
configured Gemini text model to create a platform-specific campaign package.

The package contains:
- campaign angle, target audience and conservative content rating;
- spoiler-safe hook and teaser;
- thumbnail concept and accessible alt text (a concept, not a generated image);
- YouTube title, description, tags and hashtags;
- TikTok, Instagram and Facebook captions and hashtags;
- disclosure and platform-specific posting notes.

The worker validates required fields, hashtag syntax and platform text limits
before saving the package. Successful packaging moves the episode from
`marketing_pending` to `distribution_pending`. It does not publish or claim
that a thumbnail image has been generated.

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
