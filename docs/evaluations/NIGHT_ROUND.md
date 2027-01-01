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

## Live results on the practice projects

- **Security:** the chatbot had 101 known holes with a fix, 14 of them serious, all in its two-month-old base image. After one "Run again" there were 6 and
  none serious. The new version was live in about two minutes, and "Go back" stayed possible.
- **Questions:** the eight weak ones were asked again and then ten new ones. All were read one by one. Corrected after reading: Jenkins and GitLab were called
  "available", "your app is safe" said too much, the version behind "Go back" was wrong, the app's own memory was unknown, and projects could not be compared.
- **The daily check by itself:** ten minutes after the start it checked iris-practice without a click and found 2 serious holes, both in Python's own tools.
- **One sentence to a live version:** "when an answer fails, the question I typed is lost. Put it back in the box" with Auto-approve: right plan in 35 seconds, a
  one-line change, tests, pull request 9, green checks, merge popup, new version live. 6.5 minutes in all, 65 seconds of it waiting for GitHub to open the pull
  request. Then tried on the page with a forced failure: the question came back and was sent again.
- **Page bugs found by using it:** a new chat showed the box of an older request, "Rollback" did nothing, the phone layout squeezed the message
  box, and `{"problems": []}` from the second check flashed in the answer.

## A test copy beside the live app (2027-01-01)

Live on chatbot-practice, with pull request 10 (the time beside each new message), which the model wrote after three refused tries.

| Check | Result |
| --- | --- |
| Start with **Try it first** | Under 2 minutes, with its own app, Postgres, Redis and worker |
| Live app asked about once a second meanwhile | 144 answers, 0 failures |
| Chats in the copy | 14 of 16: the other two are newer than the last backup |
| A new question in the copy | Saved in the copy only; the live chats did not change |
| **Remove** | Checked for left containers, volumes, networks and images: none |
| Chat questions about it | 4 asked, 4 right |
| Removal after the merge and after 4 hours | Tested with a fake Docker only, NOT RUN live |
| A test copy of iris-practice, pull request 24, started from the chat | Ready in 34 seconds. Its new `/classes` page answers in the copy and is not in the live app. Removed, nothing left |

## Pending

Security review of the log route and the daily check (owner only, no new port, the image is read and never started) is pending.
The same for the test copy: it runs the code of a pull request that is not merged, with the saved keys and a copy of the live data, after the owner presses the button.
