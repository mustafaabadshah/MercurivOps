# GitHub Webhook Security (M50)

## Authentication & Deduplication
`/webhooks/github` in `foundation/app.py`:
- Streams raw request bytes up to `2_000_000` bytes (`413` if oversized).
- Validates `x-hub-signature-256` against `GITHUB_WEBHOOK_SECRET` using constant-time `hmac.compare_digest` (`github.signature_valid`, returning `403` on invalid/missing signature).
- Validates `x-github-delivery` length and JSON dict structure (`400` on malformed delivery/payload).
- `handle_delivery` normalizes supported events (`normalize_github_webhook` in `foundation/v3/github_engineering.py`) and persists `GitHubWebhookEventRecord` alongside `Delivery`.
- Replaying the same `delivery_id` with identical `payload_digest` returns `{"duplicate": True}` without duplicate side effects; replaying the same `delivery_id` with a different `payload_digest` raises HTTP `409`.
- Webhook delivery updates repository index/revocation state only and never bypasses M40 approval policy.
