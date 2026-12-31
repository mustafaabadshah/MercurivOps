# Night round, 1 January 2027: does it do what a DevOps engineer does every day?

Method: walk every page, ask 20 new questions in the real chat, compare with what DevOps engineers use and do, then fix and try again live.

## What the surveys say, and what is here

Sources: [JetBrains, State of CI/CD 2026](https://www.jetbrains.com/pages/state-of-cicd2026/), [Spacelift, DevOps tools](https://spacelift.io/blog/devops-tools),
[KodeKloud, a day in the life of a DevOps engineer](https://kodekloud.com/blog/a-day-in-the-life-of-a-devops-engineer/),
[NovelVista, SRE activities](https://www.novelvista.com/blogs/devops/sre-activities-checklist-2025).

| Daily work | Before | Now |
| --- | --- | --- |
| See at a glance what runs | One project at a time | All projects on Status |
| Read logs | Not possible in MercurivOps | Card in chat and on Status, with search and "Only errors". Secrets are hidden |
| Look for new security holes in what runs | Only by hand, before running | Once a day and after each new version, with a Slack message for new serious holes |
| Patch the base system | Never: a build used the old base image that was on the computer | Each run takes the newest base. Without internet the old one is used |
| Know down time and delivery speed | Not counted; the chat guessed "1 minute" | Counted from the records: versions, failed starts, stops, time down, time from change to live |
| Incidents | List mixed with buttons that did nothing | Open problems first, solved ones folded |
| Pipelines, infrastructure as code, monitoring | GitHub Actions, Terraform, Helm, Prometheus, Grafana, MLflow | Unchanged |

Not added: Loki, Jaeger, Argo CD, Vault. Together they need more memory than this computer has free.

## Pretend parts that were removed from the Automations page

Automation rules were saved and never run. "Rollback" and "Diagnostics" changed only a word in the record. The page now lists the five jobs that do run, each
with the time of its last look. The API addresses are kept for other callers.

## Pending

Security review of the log route and the daily check (owner only, no new port, the image is read and never started) is pending.
