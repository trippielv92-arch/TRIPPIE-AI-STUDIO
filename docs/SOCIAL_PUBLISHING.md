# Social publishing agent

The Distribution Agent uses a durable per-platform queue. It only accepts an
episode whose production pipeline is `distribution_pending`, whose QC report
says `pass`, and whose Marketing Agent package contains metadata for all four
target platforms.

## Supported API adapters

- YouTube: OAuth bearer token or refresh-token flow, resumable local MP4 upload,
  title/description/tags and an explicit privacy policy. No public-by-default
  setting is assumed.
- TikTok: creator-info preflight, per-post explicit consent and privacy-level
  validation, chunked local MP4 upload, and asynchronous publication-status
  polling. TikTok's app audit and scope approval are external prerequisites.
- Instagram: Reels container creation, processing-status check and publish call.
  Meta must be able to fetch the video from a public HTTPS URL.
- Facebook: Page video publishing through the Page Videos API using a public
  HTTPS video URL and an authorized Page token.

The local studio does not currently host media publicly. Therefore Instagram
and Facebook remain blocked until a public media URL/hosting service is
configured for the specific episode. No files are made public by this module.

## Secure credentials

Secrets are stored in the OS keyring, not in SQLite or source code.

Use the interactive CLI (it prompts without echoing the secret):

```bash
python -m studio.social_credentials status
python -m studio.social_credentials set youtube access_token
python -m studio.social_credentials set youtube refresh_token
python -m studio.social_credentials set youtube client_id
python -m studio.social_credentials set youtube client_secret
python -m studio.social_credentials set youtube privacy
python -m studio.social_credentials set tiktok access_token
python -m studio.social_credentials set tiktok open_id
python -m studio.social_credentials set facebook access_token
python -m studio.social_credentials set facebook page_id
python -m studio.social_credentials set instagram access_token
python -m studio.social_credentials set instagram user_id
```

Only configure credentials obtained through the platforms' official OAuth
authorization flows. Do not paste tokens into ChatGPT, source code, environment
files or SQLite. The CLI supports storing credentials; the platform apps,
OAuth approvals, scopes and account authorization still have to be created
outside this repository.

## TikTok consent

TikTok Direct Post requires creator-info preflight and explicit consent for
each post. This is a platform authorization step, not a creative re-review.
Record it only after the owner has seen the creator identity/privacy options:

```python
from studio.social_publishing_worker import set_distribution_consent

set_distribution_consent(
    "data/studio.db",
    episode_id=1,
    platform="tiktok",
    privacy_level="SELF_ONLY",
)
```

The selected privacy value is checked again against TikTok's live creator
privacy options immediately before posting.

## Distribution worker

```python
from studio.social_publishing_worker import run_once

result = run_once(
    db_path="data/studio.db",
    agent_id=5,  # Distribution Manager; must be active
)
print(result)
```

One platform job is handled per call. Processing states are polled later.
Successful platforms are not uploaded again. Failed/blocked jobs are not retried
forever; fix the connection or consent issue and explicitly call
`retry_distribution_job`. The episode is marked fully published only after all
four target platform jobs have confirmed success.

This worker does not activate agents, create developer apps, grant OAuth scopes,
make private media public, or bypass platform consent/audit requirements.
