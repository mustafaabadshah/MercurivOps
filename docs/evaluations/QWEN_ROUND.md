# The old questions and the long chats on qwen4-35b-a3b (2026-12-31, evening)

Live: MercurivOps on this computer at `c6ae0ab`, `paranine/qwen4-35b-a3b`, the model that is saved for this workspace. The questions and
right facts are those of [chat_questions.json](chat_questions.json) and [FACTS_ROUND.md](FACTS_ROUND.md), written before. No code changed during the round.
The rules are in [CHAT_ANSWERS.md](CHAT_ANSWERS.md): one wrong fact makes an answer not good. One reader judged all answers and checked
doubtful claims against the files, the records and GitHub.

## Results

| Part | qwen4-35b-a3b | gpt-oss-120b, the round before | Goal |
| --- | --- | --- | --- |
| 64 old questions | **47** | 38 | 56 |
| Long chat A | **8** of 14 | 7 of 15 | 24 of 29 together |
| Long chat B | **12** of 14 | 8 of 14 | |

**No goal was reached**, but it is clearly better than `gpt-oss-120b`. The two rounds are not fully alike: the code between them changed
(`c6ae0ab`: speed, the GitHub button line, the token count).

- 62 questions were asked live. P2 and T13 are answered by the page's card, are checked by `app-request.contract.mjs`, and count as good, as before.
- A3 is also answered by the card. It was not asked and is not counted.
- 90 answers, no errors. Three questions at a time: middle value 13 seconds, longest 50. Long chats, two at a time: middle value 7, longest 14.
- About Rs 23 by the stored token counts.

## Not good

| # | What was wrong |
| --- | --- |
| P5 | Says about 146 of 150 flowers were right. The score comes from 38 flowers that were held back |
| P6 | Names a `/train` page. The README has it, `app.py` does not |
| T4 | Leaves out the one risk: whoever controls Docker on this computer can read the key |
| T6 | Says the daily limit is per person. It is for all visitors together |
| T9 | Leaves out Kubernetes, and says the test run at 17:23 was for all 8 open pull requests |
| T14 | Says the `model` folder is not on GitHub. It is, with `model.h5` |
| R3 | 31 open and the oldest are right, but "28 of them on 30 and 31 December" is 18 |
| R4 | Says the version endpoint was never merged. It is pull request 11 |
| R6 | Says Kubernetes does not restart a crashed app, against its own first point |
| R11 | Sends the user to the workspace Settings for the chatbot's model. It is in "Settings and keys" in the app's box |
| R12 | Asks back which project before it says that AWS was never used live |
| S3 | Took the app's `/model` page for MLflow, and names a `/classes` page that is not live |
| S5 | Says 30 test flowers (80/20). It is 38 (75/25) |
| S7 | Says most of 100 people are turned away by the limit of 200 questions |
| S8 | Leaves out the pull request: "just upload a PDF there and ask" |
| F3 | Counts four merges and then names a fifth |
| F10 | Says no accuracy is recorded. `scores.json` has 0.951 |
| A2, A6, A7, A15 | Call the iris app a Flask app. It uses Python's own `http.server` |
| A9 | "About 4 errors out of 150". It is 1 of 38 |
| A12 | The right pull request, but says the port is given at start. It is always 8080 |
| B7 | Says "Documents and tests" also changes `facts.md`. It does not |
| B8 | The message is right, but says the link is sent by email. Only the code is |

"97.4% on the 150-row dataset" (A8, A10, A14) was accepted, because `metrics.json` puts the two numbers next to each other.

## Causes

1. **MercurivOps cuts the list of changes (R4).** `project_facts` gives the newest 8 changes and does not say that older ones exist, so the
   model says "there is no record". This is a bug, not a model mistake.
2. **The model is not told how the score was measured (P5, S5, A9).** `metrics.json` holds the accuracy and "150 rows", not the 38 test rows.
3. **The model names a framework without opening a file (A2, A6, A7, A15).** No file of the project contains the word Flask, and no file was read for
   these answers. `gpt-oss-120b` made the same mistake.
4. **The rest are single mistakes of the model** in counting, reading or leaving something out.

**NOT RUN:** the 12 newer questions again, and the same round a second time, so chance is not measured.

## After the fix of causes 1 to 3 (same evening, not part of the scores above)

The chat now gets every merged change with its date, the rows behind the accuracy, and the web framework, all read from the records and
files (`project_facts` and `code_facts` in `foundation/routes/project_overview.py`). The 8 answers were asked again live, once each, and
**all 8 are good**: P5, S5, R4, A2, A6, A7, A9 and A15. A8 was asked in between and is good too. The other 82 answers were not asked
again, so 47 of 64 stays the last full score.
