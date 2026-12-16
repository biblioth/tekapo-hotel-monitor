# LakeWatch Cloudflare sensor

This Worker is LakeWatch's high-frequency state owner. It runs without a
personal computer, checks six stay targets every five
minutes, persists observations and the confirmed state in D1, asks a targeted
GitHub Actions Playwright job to validate candidate inventory, and delivers
confirmed alerts through Cloudflare Queues.

The direct adapters are:

- Ranginui — STAah property inventory
- Lakeview Tekapo — Guesty listings for the configured dates and guest count
- Grand Suites — Ibex room inventory
- Peppers Bluewater — Accor GraphQL availability
- The Hermitage booking system — `MFQQ` and `MFQSS` family rooms for
  5–6 and 6–7 February 2027 via Agilysys room rates

Tasman Holiday Parks Hahei Beach remains documented in `hotels.json` but is
disabled because the configured one-night stay requires a minimum two-night
booking. Disabled entries are excluded from both the Cloudflare sensor and the
legacy manual fallback.

Galaxy uses hourly SiteMinder browser checks. Lakeview falls back to a browser
reading Guesty listing JSON when the direct query fails. A blank response is never
treated as sold out. Hermitage stores JSON diagnostics (codes, total, matched)
in sensor_observations.message, keeping filtered rooms out of offers and alerts. All hotel and stay
configuration now lives in the repository-level `hotels.json` file.

## State and notification flow

```text
API observation
  ├─ confirmed transition → D1 event
  └─ candidate transition → targeted GitHub Playwright
                            → authenticated /validation callback
                            → confirmed or rejected D1 event

confirmed D1 event → one Queue delivery per configured channel
                   → Feishu / PushPlus independently retried
```

An actionable candidate never replaces the last confirmed D1 snapshot before
the browser callback succeeds. Repeated candidate observations share one
idempotent pending validation. GitHub Actions is an execution engine only; it
does not own Cloudflare state or send Cloudflare-originated alerts.

## Local verification

```bash
npm ci
npm test
npm run check
```

For a local D1 database:

```bash
npx wrangler d1 execute lakewatch --local --file=./schema.sql
npx wrangler dev --test-scheduled
```

## Fresh Cloudflare setup

1. Log in with `npx wrangler login`.
2. Create D1 and copy its ID into `wrangler.jsonc`:

   ```bash
   npx wrangler d1 create lakewatch
   npx wrangler d1 execute lakewatch --remote --file=./schema.sql
   ```

3. Create the notification Queue and dead-letter Queue:

   ```bash
   npx wrangler queues create lakewatch-notifications
   npx wrangler queues create lakewatch-notifications-dlq
   ```

4. Create a fine-grained GitHub token restricted to this repository with
   `Contents: write`, then save Worker secrets:

   ```bash
   npx wrangler secret put GITHUB_TOKEN
   npx wrangler secret put ADMIN_TOKEN
   npx wrangler secret put VALIDATION_TOKEN
   npx wrangler secret put FEISHU_WEBHOOK_URL
   npx wrangler secret put FEISHU_WEBHOOK_SECRET
   npx wrangler secret put FEISHU_ALERT_WEBHOOK_URL
   # Optional when the alert-only bot has signature verification enabled:
   npx wrangler secret put FEISHU_ALERT_WEBHOOK_SECRET
   npx wrangler secret put PUSHPLUS_TOKEN
   npx wrangler secret put PUSHPLUS_TOPIC
   ```

   PushPlus 渠道由 `wrangler.jsonc` 的 `PUSHPLUS_CHANNELS` 控制。`wechat,clawbot`
   会分别投递到微信公众号和微信 ClawBot，并各自独立重试。

   `FEISHU_ALERT_WEBHOOK_URL` 是额外的放房提醒群机器人，只接收确认后的
   `availability_returned` / `new_room` 事件，不接收 D1 日报。它与原飞书机器人
   使用独立的 Queue 投递和重试记录。

5. Deploy with `npx wrangler deploy`.
6. In GitHub Actions secrets, configure:
   - `CLOUDFLARE_VALIDATION_URL`, for example
     `https://lakewatch-sensor.<subdomain>.workers.dev/validation`
   - `CLOUDFLARE_VALIDATION_TOKEN`, exactly matching the Worker
     `VALIDATION_TOKEN` secret.

## Existing D1 migrations

Do not reapply `schema.sql` to an existing database. Back it up, then apply each
missing additive migration once, in version order:

```bash
npx wrangler d1 export lakewatch --remote --output lakewatch-before-v2.sql
npx wrangler d1 execute lakewatch --remote --file=./migrate-v2.sql
npx wrangler d1 execute lakewatch --remote --file=./migrate-v3.sql
```

`migrate-v3.sql` adds indexes used by the five-minute cycle recovery, health
checks, cycle cleanup, and daily reporting. It prevents the growing cycle table
from consuming the free-plan row-read allowance through full scans.

## Shadow and cutover

Production is committed with `SHADOW_MODE=false`. To run another comparison,
temporarily set it to `true`; shadow mode records real API observations but
does not dispatch browsers, enqueue alerts, or send the D1 daily summary.

Cut over only after the comparison is clean:

1. Set the repository Actions variable `CLOUDFLARE_PRIMARY=true`. The legacy
   browser monitor and SQLite daily summary are manual-only fallback workflows;
   they do not create scheduled runs in normal production.
   The targeted Cloud-triggered browser validation workflow remains available.
2. Change `SHADOW_MODE` to `false` and deploy.
3. Run the Worker `/run` endpoint once with `Authorization: Bearer <ADMIN_TOKEN>`.
4. Confirm `/health` returns HTTP 200 and Queue deliveries appear in D1.

Rollback is the reverse: set `SHADOW_MODE=true`, deploy, set
`CLOUDFLARE_PRIMARY=false`, then manually run **Legacy hotel monitor (manual
fallback)**. Restore a legacy schedule in a dedicated rollback commit only when
the fallback must remain active for an extended period.

## Runtime behaviour

- Direct sensors run every five minutes with concurrency three.
- A failed cycle is closed as `error`; any cycle left `running` for more than 15
  minutes is automatically recovered by the next sensor run and exposed by
  `/health` and the daily summary.
- Booking requests retry a timeout once. A failed check then backs off that hotel for 15 minutes, the second for 30
  minutes, and later consecutive failures for at most one hour. A cycle that
  skips any backed-off hotel is marked `partial` instead of `success`.
- Candidate validation dispatches are retried after 15 minutes.
- Notification channels have independent delivery records and Queue retries.
- Browser-only hotels run hourly; direct API hotels do not receive an hourly
  full-browser pass.
- Browser-only callbacks carry the originating sensor cycle ID, so a retried
  GitHub job cannot record the same observation twice. The only eventless
  callback for an API target is a Guesty fallback from a known sensor cycle less
  than five minutes old without a newer snapshot.
- The five-minute sensor cron also queues the previous Shanghai day's summary
  starting at 00:10. Subsequent ticks that day retry missing work. The queue
  consumer uses the original scheduled time and D1's unique date/channel key.
  Existing delivery retries stay separate from report generation.
- Observations, completed events, deliveries, and cycles are retained for 90
  days.
- `/health` reports sensor, browser-only, validation, and notification health.
  It returns HTTP 503 when a direct sensor is in error backoff, the latest cycle
  skipped a hotel, or the sensor is stale. In active mode it also fails if
  Galaxy is in error or has not reported for 150 minutes, validation is
  stuck for 45 minutes, notification delivery is stuck for two hours, or no
  notification channel is configured. Shadow mode intentionally checks only
  the sensor path.
- Cloudflare dispatches the GitHub health workflow at minute 15. The GitHub
  schedule at minute 27 remains independent. At 01:15 UTC the workflow also
  probes up to two future Tuesdays with no callback, storage or alert secrets.
  Two failed probes fail the controls job. No positive result produces a warning. A non-200 response fails the workflow and preserves the response
  as an artifact, so a total Worker/Cron outage is still externally visible.
