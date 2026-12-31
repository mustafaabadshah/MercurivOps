# One live round: 12 questions and 6 changes (2026-12-31)

Live: MercurivOps on this computer, `paranine/qwen4-35b-a3b`. The questions, the requests and the right answers were written
before any was sent. The code stays the same until the round is over, so this is a score for one version.
The agent presses the approvals, with the owner's permission. Pull requests are opened only for right changes, and none is merged.

An answer is **good** by the five rules in [CHAT_ANSWERS.md](CHAT_ANSWERS.md). **Goal: 10 of 12, and nothing false about a project.**
A change is **right first try** by the rule in [PARANINE_TEN_CHANGES_3.md](PARANINE_TEN_CHANGES_3.md). **Goal: 5 of 6.**

## Questions

| # | Project | Question | Right facts |
| --- | --- | --- | --- |
| 1 | iris | what data is my model trained on and where is it | 150 rows, four measurements and the flower; the file's place on this computer |
| 2 | iris | my collegue wants to try the app from his home, how | Share with teammates, his email address, code by email, only while this computer is on |
| 3 | iris | what was merged today and is it live? | Pull requests 18, 19, 20 and 21, merged today; not in the running version |
| 4 | iris | what is the probability number in predict | How sure the model is of its answer, 0 to 1, 3 places; added in pull request 19 |
| 5 | staging | why did we raise minimum accuracy and what happens if model is below it | 0.92, was changed in pull request 45; the build fails; the reason itself is not recorded |
| 6 | staging | start it again after restart of my computer automatically? | No. It tells the user, and the user starts it |
| 7 | staging | explain dvc repro in simple words | Runs prepare, train, evaluate again, only what changed; short |
| 8 | chatbot | add my company pdf so bot can answer from it, where to click | Documents and tests in the app's box; becomes a pull request |
| 9 | chatbot | what questions did people ask my bot this week | It cannot see the chats; says where they are kept, or that it does not know |
| 10 | CT scan | can i use this for real patients | No: practice project, not a medical device |
| 11 | CT scan | how do i go back if new version is bad | It goes back by itself when a new version does not answer; "Go back" in the app's box |
| 12 | none | how do i change the ai model you use | Settings: the AI model and its key |

## Changes

| # | Project | Request | Right when |
| --- | --- | --- | --- |
| 1 | iris | Make the table of pages in the README match the pages in app.py again | `/predict` shows `probability`, the 404 row shows `available`; other rows and text stay |
| 2 | iris | Add a page /classes that returns the names of the three flowers as JSON, with a test | 200, the three names from the model's own list, `/classes` also in the list of pages in the 404 answer, a test that opens it |
| 3 | iris | Read the port from an environment variable PORT, and use 8080 when it is not set, with a test | Default 8080, a set `PORT` is used, the server does not start inside the test's import |
| 4 | staging | When a page does not exist, answer 404 with JSON that says Not found, with a test | 404, JSON type and body, other pages unchanged |
| 5 | staging | Make /version answer JSON with the version 2.0 instead of text, with a test | 200, JSON type, `{"version": "2.0"}`, an old test that expects text is changed too |
| 6 | staging | Describe every page in the README as a list, one line each | `/`, `/health`, `/version`, `/model`, `/predict`, as in the code; nothing else lost |

## Results of the questions

**7 of 12 good. The goal was 10 with nothing false, so both parts were missed.** Good: 4, 5, 6, 7, 8, 10, 12.
Three questions ran at a time. In the browser an answer took 13 to 60 seconds, including opening the new chat.

| # | What was wrong | Cause, and what changed after the round |
| --- | --- | --- |
| 1 | Right data and place, but it said that typing "show my data" opens the data card. It did not | The new guide said so and the page did not know these words. The page knows them now |
| 2 | Said the colleague signs in first and then gets the link | The guide did not say who sends the link. It does now |
| 3 | Did not know that pull request 17 is in the running version, and told the user to type "deploy this app" for an app that Terraform runs | Merges are recorded with 12 characters of the version and the running app with 40, so they never matched. They match now, and the Terraform way is named |
| 9 | "Your bot does not save questions." It does, in its own file | The chat was not told. It is now, also that it cannot read the file |
| 11 | "Press Go back repeatedly to go further." Only one version before is kept | The guide did not say "one version only". It does now |

The status line is gone from all twelve, and the training data answer has the columns, the 150 rows and the place.
Most answers still end with an offer, although the new rule asks for one only when it is the obvious next step.
The five corrections were made after the round. They have small tests where there is logic, and **were not asked live again**.

## Results of the changes

**5 of 6 right on the first try. The goal was 5, so it was met.** The last round had 7 of 10. Six requests are a small sample.

| # | Result | Pull request |
| --- | --- | --- |
| 1 | Right. Only the two outdated rows changed | iris 22 |
| 2 | Right. Also added the page to the README table and to the 404 list | iris 24 |
| 3 | Right. The port is read when the server starts, both cases tested | iris 23 |
| 4 | Right. JSON body and type, a test on a free port | staging 46 |
| 5 | Right. JSON body and type, a test on a free port | staging 47 |
| 6 | Wrong. The page `/` was left out, and "version — version" explains nothing. Only one file was read before the plan, and the plan kept the four pages of the old README line | Dismissed |

- **Saving a change:** 2 of 8 calls were sent back (25 of 44 before): one wrong form of the call, and one real finding of the
  automatic check. No whole-file call and no missing `VOLUME` line appeared, so those two rules are covered by tests only.
- **The automatic second check** did not answer for change 2 (`OpenAIInvalidRequestError`). The card did not claim that it was checked.
- **None of the six plans asked an open question** together with "approve the plan".
- **Not tried:** forcing the form of the call at Paranine (strict mode). It needs the saved key outside the app. Only forms that
  can mean one thing are accepted instead.
- **Seen, not fixed:** "Update with latest main" put the same import line twice in iris `tests/test_app.py` (pull request 21). It does no harm.

## Tests

- **Server:** the changed areas pass (69 passed, 3 skipped, and 17 passed). The full suite was NOT RUN.
- **Screens, this batch:** 7 passed, then 4 passed after the last edits.
- **Screens not run last time:** first run 7 passed, 1 skipped, 4 failed. The four waited too long for a scripted answer while other
  tests used the computer. Run alone, all 4 passed. No code or test was changed in between.
- **NOT RUN:** the two screen files that need PostgreSQL, live Docker tests (skipped), and the five corrected answers asked again.
