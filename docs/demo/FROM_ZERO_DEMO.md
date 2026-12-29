# Demo from zero: one prompt to a running app

Practised on `iris-practice` on the day of the demo. Use `iris-demo` in front of the team.

The merge popup and deploy-from-chat were added after the first practice and tried on `iris-practice`.

Practice times: request sent 12:34, GitHub checks passed 12:40, app running 12:43. Allow 10 to 15 minutes, because the free model is sometimes slow.

## Before the demo

- Open the FreeLLMAPI desktop app and Docker Desktop.
- Open MercurivOps at http://127.0.0.1:3000 and sign in.
- Sign in to GitHub in the same browser.
- Do not connect `iris-demo` yet, if you want to show connecting.

## Steps

1. **Connectors** → **Connected** → "Your repositories" → **Connect** on `iris-demo`.
2. **Ask for a change** on `iris-demo`.
3. Type:

   ```text
   what is this project? tell me in simple words
   ```

4. Type:

   ```text
   Get this project ready and run it. Add a Dockerfile (port 8080, normal user, not root), a test in tests/test_model.py that the model is at least 90% accurate, and a GitHub workflow that on every push runs python -m pytest, builds the image and checks /health. Save it as one plan so I get the approve button.
   ```

5. Press **Approve & start**. Wait until three files appear: `Dockerfile`, `tests/test_model.py`, `.github/workflows/ci.yml`.
6. While people read them, type:

   ```text
   why did you run it as a normal user and not root? explain simply, don't change anything
   ```

7. Press **Approve & open pull request**.
8. Press **Check test results**. If they are still running, press it again after a minute.
9. Press **Merge pull request**. A popup shows the commit, files and check results. Press **Merge**.
10. A box **Next: run it** appears in the chat. Press **Approve & run**. The first build can take 3 minutes or more.
11. When it says it answers its health check, press **Open the app** and add `/predict?features=5.1,3.5,1.4,0.2` to the address. It answers `setosa`.

To run it again later, type `deploy this app in docker on this computer and give me the links`.

## If something goes wrong

| What you see | What to do |
|---|---|
| A plan in text but no **Approve & start** | Type: `save it as a plan so i get the approve button` |
| Fewer than three files | Type: `send all three files together` |
| You want to change the plan | Before approving, type what to change and end with `save it as a plan so i get the approve button` |
| A long wait or an error | Check that FreeLLMAPI is open, then send the message again |
| The workflow has a `- name:` line with no `uses:` or `run:` under it | Type: `the Set up Python step has no action, join it with the uses line and send all three files again` |
| No time left | Show the finished pipeline in [TEAM_DEMO.md](TEAM_DEMO.md) |

## Say this honestly

- "Deploy" means running in Docker on this computer, not on a public server.
- A person approves every change, and a person merges.
- Grafana and Prometheus links appear only while they are running. Terraform cannot be run from the chat.
- The deploy box in the chat is gone after a page reload; send the message again.
- MLflow was not practised with this new project. Show it with the finished pipeline.
- The model can make mistakes. In practice it once proposed a test that would have failed, and once left a file out. Read the files before approving.
