# Cloudflare's own program, in an image that also has `timeout`: the link then ends by itself, whatever happens to MercurivOps.
FROM cloudflare/cloudflared@sha256:1984c699f48667554b8249e4f4953bf3d217ec20a9f6974a3770fb79712087e4 AS cloudflared
FROM python:3.12-slim
COPY --from=cloudflared /usr/local/bin/cloudflared /usr/local/bin/cloudflared
USER 65532:65532
