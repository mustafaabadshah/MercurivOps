# Start guide for a teammate

You install your own MercurivOps on your own Windows computer, with your own GitHub account and your own AI model key.
It is made for one person per computer: do not share a sign-in, and do not open it to the network.

## 1. Install (once)

You need [Docker Desktop](https://www.docker.com/products/docker-desktop/), [Node 20 or newer](https://nodejs.org) and
[Python 3.12](https://www.python.org/downloads/). Open PowerShell in the folder where you copied the project:

```powershell
py -3.12 -m venv .venv-agent
.\.venv-agent\Scripts\python.exe -m pip install -r requirements-api.txt -r requirements-agent.txt
npm ci --prefix apps/web
Copy-Item .env.example .env
```

The person who gave you the project tells you what to put in `.env`. Never send that file to anyone.

## 2. Start

Start Docker Desktop, then double-click `Start MercurivOps.cmd`. The first start takes a few minutes. The page is
<http://127.0.0.1:3000>. Make an account there; it stays on your computer.

## 3. Connect (once)

1. **AI model:** Settings → Model providers. Choose a provider, or "Custom server", and type your key there.
2. **GitHub:** Connectors → GitHub. Sign in and allow only the repositories you want to use.
3. **Project:** make a project and choose its repository.

## 4. Your first change

Choose the project in a new chat and write one sentence, for example:

> Add a /version page that returns 1, then merge and run it

| What you see | What you do |
| --- | --- |
| A plan | Read it, then approve it |
| Proposed file changes, and "Tests: passed" | Read the lines, then press **Approve & open pull request** |
| "Checks passed" | Press **Merge pull request** |
| Your merged version | Press **Approve & run**, then **Open the app** |

**Auto-approve** can press these for you in one chat. It never merges and never types a key.

## 5. Your first chatbot

1. Make a new GitHub repository with only a README, and allow MercurivOps to use it.
2. Make a project for it, open a new chat and write: *Deploy a chatbot that answers questions about my company*.
3. Follow the six steps. In **Type its keys**, press **Use my saved key** to use the key MercurivOps already has, or type
   another one.
4. Tell it facts later in chat, for example: *Add to facts.md that we open at 9*.

**Never type a key or password in a chat.** Keys go only into "Settings and keys", where they are stored encrypted and
are not shown again.

## When something is wrong

| You see | Do this |
| --- | --- |
| "Docker is not available" | Start Docker Desktop and wait a minute |
| "Your code asks for …" or "This app asks for …" | Open **Settings and keys** and type it |
| "The AI model did not answer" | Check the key and the model name. A changed key works after you run the app again |
| "Tests: not run" | Read the reason beside it. GitHub still checks the pull request |
| Anything else | Open **Status**: it checks every tool and shows what happened |

**Stop on an app** removes the running container. What a chatbot remembers stays in a Docker volume named
`mercurivops-app-…-data` until you delete that volume in Docker Desktop.

More: [local use, backups and logs](LOCAL_USE.md).
