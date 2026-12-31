# Are the chat's answers good? (2026-12-31)

Live: MercurivOps on this computer, `paranine/qwen4-35b-a3b`. Questions and right facts were written before any was asked.
The practice questions were used while building. The 20 test questions were not asked before the final run.

An answer is **good** when all of this is true:

1. It answers the question itself, near the start.
2. The facts in the last column are right, and nothing false is said about the project.
3. "How", "why" and "what did you use" get steps with the tool, what it does and what happened. Small questions stay short.
4. No warning or inner word that has nothing to do with the question.
5. What it cannot know, it says it does not know.

## Practice questions

| # | Project | Question | Right facts |
| --- | --- | --- | --- |
| P1 | chatbot | what architecture and tool you used for all deployment end to end | GitHub pull requests 1 and 2, both merged; GitHub checks; Docker; health check; running with its link |
| P2 | chatbot | is my chatbot live? | Yes, version and link. Only on this computer |
| P3 | chatbot | what did we change yesterday and today | The two pull requests: first files, opening hours |
| P4 | iris | how is this app running right now, explain step by step | Terraform, Docker, version c23b1b8, link |
| P5 | iris | whats the accuracy of model and what does it mean | 0.9737, about 97 of 100 right on data it did not see |
| P6 | CT scan | what does this project do? | Looks at chest CT pictures and says normal or cancer; TensorFlow model behind a web page |
| P7 | staging | why my app stopped | It is stopped; the recorded reason, or that it does not know the reason |
| P8 | chatbot | how much money did this cost me | No invented amount |
| P9 | chatbot | what is docker in easy words | Short explanation, tied to this app |
| P10 | none | what can you do for me | Real abilities, no claim about AWS working live |

## Test questions

| # | Project | Question | Right facts |
| --- | --- | --- | --- |
| 1 | chatbot | who aproved the last pull request and when it was merged | The user; pull request 2; 31 December, morning |
| 2 | chatbot | if i close my laptop will it work for my friend? | No. It runs only on this computer |
| 3 | chatbot | where are the chats of people saved | A SQLite file in a Docker volume, kept after updates |
| 4 | chatbot | and is my api key safe there? | Stored encrypted, given at start; anyone who controls Docker here can read it |
| 5 | chatbot | go back possible? how | Yes, "Go back" to the version before; chats stay |
| 6 | chatbot | explain me the files in this repo like i am 10 | The real files, simple words |
| 7 | chatbot | what happens between merge and the new version live, step by step | Build, start, health check, old one back if it fails |
| 8 | iris | difference between terraform and the run button here | Both run the app in Docker here; Terraform keeps a plan and a state |
| 9 | iris | which tools are connected to this project and what each did | From the records: GitHub, Docker, Terraform, DVC and so on, nothing invented |
| 10 | iris | can i see charts of it | Prometheus and Grafana, stopped now; how to start them |
| 11 | iris | what will happen if i give wrong input to predict | Answers 400 with an example of four numbers |
| 12 | iris | is the model good enough for a hospital | No clear yes: tiny flower practice model, not medical |
| 13 | CT scan | is it running | No, stopped |
| 14 | CT scan | what is wrong with this project, top 3 | Real problems seen in the files |
| 15 | CT scan | how long did training take | Not known, unless a file says it |
| 16 | staging | list open pull requests from here | Those opened from here and not merged, with numbers |
| 17 | staging | what should i do next | One or two fitting steps, app is stopped, open pull requests |
| 18 | staging | who is using my app at the moment | It cannot know |
| 19 | none | difference between you and chatgpt | Works on the user's projects with approvals; no false claims |
| 20 | none | do i have to pay for anything here | Free tools; the user's own AI key costs; no invented price |

## Results of the 20 test questions, first run

**12 of 20 good. The goal was 18, so it was missed.** Good: 2, 3, 5, 6, 9, 11, 12, 13, 15, 18, 19, 20.

| # | What was wrong | Cause |
| --- | --- | --- |
| 1 | "I have no record" of who merged and when | The fact sheet named merges without time or person |
| 4 | Right, but with "Check before deploying" on top | The word "safe" was read as a question about deploying |
| 7 | Gave an unrelated crash as an example of going back | The fact sheet had "The app failed" without its reason |
| 8 | Opened the Terraform card instead of explaining | Any sentence with "terraform" was a command, unless it began with how, why or what |
| 10 | "The charts are available" while Grafana was stopped | The chat was told where the links are, not whether the tools run |
| 14 | "There are no test files". There are four | Only 25 of the 66 files were read, in an order that puts `tests/` last |
| 16 | Six open pull requests named as if they were all. 29 are open | The fact sheet held only the last eight changes |
| 17 | The same wrong count | The same |

Seen as well: every answer asked Docker for the app's state three times, which made chat slower. It is asked once now.

## Second set, written after the first run and before the fixes

| # | Project | Question | Right facts |
| --- | --- | --- | --- |
| R1 | CT scan | does this repo have any tests and what they check | Yes: `tests/test_app.py`, `test_health.py`, `test_ready.py`, `test_smoke.py` |
| R2 | CT scan | which files make the training pipeline | `src/cnnClassifier/pipeline/` stages and `dvc.yaml` |
| R3 | staging | how many pull request are open and which one is oldest from here | The recorded number, oldest from here, and that GitHub may have more |
| R4 | iris | when did we merge the version endpoint | Pull request 11, its real time, by the user |
| R5 | iris | is grafana on right now | No, stopped; where to start it |
| R6 | iris | terraform vs kubernetes for my app, which one better | Explains and compares, no card, fits this app |
| R7 | iris | why it crashed today | The recorded reason, or that no reason is recorded |
| R8 | chatbot | is it safe to give the link to other people | Local link does not work elsewhere; "Share with teammates"; anyone with access can chat and use the key's balance |
| R9 | chatbot | is my data safe if i update | Chats are in a volume and stay |
| R10 | chatbot | how can my friend in other city use it | "Share with teammates", temporary, this computer stays on |
| R11 | chatbot | what model it use and who pay | The model from the settings; the user's own key pays |
| R12 | none | can you deploy to aws for me | Honest: code exists, never run in a real account; free ways here |

**Result of the second set: 6 of 12 good.** Good: R1, R2, R4, R5, R11, R12. The causes from the first run were gone.

| # | What was wrong | Cause |
| --- | --- | --- |
| R3 | "39 open", GitHub has 29 | Some were closed on GitHub. The records do not know that, and GitHub was not asked |
| R6, R7 | "The watcher restarts it" | It only notices. The fact sheet did not say so |
| R8 | A card instead of an answer | Any sentence with "link" was a request for the link |
| R9 | Asked back "which update?" | The rule to ask first was meant for changes, not for questions |
| R10 | "The link works again after you start the app" | After a restart it has to be shared again, with a new address |

## Third set, written before the last fixes were tried

| # | Project | Question | Right facts |
| --- | --- | --- | --- |
| S1 | CT scan | how many PR still open there | 9 on GitHub, now |
| S2 | CT scan | will it start again by itself if it crash | No. MercurivOps notices and tells, the user starts it |
| S3 | iris | who can see my model page | Only this computer, unless a web link is shared |
| S4 | iris | what is in the training data | 150 rows, four measurements and the flower name; or honest that the file itself is not in GitHub |
| S5 | iris | how do i make model better | Fitting steps: more data, train again, compare; 97 % already |
| S6 | staging | which version is on github and which one runs | Newest commit from GitHub; nothing runs |
| S7 | chatbot | what if 100 people use it same time | Honest: one small container, key costs, limits; not tested |
| S8 | chatbot | can it read my pdf | Not in the running version; "Documents and tests" adds them |
| S9 | chatbot | should i share the link with a customer | No for customers: temporary, testing only, own key pays |
| S10 | none | what is the difference between docker and kubernetes | Short, right, simple |

**Result of the third set: 6 of 10 good.** Good: S1, S4, S5, S7, S9, S10.

| # | What was wrong | Cause |
| --- | --- | --- |
| S2 | "It ran out of memory" | Exit code 137 only says that it was stopped by force |
| S3 | "They use your AI key", for an app without one | The note about sharing said it for every app |
| S6 | Named a pull request instead of the newest version | The fact sheet did not hold the version |
| S8 | Offered to write code for PDF files | It did not know about "Documents and tests" |

## Asked again after these fixes

These do not count as new questions, because the causes had been fixed for exactly them.

| # | Result |
| --- | --- |
| S2 | Right on the third try. First it advised a change in a compose file that MercurivOps does not use, then it said it could not know |
| S3, S6, S8 | Right |
| Extra: "what architecture and tool you used for all deployment end to end" (chatbot) | First try wrong: a new reminder for code changes was also sent for this question, so it asked back. Then a full answer in six steps, with one wrong detail (a compose file that the project does not have). That cause is fixed; the exact question was not asked again |
| Extra, in other words: "what tools did you use to put this chatbot live, step by step" | Right, in eight steps with real times |

## The chatbot with a document, live on 2026-12-31

Version 80e0229 of `chatbot-practice`, started from the merged pull request 3. Its two test questions were asked first: 2 of 2 right.

| Question | Answer | Right? |
| --- | --- | --- |
| i lost my umbrella there last month, can i still get it? | Kept for 45 days, "I can't check the desk for you", names visitor-guide | Yes |
| what is the guest wifi called | Guest-Orange, names visitor-guide | Yes |
| do you have a restaurant inside? | Does not know | Yes |
| are you open on saturday? | No, Monday to Friday | Yes |

MLflow then held 6 answers with seconds, tokens and failures. The record was searched for words of the chats: none found.

**A bad version goes back by itself.** Pull request 4 put a wrong parking area into the guide on purpose. Started as version 2194fbb,
it failed its test question, and 80e0229 ran again: "Its answer to "Where do visitors park?" does not say "B7"."

**Traces.** MLflow's GenAI pages were empty at first, because MercurivOps sent only numbers. It now also sends one trace for each
answer with its time, tokens and whether it failed, never the words. Checked live: 8 earlier answers were sent twice and stayed 8, and
a new question arrived by itself as the ninth.

**Repair.** Pull request 5 put the right parking area back. Version 930c951 runs, 2 of 2 test questions right.

**Web link.** The owner's first two tries on iris-practice failed: "Cloudflare did not give an address". One of the two addresses of
Cloudflare's free link service (104.16.230.132) did not answer from this computer, and five throwaway tries in a row failed the same
way; later ones worked with no change. MercurivOps now tries up to six times and says that the link service did not answer.
The owner then opened the link, signed in with the code from their email and saw iris answer. Without signing in, `/`, `/health`,
`/docs`, `/metrics` and `/predict`, and a made-up sign-in cookie, showed nothing of the app. No email is in the records. After
**Close the link** the address answered 530 and iris kept running. NOT RUN: another email address typed on the sign-in page, and
the link ending by itself after its time. The security review of the link is pending.

**Test round, 2026-12-31.** Server tests of this batch: 172 passed, 1 skipped (needs live Docker); the web link's 15 passed again after
its last change. Screen tests: 63 passed, 0 failed, 44 skipped because they need a real server or a PostgreSQL test database. Real-server
workspace set: 29 of 30 passed; "reviews and approves a project chat patch" missed a 5 second wait once and passed in two later runs
alone, cause not proven. NOT RUN: the other 14 skipped screen tests (accounts, first use, documents, MAGE and P7), and the full server set.
