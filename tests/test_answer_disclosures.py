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
        "Body", intent="deployment_analysis", has_snapshot_evidence=True, has_tool_receipts=False,
        has_drafted_plan=False, documents=[Doc(path="app.py", text=APP)], partial_index=True,
    )
    for expected in ("Repository reviewed", "Coverage:** partial", "1 file(s)", "Plan:** not saved",
                     "model estimates", "Check before deploying", "Body"):
        assert expected in answer, expected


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
