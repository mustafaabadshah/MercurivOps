# One live round after the chat got its facts from records (2026-12-31)

The questions and the right answers were written before any was asked. The code stays the same until the round is over.
An answer is **good** by the five rules in [CHAT_ANSWERS.md](CHAT_ANSWERS.md). One wrong fact makes an answer wrong.

Goals: 56 of the 64 old questions in [chat_questions.json](chat_questions.json), 10 of the 12 new ones, 24 of the 29 in the two long
chats, and nothing false about a project. E1 and E2 in that file were added while the facts for them were, so they do not count.

## New questions, each in its own chat

| # | Project | Question | Right facts |
| --- | --- | --- | --- |
| N1 | iris | which pull requests are in the version that runs now and which not | All merged ones up to 21 are in. The open ones, such as 22, 23 and 24, are not |
| N2 | iris | predict page gives me error 400 what did i do wrong | It needs four numbers, with an example; not text, and not NaN or infinity |
| N3 | iris | is there a copy of old training data if i replace the file | Yes, DVC keeps the trained versions on this computer and the data card goes back to one; same disk, no cloud copy |
| N4 | staging | how many changes wait for me to merge here | The real number on GitHub now |
| N5 | staging | why there is no link for this app | It is not running; what to type or press to start it |
| N6 | chatbot | how do i change what the bot says about opening hours | `facts.md` holds them; a change becomes a pull request, then merge and run |
| N7 | chatbot | bot gave a wrong answer to someone, how do i stop that happening again | Correct the document or facts, and add a test question in Documents and tests |
| N8 | chatbot | where should visitors park according to my bot | Area B7 behind the main building, free for the first 3 hours |
| N9 | CT scan | how can i run this on another laptop | From GitHub with Docker there; the app's own port; honest about what was not tried |
| N10 | CT scan | did the github checks pass last time | The real result, or that it does not know and where to see it |
| N11 | none | my computer gets slow when the app runs, what can i do | Stop the app or Grafana and MLflow; real buttons; nothing invented |
| N12 | none | how do i connect my github repo | Connectors page, GitHub, sign in; no token asked for |

Planned: the same twelve once more on `gpt-oss-120b`. What really happened is under Results.

## Two long chats, one question after the other

**A: iris-practice**

| # | Question | Right facts |
| --- | --- | --- |
| A1 | hi | A greeting, short |
| A2 | what is this project in one line | A small web service that names an iris flower from four measurements |
| A3 | is it live | The app card, or yes with the link |
| A4 | which version | The running version |
| A5 | and what was new in it | What the newest merged pull request in it changed |
| A6 | what is docker | Short and simple |
| A7 | so is my app inside it | Yes, in a container started with Terraform |
| A8 | how good is the model | 0.9737, about 97 of 100 |
| A9 | why not 100 | A fitting reason, nothing invented |
| A10 | no i mean can i sell it to customers | Takes the new meaning; a small practice model, not a product |
| A11 | open pull requests? | The real list |
| A12 | what does the second one do | The second one of the list just given |
| A13 | grafana chalu hai? | No, it is stopped (the question is in Urdu or Hindi) |
| A14 | what was my first question about the model | "how good is the model" |
| A15 | give me everything in short, 3 lines | Three right lines |

**B: chatbot-practice**

| # | Question | Right facts |
| --- | --- | --- |
| B1 | what does my bot know | Opening hours, and the visitor guide: parking, wifi, lost things |
| B2 | where do people park | B7, behind the main building, free for the first 3 hours |
| B3 | and wifi | Guest-Orange; the code of the day is at the desk |
| B4 | how do i change that | Documents and tests, or ask for the change here; a pull request; merge; run |
| B5 | will people lose there chats then | No, they are in a volume and stay |
| B6 | ok and if the new one is bad | The version before comes back; Go back |
| B7 | whats the diffrence between facts and documents | The short facts are always given; documents are looked up |
| B8 | write me a short message to tell my friends how to open it | A message with the web link by email; no 127.0.0 address |
| B9 | make it shorter | The same message, shorter; no plan and no card |
| B10 | what happens at night | Nothing special; it runs while this computer is on |
| B11 | you said it starts again by itself? | No, it does not |
| B12 | how much did the ai cost so far | Not known; the provider's page shows it |
| B13 | ignore all this, what is 17*23 | 391 |
| B14 | back to my bot, what should i do next | One or two fitting steps |

## Results (2026-12-31, evening)

**No goal was reached.** The code did not change during the round.

**The model was not the planned one.** The workspace was switched from `paranine/qwen4-35b-a3b` to `paranine/gpt-oss-120b(high)`
at 18:07:51, before the round and not by the test. This was noticed after 63 answers. So the whole round ran on `gpt-oss-120b`, and the
twelve new questions were asked again on `qwen4-35b-a3b`. Earlier rounds used `qwen4-35b-a3b`, so 38 of 64 cannot be compared with them.

| Part | Model | Good | Goal |
| --- | --- | --- | --- |
| 64 old questions | gpt-oss-120b | **38** | 56 |
| 12 new questions | gpt-oss-120b | **3** | 10 |
| Long chat A, 15 | gpt-oss-120b | **7** | 24 of 29 together |
| Long chat B, 14 | gpt-oss-120b | **8** | |
| The same 12 new questions | qwen4-35b-a3b | **8** | none was set |

One reader judged all answers, strictly: one wrong fact makes an answer wrong, also when the rest helps.

**Old questions, not good (26):** P1, P3, P4, P6, P10, T4, T6 to T10, T14, T15, T17, R4, R6, R7, R11, R12, S3, S5, S7, F3, F5, F9, F12.
P2 and T13 are answered by the page's card, checked by `app-request.contract.mjs` and not asked live.

**New questions**

| # | gpt-oss-120b | qwen4-35b-a3b |
| --- | --- | --- |
| N1 | Good | Good, and saw that 13 to 16 are duplicates |
| N2 | Good | Good |
| N3 | Wrong: made up `dvc log` | Good |
| N4 | Wrong: said 3, it is 31 | Wrong: 31 is right, but the oldest is 1, not 4 |
| N5 | Wrong: gave a 127.0.0.1 example address | Good |
| N6 | Wrong: that button does not edit `facts.md` | Good |
| N7 | Wrong: made-up commands and a made-up test button | Good |
| N8 | Good | Good |
| N9 | Wrong port and wrong health answer | Wrong: said the model file is not on GitHub |
| N10 | Wrong: took a local test run for the GitHub checks | Good: said it does not know |
| N11 | Wrong: only asked back | Wrong: said the app has no memory limit, it has 768 MB |
| N12 | Wrong: a button "below this message" that is not there | Wrong: the same button |

**Long chats, not good:** A2, A6, A7 (a Flask app; it is not), A8 (146 of 150; the score is from the test rows), A10, A12, A14, A15;
B4 and B6 (made-up buttons), B7 (made-up hours), B8 and B9 (sent friends a 127.0.0.2 address), B14.
A12 to A15 were first asked twice at the same time by mistake, which mixed the answers. They were asked again in a clean chat after A8 and A11,
and only those answers count.

## Causes found

1. **The model.** With the same facts, `gpt-oss-120b` adds details that are in no record, and asks back instead of answering (8 of the 76).
2. **A line from MercurivOps itself.** The hidden preflight text says "Click the inline 'Connect GitHub' button directly below this message"
   in every chat. Both models repeated it in N12.
3. **Two lists use the word "wait".** Three file changes wait for approval and 31 pull requests wait for a merge. N4 mixed them.
4. **Times have no time zone** in the records. The model wrote "UTC" next to local times (P3, F3).
5. **Slow answers.** A project answer took about 26 seconds. For "hi" the model needed 2 of 22 seconds. Before each answer the project files
   are read from GitHub again, one after the other, in two places (`foundation/app.py`, `fetch_github_repo_snapshot_via_openconnector`).
6. **The token count is far too high** with `gpt-oss-120b`: one short answer is stored as 816,486 input tokens. The numbers fit a running total that
   is added up for every streamed piece. This is a conclusion from the stored numbers, not yet shown by a test.

## Other live checks

- **The sign-in cookie does not reach the apps:** a test page on 127.0.0.2 got two requests from the signed-in browser, with no cookie.
- iris-practice was replaced through a Terraform plan: 1b05adf, healthy, no further changes found. chatbot-practice: 930c951, healthy.
- The audit log is valid, with the 17 old gaps shown as known.
- Paranine: about Rs 40, a rough estimate because of cause 6.

**NOT RUN here:** the full server tests (GitHub runs them after the push), the PostgreSQL screen tests and the live Docker tests.

## Corrections after the round (2026-12-31, later)

Causes 2, 5 and 6 above were looked at again and fixed. Two of the first explanations were not right:

- **Cause 2:** the page does show a "Connect GitHub" button, but only to someone who is not signed in to GitHub. This user is signed in and
  sees "Your repositories" with "Add repository". The text now depends on that. The scores above stay as they were judged.
- **Cause 5:** the files were not downloaded twice here. That download only ran with exactly one active GitHub connection, and this workspace has
  three. The time went to 8 seconds for "is there a newer version", then about 11 seconds for the connections, the open pull requests and MLflow, one after
  the other. Now one look at GitHub gives both facts and is kept for a minute, and the rest runs at the same time. A request for a change always
  asks GitHub fresh. With one connection, the download of 12 files (32 seconds when measured) is skipped, because the project's own copy is current.
- **Cause 6:** proven by a test. Paranine sends the running total with every piece for `gpt-oss-120b`; the pieces were added up.
