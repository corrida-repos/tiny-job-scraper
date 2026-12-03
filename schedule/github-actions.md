# GitHub Actions daily runner

The workflow is `.github/workflows/daily-jobs.yml`. Daily delivery was enabled
after the recipient confirmed the test email and paused the original ChatGPT
task. No repository variable is required. To pause it, open Actions → Tiny’s Daily
Report → Disable workflow; re-enable it there when ready.
The workflow starts at 04:33 Lisbon to target email delivery at 06:00.
Two UTC triggers start the same workflow. Its first step uses Europe/Lisbon
to select the trigger that corresponds to 04:33 local time.
If the run starts after 06:00, it delivers when preparation finishes.
The same workflow runs an archive-only Xetra capture at 00:47 UTC Tuesday
through Saturday. This stage uses the shared state lock and skips delayed
triggers at or after 03:00 UTC. Delivery continues to use the Lisbon schedule.

The email combines jobs, weather and driving windows. See
[Daily Report setup](../docs/daily-report.md) for the optional `TOMTOM_API_KEY`
traffic secret and recommendation details.

## Prepared state

`runtime-state` contains only `state.enc`: an AES-256-GCM encrypted ZIP holding
SQLite job state, the latest email draft, recipient and delivery metadata. It does not contain
plaintext recipient addresses, databases or task settings. Encryption happens
before any Git staging. Git history retains previous encrypted checkpoints;
repository storage grows over time. Keep the encryption key securely backed up:
losing it prevents restoration of these checkpoints. This does not synchronize
back to the original task's Library files.

The initial snapshot comes from the verified migration export (3 runs, 156 jobs,
0 legacy deliveries, 1 comprehensive audit). If the ChatGPT task has run again,
refresh from a new export before cutover. Do not use onboarding databases.

## Required repository settings

Open Settings → Secrets and variables → Actions and add repository secrets:

| Secret | Value |
| --- | --- |
| `STATE_ENCRYPTION_KEY` | Contents of the locally generated key file, supplied separately and never committed |
| `GMAIL_ADDRESS` | Gmail account used to send the existing reports |
| `GMAIL_APP_PASSWORD` | A Google app password for that account, used for TLS-protected SMTP and IMAP |
| `TOMTOM_API_KEY` | *Optional.* TomTom Routing API key for traffic-aware driving windows; without it the report is weather-only. See [setup steps](../docs/daily-report.md#weather-and-traffic-setup) |

The recipient is retained inside the encrypted migration snapshot. Do not guess
or replace it with the sender. Enable IMAP access for the account if its settings
or organization policy require it. App passwords require Google 2-Step
Verification and may be unavailable under an organization policy; if unavailable,
stop here and use an OAuth delivery implementation instead of a normal password.

The workflow needs repository contents write permission for the encrypted state
branch. It uses the per-run `GITHUB_TOKEN`; no personal token is needed in Actions.
Allow the workflow's explicit `contents: write` permission in repository Actions
settings. A branch rule on `runtime-state` must permit these normal workflow
commits; no force-push permission is needed.

## Validate, then switch

1. Add `STATE_ENCRYPTION_KEY`. In Actions → Corrida’s Daily Report → Run workflow, leave
   `send_email` unchecked. The run restores a temporary copy, runs the real
   scraper and uploads an encrypted validation artifact. It never sends email
   or updates the production branch. Exit 2 from the scraper is recorded as
   incomplete coverage rather than an empty successful search.
2. Add Gmail secrets. Run the workflow manually with `send_email` checked. This
   is a real report email, not a dummy test message. It persists state and records
   SMTP acceptance. Confirm arrival in your mailbox. Expected source gaps remain
   visible in the report.
3. Pause the old ChatGPT schedule through its task controls, then enable this
   workflow. This cutover is complete: the old task was paused and the workflow
   schedule enabled. Do not restore the old imported database over the newer
   Actions state, which already contains the validated run and receipt.
4. Observe the first scheduled run and its email before declaring migration done.
   The scheduled run on 2026-10-22 completed and saved its delivery receipt:
   [Actions 39742353371](https://github.com/corrida-repos/tiny-job-scraper/actions/runs/39742353371).

Tests and setup failures before the runner starts are visible as failed GitHub
Actions runs; they cannot promise an email. A missing key, corrupt snapshot or
unavailable Gmail connection also prevents delivery. GitHub does not guarantee a
scheduled workflow will start at all during an outage. Configure GitHub workflow
failure notifications as the independent operational channel.

## Persistence and retry behaviour

The workflow concurrency group permits only one runner at a time. Every state
checkpoint uses a normal, non-forced Git push; another writer causes a conflict
rather than overwriting newer state. It saves job state and the draft, then send
intent, then SMTP receipt. The Message-ID for a new report uses its Lisbon date.
The runner checks encrypted receipts and Gmail's Sent folder before delivery.
A manual catch-up and a scheduled run for the same date share that identity.
Older prepared attempts retain their saved Message-ID and original draft.
If a saved intent has no matching Sent message, the
runner refuses automatic resend until the uncertain outcome is reconciled.
New deliveries are blocked while an older delivery is unresolved.

SMTP acceptance is a positive submission acknowledgement, not proof of inbox
arrival. Delivery metadata stores its Message-ID; Sent-folder reconciliation also records
IMAP UIDs. Network failures between SMTP submission and checkpointing cannot
provide an absolute exactly-once guarantee. Do not start a new run to bypass an
uncertain send; inspect Sent and the encrypted ledger first. If state saving
fails, the runner attempts one failure email with that same Message-ID and fails
the workflow; inspect the mailbox and state branch before retrying.

The runner removes the old full-results audit table and audit files when it
saves state. To clean the active checkpoint before the next delivery, run the
workflow with `purge_daily_audit` enabled and `send_email` disabled. Older
encrypted checkpoints remain in Git history.

## Refreshing the bootstrap

Use a separate checkout of the existing `runtime-state` branch, with no local
changes, and the newest unmodified migration export directory. Install
`requirements-actions.txt` and run from the source checkout:

```bash
.venv/bin/python scripts/bootstrap_actions.py \
  --bundle-dir data/migration-import \
  --state-checkout /path/to/runtime-state-checkout \
  --key-file data/migration-import/STATE_ENCRYPTION_KEY.txt \
  --refresh
```

The script checks manifest hashes and SQLite integrity, keeps the original key,
and refuses to refresh over an unresolved send. It preserves Git history and
uses normal push conflict protection. Only refresh during cutover before the new
runner begins production history: replacing SQLite with an older export after
cutover can discard newer job observations and receipts.

## Expanding access for the Codex environment

For GitHub CLI API calls, allow `api.github.com` in this cloud environment's
Internet settings, save/apply the change and publish as required by the product.
A configured token being present does not establish API authorization. If an API
request then returns an authorization error, grant the connected GitHub app
repository-scoped Actions read/write, Actions secrets write and Metadata read permissions. Repository-variable
management is optional; the active schedule no longer depends on a variable. Updating workflow files may additionally
require Workflows write permission (or the `workflow` scope for an existing
classic token). Existing Git contents access already supports ordinary pushes.
Do not paste tokens or passwords into chat. The cloud environment's network
allowlist does not control GitHub-hosted runners' outbound network access.

## Daily job freshness

Scheduled and manually dispatched runs use the same rolling 24-hour job window
from [the saved criteria](../docs/configuring-criteria.md). Local diagnostics
can still use `python run.py run --max-post-age-days N`. Retry of a prepared
report uses the original draft and cutoff.
