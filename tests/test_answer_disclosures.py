"""R2.7 regressions: the answer must carry coverage, plan, price and exposure facts itself."""
from types import SimpleNamespace as Doc

from foundation.agent_runtime.repository_intent import annotate_planning_evidence_status, deployment_risks

APP = '''app = Flask(__name__)

@app.route("/", methods=['GET'])
@cross_origin()
def home():
    return "ok"

@app.route("/train", methods=['GET','POST'])
@cross_origin()
def train():
    return "trained"

@app.route("/admin", methods=['POST'])
@login_required
def admin():
    return "ok"

if __name__ == "__main__":
    app.run(host='0.0.0.0', port=8080, debug= True)
'''


def test_exposure_is_read_from_the_code():
    risks = " ".join(deployment_risks([Doc(path="app.py", text=APP)]))
    assert "debug=True" in risks
    assert "`/train`" in risks
    assert "`/admin`" not in risks and "`/`" not in risks


def test_partial_coverage_unsaved_plan_and_estimates_are_stated():
    answer = annotate_planning_evidence_status(
        "## Deployment plan\n1. Body\nAbout $20 a month.", intent="deployment_analysis", has_snapshot_evidence=True,
        has_tool_receipts=False, has_drafted_plan=False, documents=[Doc(path="app.py", text=APP)], partial_index=True,
    )
    for expected in ("Repository reviewed", "Coverage:** partial", "1 file(s)", "Plan:** not saved",
                     "model estimates", "Check before deploying", "Body"):
        assert expected in answer, expected


def test_a_question_about_what_was_done_gets_no_plan_price_or_deploy_warnings():
    def shown(question, answer="You used Docker.\n1. GitHub checked it."):
        return annotate_planning_evidence_status(
            answer, intent="deployment_analysis", has_snapshot_evidence=True, has_tool_receipts=True,
            has_drafted_plan=False, documents=[Doc(path="app.py", text=APP)], question=question)

    explained = shown("what architucute and tool you used for alldeployemdn end to end")
    assert explained.startswith("You used Docker.")
    assert "Repository reviewed" in shown("how do I put it live?", "## Rollout plan\n1. Merge")
    assert "Repository reviewed" in shown("is it done?", "Status: PLAN_VERIFIED")
    assert "Check before" not in shown("and is my api key safe there?")
    for asked in ("Deploy this app", "is my app safe?", "How do I deploy it, is it secure?"):
        assert "Check before deploying" in shown(asked), asked


def test_complete_index_with_saved_plan_adds_no_warnings():
    answer = annotate_planning_evidence_status(
        "Body", intent="cicd_audit", has_snapshot_evidence=True, has_tool_receipts=True, has_drafted_plan=True,
        documents=[Doc(path="README.md", text="debug=True")],
    )
    assert "Coverage" not in answer and "Check before" not in answer and "Prices" not in answer


def test_only_a_request_for_a_plan_is_offered_the_plan_tool():
    from foundation.agent_runtime.discovery import _PLAN_REQUEST

    for asked in ("Save the execution plan for approval.", "Give me a deployment plan", "draft a plan to fix CI"):
        assert _PLAN_REQUEST.search(asked), asked
    for other in ("What does dvc.yaml do?", "Explain the planning stage.", "Read the repository and list risks"):
        assert not _PLAN_REQUEST.search(other), other


def test_a_typed_plan_call_is_recognised_and_removed_from_the_reply():
    from foundation.agent_runtime.repository_intent import typed_plan_call

    reply = 'Plan:\n```json\n{"objective": "Deploy app", "steps_summary": "1. Build image. 2. Deploy it."}\n```\nDone.'
    arguments, remaining = typed_plan_call(reply)
    assert arguments == {"objective": "Deploy app", "steps_summary": "1. Build image.\n2. Deploy it.", "risk_level": "R2"}
    assert "steps_summary" not in remaining and "Saved as a draft plan" in remaining and "Done." in remaining
    assert typed_plan_call('```json\n{"name": "package"}\n```') is None
    assert typed_plan_call("no code here") is None


def test_a_typed_plan_call_becomes_a_governed_draft(tmp_path):
    from langchain_core.messages import AIMessage

    from foundation.agent_runtime.checkpointer import SqliteCheckpointSaver
    from foundation.agent_runtime.runtime import MercurivOpsAgentRuntime
    from tests.test_agent_runtime_isolation import _Model
    from tests.test_agent_stage_budget_and_resumability import _make_context

    typed = '```json\n{"objective": "Deploy app", "steps_summary": "1. Build image. 2. Deploy it."}\n```'
    runtime = MercurivOpsAgentRuntime(checkpointer=SqliteCheckpointSaver(tmp_path / "cp.sqlite3"))
    model = _Model(script=[AIMessage(content=typed, id="step-0")])
    ctx = _make_context()
    result = runtime.run_turn(question="Save the execution plan", thread_id="plan", ctx=ctx, chat_model=model)

    assert len(result.drafted_plans) == 1, (result.answer, ctx.tool_log)
    assert "steps_summary" not in result.answer


def test_an_answer_lost_at_the_limit_gets_more_room_and_an_older_answer_is_never_shown_again(tmp_path):
    from langchain_core.language_models import BaseChatModel
    from langchain_core.messages import AIMessage
    from langchain_core.outputs import ChatGeneration, ChatResult

    from foundation.agent_runtime.checkpointer import SqliteCheckpointSaver
    from foundation.agent_runtime.runtime import MercurivOpsAgentRuntime
    from tests.test_agent_stage_budget_and_resumability import _make_context

    lost, whole = {"finish_reason": "length"}, {"finish_reason": "stop"}
    cut = [{"id": "c", "name": "retrieve_repository_evidence", "args": {"query": "ap"}}]
    script, limits, efforts = [], [], []

    class Model(BaseChatModel):
        @property
        def _llm_type(self):
            return "limit"

        def bind_tools(self, tools, **kwargs):
            return self.bind(max_tokens=kwargs["max_tokens"], reasoning_effort=kwargs.get("reasoning_effort"))

        def _generate(self, messages, stop=None, run_manager=None, **kwargs):
            limits.append(kwargs["max_tokens"])
            efforts.append(kwargs["reasoning_effort"])
            return ChatResult(generations=[ChatGeneration(message=script.pop(0))])

    runtime = MercurivOpsAgentRuntime(checkpointer=SqliteCheckpointSaver(tmp_path / "cp.sqlite3"))

    def ask(*replies, provider="groq"):
        script[:] = replies
        limits.clear()
        efforts.clear()
        said = runtime.run_turn(question="What is it?", thread_id="t", ctx=_make_context(), chat_model=Model(),
                                provider=provider).answer
        assert not script
        return said, list(limits)

    assert ask(AIMessage("First", response_metadata=whole)) == ("First", [4096])
    # Seen live: all 4096 tokens went into thinking.
    assert ask(AIMessage("", response_metadata=lost), AIMessage("Second", response_metadata=whole)) == ("Second", [4096, 16384])
    assert efforts == [None, None]
    # On the user's own server the second try thinks only a little, because more room alone was used up as well.
    ask(AIMessage("", response_metadata=lost), AIMessage("Second", response_metadata=whole), provider="custom")
    assert efforts == [None, "low"]
    # A tool call that was cut off is not run.
    assert ask(AIMessage("", tool_calls=cut, response_metadata=lost), AIMessage("Third")) == ("Third", [4096, 16384])
    # A long text that was cut off is still worth reading, so it is not written again.
    assert ask(AIMessage("Long", response_metadata=lost)) == ("Long", [4096])
    said, tried = ask(AIMessage("", response_metadata=lost), AIMessage("", response_metadata=lost))
    assert "stopped before it wrote an answer" in said and "Long" not in said and tried == [4096, 16384]


def test_a_plan_for_a_worker_without_a_worker_program_is_sent_back_once():
    import json
    from types import SimpleNamespace

    from foundation.agent_runtime.tool_adapter import build_governed_tools
    from tests.test_agent_stage_budget_and_resumability import _make_context

    inside, beside = "app.py: write the summary in a background task", "Add worker.py and a Procfile with worker: python worker.py"

    def drafts(question, *plans, files=()):
        ctx = _make_context()
        ctx.turn_question, ctx.documents = question, [SimpleNamespace(path=path, text="") for path in files]
        tool = build_governed_tools(ctx)["draft_governed_plan"]
        return [json.loads(tool.invoke({"objective": "Summary", "steps_summary": plan}))["status"] for plan in plans]

    assert drafts("Add a worker that writes a daily summary", inside, inside) == ["rejected", "drafted"]
    assert drafts("Add a worker that writes a daily summary", beside) == ["drafted"]
    assert drafts("Correct the text that the worker writes", inside, files=["Procfile"]) == ["drafted"]
    assert drafts("Write a daily summary", inside) == ["drafted"]


def test_code_with_semicolons_stays_in_one_plan_step():
    """Seen live: `} catch { a; b; }` became four steps on the Activity page."""
    from foundation.agent_runtime.tool_adapter import build_governed_tools
    from tests.test_agent_stage_budget_and_resumability import _make_context

    ctx = _make_context()
    steps = "In page.html write `catch { a = 1; b = 2; }`; run the tests"
    build_governed_tools(ctx)["draft_governed_plan"].invoke({"objective": "Fix", "steps_summary": steps})
    assert [step["title"] for step in ctx.drafted_plans[0]["steps"]] == [
        "In page.html write `catch { a = 1; b = 2; }`", "run the tests"]


def test_a_plan_of_report_headings_is_rejected_and_real_tasks_keep_their_evidence():
    import json

    from foundation.agent_runtime.tool_adapter import build_governed_tools
    from tests.test_agent_stage_budget_and_resumability import _make_context

    ctx = _make_context()
    tool = build_governed_tools(ctx)["draft_governed_plan"]
    headings = "Stage A: Repository Assessment\nStage D: Cost Estimation"
    assert json.loads(tool.invoke({"objective": "Deploy", "steps_summary": headings}))["status"] == "rejected"
    assert not ctx.drafted_plans
    # Only one push-back: a model that repeats itself still gets its plan recorded.
    assert json.loads(tool.invoke({"objective": "Deploy", "steps_summary": headings}))["status"] == "drafted"
    ctx.drafted_plans.clear()
    mentions = "Document the cost estimation assumptions\nCompare trade-offs in docs/deploy.md"
    fresh = build_governed_tools(ctx)["draft_governed_plan"]
    assert json.loads(fresh.invoke({"objective": "Deploy", "steps_summary": mentions}))["status"] == "drafted"
    ctx.drafted_plans.clear()

    analysis = "Review repository findings\nCompare deployment options\nSubmit the plan for approval"
    again = build_governed_tools(ctx)["draft_governed_plan"]
    assert json.loads(again.invoke({"objective": "Deploy", "steps_summary": analysis}))["status"] == "rejected"

    known = ctx.documents[0].path
    drafted = json.loads(tool.invoke({
        "objective": "Deploy", "steps_summary": "Set debug=False in app.py\nBuild the image from Dockerfile",
        "acceptance_criteria": ["GET / returns 200"], "source_files": [known, "made/up.py"],
    }))
    assert drafted["status"] == "drafted"
    plan = ctx.drafted_plans[0]
    assert plan["source_references"] == [known] and plan["acceptance_criteria"] == ["GET / returns 200"]
    assert "unknowns" not in plan


def test_a_second_draft_in_a_turn_is_not_shown_even_when_reworded():
    import json

    from foundation.agent_runtime.tool_adapter import build_governed_tools
    from tests.test_agent_stage_budget_and_resumability import _make_context

    ctx = _make_context()
    tool = build_governed_tools(ctx)["draft_governed_plan"]
    asked = {"objective": "Deploy", "steps_summary": "Set debug=False in app.py"}
    first = json.loads(tool.invoke(asked))
    again = json.loads(tool.invoke({"objective": "Deploy app", "steps_summary": "Turn debug off in app.py"}))
    assert again["status"] == "already_drafted" and again["digest"] == first["digest"]
    assert len(ctx.drafted_plans) == 1
