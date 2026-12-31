# Later plan: AI agents, own models, going online and the harness

| | |
|---|---|
| Status | **Stages 1 and 2 have a first version, built 2026-12-31** (see below). The rest is proposed. Architecture and security review pending. |
| Based on | Source at commit `ddbe1a5` plus the uncommitted work of that day, and the official pages linked below. No tests or live runs were made for this plan. |
| Comes after | [Chat plan](CHAT_END_TO_END_PLAN.md) and [tools plan](TOOLS_PLAN.md) |
| Fits under | [Overall plan](OVERALL_PLAN.md), [ADR-030 v4.1](../architecture/adr/ADR-030-v4-1-agent-native-product-consolidation.md) |

## The goal

MercurivOps deploys three kinds of thing from one prompt, with approval and proof:

| Kind | Example prompt | State |
|---|---|---|
| Apps and machine learning models | "Track my data, train, run it with Terraform and watch it" | Works on this computer |
| AI agents and chatbots | "Deploy my LangGraph agent, keep my key safe and watch its cost" | This plan, stages 1 to 3 |
| Your own language model | "Run this model with vLLM and connect my chatbot to it" | This plan, stage 6 |

The rule does not change: the model proposes, code decides, a person approves, a fixed worker acts, and a separate
check proves the result.

## What was built first (2026-12-31)

The owner chose: finish stage 0, then stages 1 and 2, then stage 4 (AWS). The CT scan project is only for practice.

| Stage | Built | Different from the text below |
|---|---|---|
| 0 | The project's own tests run on a change before its pull request opens | |
| 1 | "Settings and keys": typed once, encrypted, given to the app only when it starts, hidden in its log | Only for apps started with the Run button on this computer. Terraform, Kubernetes and an online server refuse an app with keys |
| 2 | A new LangGraph chatbot from one sentence, from fixed files | Chats are kept in one SQLite file on a saved volume, not Postgres, because this computer has little memory. An existing agent is not recognised yet, and there are no test questions |

What was checked, and what was not: [chat plan](CHAT_END_TO_END_PLAN.md).

## Order

| Stage | Result | Needs from the owner |
|---|---|---|
| 0. Finish today's product | Code changes are right 9 of 10 times on the first try; 2 or 3 teammates use it | Teammates, and approvals |
| 1. Secret settings for apps | An app can use a key without anyone seeing it | A test key with a small spending limit |
| 2. First agent | One LangGraph agent runs from one prompt and remembers chats | A LangGraph test project |
| 3. Agent quality and cost | Bad versions are blocked; cost and errors are visible | A Langfuse account, if wanted |
| 4. Online | An app or agent has a public address | An AWS account and a budget |
| 5. Harness | MercurivOps works out the next steps by itself | Review of the harness design |
| 6. Own language models | vLLM on a rented GPU server | A GPU budget |
| 7. More tools | Only what a real user asks for | |

The order is a proposal. Stage 1 comes first because agents, online apps and many ordinary apps all need it. Only one
stage is built at a time.

## Stage 0: finish today's product

Last measured: 8 of 10 real changes right on the first try with the connected Paranine model, and all 10 after one
correction each ([record](../evaluations/PARANINE_TEN_CHANGES.md)).

**Done when** a new set of ten real changes gives at least 9 right on the first try, and teammates finish the journey
without help.

## Stage 1: secret settings for apps

Today an app gets no settings or secrets at all (`foundation/execution/local_app.py`). This is the biggest gap.

1. A "Settings and keys" screen for each project. The user types a name and a value there, never in chat.
2. Values are stored encrypted, using the encryption MercurivOps already has. They are never shown again.
3. The model sees only the names, for example "OPENAI_API_KEY is set".
4. The app gets its values when it starts. They are not put in the image, repository, Terraform state or records.
5. App logs are cleaned of these exact values before anyone, or the model, sees them.
6. If the code needs a key that is missing, MercurivOps asks for it by name before running.
7. A changed or removed key takes effect at the next run, and the screen says so.

**Known limit to design for:** a value given to a container as an environment setting can be read by anyone who controls
Docker on that computer. The review must decide between this and a mounted secret file.

**Done when** a chatbot answers using a real key, and a search of the chat, repository, image, logs, database, Terraform
state and model requests does not find the key.

## Stage 2: first agent

An agent is still an app in a container. GitHub, checks, Docker, Terraform and Grafana stay the same. MercurivOps adds
what is around the agent, and does not need a separate tool for each framework.

1. **Recognise it.** Read the dependency files and find the framework, the entry point and the keys it needs.
2. **Prepare it.** One pull request with a `Dockerfile`, a `/health` page, a `/chat` page and a few test questions.
3. **One shared shape.** Every framework gets the same `/chat` request and answer, so checks and monitoring work for all.
4. **Memory.** Postgres in a second container with a saved volume, and pgvector if the agent searches documents. Redis is
   added only when an agent needs it.
5. **More than one container.** Fixed templates for "agent" and "agent with Postgres". The model does not write them.
6. **Memory size.** The present limit is 768 MB per app. The size becomes a choice with a safe maximum, checked against
   free memory first.
7. **Real check.** After start, ask a real question and check the answer, not only `/health`.
8. **Going back** returns the old version and keeps the chats. A change to the database shape is shown before approval.

**Done when**, from one prompt, a LangGraph agent runs, answers, and still remembers a chat after an update and after
going back.

### Frameworks

LangGraph is first, because MercurivOps itself is built with it. Each next one is added only after it passes the same
tests.

| Order | Framework | How | Watch out for |
|---|---|---|---|
| 1 | LangGraph, LangChain | A small web app around the agent | The official [standalone server](https://docs.langchain.com/langgraph-platform/deploy-standalone-server) also needs Postgres, Redis and a licence for production. Not used at first |
| 2 | Google ADK | It has its own [web server and Docker command](https://adk.dev/api-reference/cli/) | That server has no login. It must not be public without one |
| 3 | LlamaIndex | `llamactl` can [export container files](https://developers.llamaindex.ai/python/llamaagents/llamactl/getting-started/index.md) | Its older deploy tool is being replaced. Check again before building |
| 4 | Microsoft Agent Framework | Same shape as the others | |
| Existing projects only | AutoGen | Run it, and suggest [moving to Agent Framework](https://learn.microsoft.com/en-us/agent-framework/migration-guide/from-autogen/) | It gets [no new features](https://github.com/microsoft/autogen) |

LangSmith and Langfuse do not build agents. They watch them, and belong to stage 3.

## Stage 3: agent quality, cost and safety

An agent can be running and still give bad answers.

| Need | What is built |
|---|---|
| Quality | Test questions with expected results, kept in the repository and run before merge and after start. Fixed checks first; a model as judge only as extra information |
| Tracing | Each step, tool call, token count and error. OpenTelemetry where the framework supports it, so the tracing tool can change later |
| Tracing tool | **Langfuse** first, LangSmith only if a user already has it. Hosting Langfuse needs about [4 cores and 16 GB of memory](https://langfuse.com/self-hosting/deployment/docker-compose), so its cloud version is used first |
| Cost | Tokens and estimated cost per version in Grafana, and a Slack alert at a limit |
| Limits | Most steps, time and spending per request. At the limit the agent stops and says why |
| Risky actions | A deployed agent's sending, deleting or paying waits for a person |
| Several agents | First inside one container, then in separate containers with a queue |

**Private data:** the cloud version of a tracing tool receives prompts and answers. It is off until the user agrees for
that project, and the screen says what is sent and to whom.

**Done when** a deliberately bad version is blocked by its test questions, a runaway agent is stopped by its limit, and
the cost of one conversation can be seen.

## Stage 4: online

1. Finish the AWS path that exists in `foundation/execution/app_server.py`. It has never run on a real account.
2. A web address, HTTPS, and a login in front of any agent. No agent is public without one.
3. Keys from stage 1 are held by the cloud's own secret store.
4. The cost is shown before creating anything, there is a spending limit, and one action removes everything.

**Done when** one app and one agent are online, checked from outside, updated, taken back a version, and fully removed.

## Stage 5: harness

The design is in [Goal harness](../architecture/GOAL_HARNESS_DESIGN.md). The user gives a goal, and MercurivOps finds the
steps, missing tools and facts, asks for approval, does one step, checks it and continues.

It stays inside MercurivOps. It is not a second project. It comes after agents so that "deploy an agent", "set a key" and
"run test questions" are already proven actions it can use. The design is older than Slack, Terraform, DVC, Kubernetes,
merge from chat, saved goals and Auto-approve, so it is updated before work starts.

**Done when** its own ten test goals pass.

## Stage 6: own language models

| Use | Tool | Where |
|---|---|---|
| Learning, very small models | llama.cpp or Ollama | This computer, slowly |
| Real use | [vLLM](https://docs.vllm.ai/en/latest/getting_started/installation/) | A rented GPU server |
| Later, only if a user needs it | [SGLang](https://docs.sglang.io/docs/get-started/install) | A rented GPU server |

This computer has 7.6 GB of memory and no NVIDIA card, so vLLM and SGLang are not run here.

1. **First, only connect.** MercurivOps can already connect to an OpenAI-compatible server. Test that with a real vLLM
   server and record the result. It has not been tested with vLLM or SGLang.
2. **Then deploy one.** A fixed template with model name, exact version, licence, GPU size and hourly cost shown before
   approval.
3. **Watch it.** Speed, waiting requests, tokens and GPU memory in Grafana.
4. **Stop paying.** Stop it when it is idle or at a spending limit.

**Done when** a chatbot from stage 2 uses a model deployed by MercurivOps, and the server is removed with no cost left
running.

## Stage 7: more tools

A tool is added only when a real user needs it, and counts as working only after a live test.

| Tools | State | Add when |
|---|---|---|
| Kubernetes, Helm | Built; no recorded live run found | More memory, or a customer with a cluster |
| MCP plugins, Notion, Google Drive | Partly built; not proven live | An agent or a user needs one. Each plugin gets a safety review |
| GitLab, Azure DevOps, Jenkins, Azure Pipelines | Local tests only | A user keeps code there |
| Mage, Ansible | Local tests only | A user needs data pipelines or server setup |
| Azure, Google Cloud | Local tests only | AWS works fully first |
| Evidently | Not built | A model runs long enough for its data to change |
| PagerDuty | Not built | A team has people on call |
| KServe, SageMaker | Not built | Many models at large scale |

## Rules for every stage

- GitHub goes through Open Connector only.
- Keys are typed on a MercurivOps screen, never in chat.
- Auto-approve never adds a key, sends data to a new outside service, spends money or puts something online. Each of
  these needs a person's click.
- What a deployed agent says, and what its documents contain, is data. It is never an instruction to MercurivOps.
- A step is done only after a separate check. "Not run" is never written as "passed".
- Test what changed while building, then one full run at the end of a stage.

## Main risks

| Risk | What we do |
|---|---|
| Too many tools, none finished | One stage at a time, each with its own "done when" |
| A leaked key | Stage 1 comes before any agent, and gets a security review |
| Surprise costs | Limits come with the first paid action, not later |
| 7.6 GB of memory | One heavy thing at a time. Langfuse and vLLM are not hosted here |
| Frameworks change quickly | One shared `/chat` shape; check official pages again before each one |
| An agent tricked by a web page or document | Few tools, limits, and a person for risky actions |

## Decisions for the owner

1. ~~Is this order right, mainly agents before AWS and the harness?~~ Answered 2026-12-31: agents, then AWS.
2. May Langfuse Cloud receive prompts and answers from a test agent?
3. The monthly budget for AWS and later for a GPU server.

None of these is needed before stage 1.
