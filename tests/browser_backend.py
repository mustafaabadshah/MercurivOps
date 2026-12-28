"""Loopback-only FastAPI fixture for backend-integrated Playwright runs."""

import hashlib
import hmac
import json
import os
import re
import time
import traceback
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs

import httpx
import uvicorn
from cryptography.fernet import Fernet
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from sqlalchemy import update
from test_m31_deep_agents import ScriptedToolChatModel

from foundation import github, models
from foundation.v3 import (
    StatefulAnsibleHarness,
    StatefulAzureDevOpsHttpHarness,
    StatefulContainerHarness,
    StatefulGitHubHarness,
    StatefulGitLabHttpHarness,
    StatefulIacHarness,
    StatefulJenkinsHttpHarness,
    StatefulSshHarness,
    StatefulToolInstallHarness,
    mcp_manifest_connector,
)
from foundation.v3.project_context import ProjectContext, ProjectSource, RepositoryRevision

repository = {"github_id": 401, "installation_id": 17, "name": "fixture/project"}


def fixture_api(path, *_args):
    if path == "/user":
        return {"id": 101, "login": "local-browser-fixture"}
    raise AssertionError("Unexpected GitHub fixture route")


def fixture_grants(path, _token, _key):
    if path == "/user/installations/17/repositories":
        return iter(({"id": 401},))
    raise AssertionError("Unexpected GitHub fixture grant")


def fixture_snapshot(installation_id, github_id, _cached):
    assert (installation_id, github_id) == (17, 401)
    return "fixture/project", "a" * 40, [
        ("README.md", "fixture-blob", "Fixture project"),
        (".github/workflows/ci.yml", "fixture-ci", "name: CI\non: [push]\njobs:\n  test:\n    runs-on: ubuntu-latest\n    steps:\n      - run: pytest -q\n"),
    ], False


def scripted_reply(*_args, **_kwargs):
    yield "Backend-integrated fixture "
    yield "reply."


class BrowserEngineeringModel(ScriptedToolChatModel):
    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        if "task" in self.bound_tool_names:
            for message in reversed(messages):
                if isinstance(message, HumanMessage):
                    if any(said in str(message.content) for said in
                           ("Hello from the browser", "Explain how to investigate a failing CI pipeline.")):
                        return ChatResult(generations=[ChatGeneration(
                            message=AIMessage(content="Backend-integrated fixture reply."))])
                    if "Prepare deallocation of my fixture Azure VM" in str(message.content):
                        return run_browser_azure_deallocation_script(messages)
                    if "Prepare a graceful stop of my fixture GCP instance" in str(message.content):
                        return run_browser_gcp_stop_script(messages)
                    if "Prepare a rolling restart of my fixture Kubernetes Deployment" in str(message.content):
                        return run_browser_kube_restart_script(messages)
                    if "Prepare a deployment of my reference application" in str(message.content):
                        return run_browser_local_deploy_script(messages)
                    if "Prepare a graceful stop of my fixture EC2 instance" in str(message.content):
                        return run_browser_aws_stop_script(messages)
                    if "Inspect my fixture EC2 instance" in str(message.content):
                        return run_browser_aws_script(messages)
                    if "M41 reviewed MCP manifest" in str(message.content):
                        return run_browser_mcp_script(messages)
                    if "Inspect and prepare a Mage run" in str(message.content):
                        return run_browser_mage_script(messages)
                    if "List my connected GitLab projects" in str(message.content):
                        return run_browser_account_script(messages)
                    if "Investigate why my latest GitHub CI run failed" in str(message.content) and (
                        "invoke_managed_tool" in self.bound_tool_names or "discover_agent_tools" in self.bound_tool_names
                    ):
                        return run_browser_managed_github_script(messages, self.bound_tool_names)
                    fixture = re.search(r"M407 fixture ([a-f0-9]{32}) ([a-f0-9]{32}) ([a-f0-9]{32})", str(message.content))
                    if fixture:
                        return run_browser_patch_script(messages, *fixture.groups())
        outputs = {item.tool_call_id: json.loads(item.content) for item in messages
                   if isinstance(item, ToolMessage) and item.tool_call_id.startswith("browser-call-")}
        if len(outputs) < len(self.script):
            return super()._generate(messages, stop=stop, run_manager=run_manager, **kwargs)

        discovery, inventory, knowledge, pipeline = [outputs[f"browser-call-{i}"] for i in range(len(self.script))]
        sections = ["## CI/CD review"]
        capabilities = [item["capability_id"] for item in discovery["capabilities"]]
        sections.append("Available capabilities: " + ", ".join(f"`{name}`" for name in capabilities) + ".")
        if inventory["status"] == "ok":
            snapshot = inventory["result"]
            workflows = [path for path in snapshot["paths"] if path.startswith(".github/workflows/")]
            sections.append(f"Indexed revision `{snapshot['commit'][:8]}`. Workflow: `{', '.join(workflows)}`.")
        if knowledge["status"] == "ok" and knowledge["result"]["matches"]:
            match = knowledge["result"]["matches"][0]
            sections.append(f"[Stored Kubernetes reference]({match['source_url']}) · {match['freshness_status']}.")
        table = ["| Pipeline | Illustrative monthly cost | Unpriced items |", "| --- | --- | --- |"]
        for item in pipeline["top_candidates"]:
            table.append(f"| {item['rationale']} | {item['monthly_estimate']} | {', '.join(item['unknown_costs'])} |")
        sections.append("\n".join(table))
        return ChatResult(generations=[ChatGeneration(message=AIMessage(content="\n\n".join(sections)))])


def run_browser_managed_github_script(messages, bound_tool_names=()):
    results = {item.tool_call_id: json.loads(item.content) for item in messages
               if isinstance(item, ToolMessage) and item.tool_call_id.startswith("managed-gh-")}
    if "invoke_managed_tool" not in bound_tool_names:
        return ChatResult(generations=[ChatGeneration(message=AIMessage(content="", tool_calls=[{
            "id": "managed-gh-prog",
            "name": "discover_agent_tools",
            "args": {"query": "github managed", "names": ["discover_capabilities", "invoke_managed_tool"]},
        }]))])
    if "managed-gh-jobs" in results:
        jobs = (results["managed-gh-jobs"].get("data") or {}).get("jobs") or []
        failed = next((j for j in jobs if j.get("conclusion") == "failure"), jobs[0] if jobs else {})
        reply = AIMessage(
            content=f"CI Investigation for fixture/repository (run 842): job '{failed.get('name', 'pytest')}' failed."
        )
    elif "managed-gh-runs" in results:
        runs_res = results["managed-gh-runs"]
        if runs_res.get("status") in {"cancelled", "denied"}:
            reply = AIMessage(content=f"GitHub investigation stopped: {runs_res.get('reason', 'denied')}.")
        else:
            runs = (runs_res.get("data") or {}).get("workflow_runs") or []
            run_id = runs[0]["id"] if runs else 842
            reply = AIMessage(content="", tool_calls=[{
                "id": "managed-gh-jobs",
                "name": "invoke_managed_tool",
                "args": {
                    "toolkit": "github",
                    "tool_slug": "GITHUB_LIST_JOBS_FOR_A_WORKFLOW_RUN",
                    "arguments": {"owner": "fixture", "repo": "repository", "run_id": run_id},
                },
            }])
    elif "managed-gh-discover" in results:
        reply = AIMessage(content="", tool_calls=[{
            "id": "managed-gh-runs",
            "name": "invoke_managed_tool",
            "args": {
                "toolkit": "github",
                "tool_slug": "GITHUB_LIST_WORKFLOW_RUNS_FOR_A_REPOSITORY",
                "arguments": {"owner": "fixture", "repo": "repository"},
            },
        }])
    else:
        reply = AIMessage(content="", tool_calls=[{
            "id": "managed-gh-discover",
            "name": "discover_capabilities",
            "args": {"technology": "github"},
        }])
    return ChatResult(generations=[ChatGeneration(message=reply)])


def run_browser_account_script(messages):
    results = {item.tool_call_id: json.loads(item.content) for item in messages
               if isinstance(item, ToolMessage) and item.tool_call_id.startswith("gitlab-account-")}
    if "gitlab-account-read" in results:
        projects = results["gitlab-account-read"].get("result", {}).get("projects", [])
        reply = AIMessage(content="GitLab projects: " + ", ".join(item["name"] for item in projects))
    else:
        reply = AIMessage(content="", tool_calls=[{"id": "gitlab-account-read", "name": "invoke_connector_read", "args": {
            "capability_id": "gitlab.account.projects.list", "schema_version": 1, "arguments": {}}}])
    return ChatResult(generations=[ChatGeneration(message=reply)])


def account_provider_fixture(request):
    if request.url.host == "github.com":
        assert request.url.path == "/login/oauth/access_token" and request.method == "POST"
        assert b"code_verifier=" in request.content
        second = parse_qs(request.content.decode()).get("code") == ["controlled-github-second-account"]
        return httpx.Response(200, json={"access_token": "browser-github-controlled" + ("-second" if second else ""), "token_type": "bearer",
            "refresh_token": "browser-github-refresh", "expires_in": 3600})
    if request.url.host == "api.github.com":
        assert request.url.path == "/user"
        assert request.headers["Authorization"] in {"Bearer browser-github-controlled", "Bearer browser-github-controlled-second"}
        second = request.headers["Authorization"].endswith("-second")
        return httpx.Response(200, json={"id": 102 if second else 101,
            "login": "github-secondary-engineer" if second else "github-fixture-engineer"})
    assert request.url.host == "gitlab.com"
    if request.url.path == "/oauth/token":
        assert request.method == "POST" and b"code_verifier=" in request.content
        return httpx.Response(200, json={"access_token": "browser-controlled-account", "token_type": "bearer",
                                          "scope": "read_api", "expires_in": 3600})
    assert request.headers["Authorization"] == "Bearer browser-controlled-account"
    if request.url.path == "/api/v4/user":
        return httpx.Response(200, json={"id": 914, "username": "fixture-engineer"})
    assert request.url.path == "/api/v4/projects" and request.url.params["membership"] == "true"
    return httpx.Response(200, json=[{"id": 715, "path_with_namespace": "delivery/example-api"}])


def run_browser_azure_deallocation_script(messages):
    from test_m58_azure_cloud import VM

    results = {item.tool_call_id: json.loads(item.content) for item in messages
               if isinstance(item, ToolMessage) and item.tool_call_id.startswith("azure-deallocate-")}
    if "azure-deallocate-propose" in results:
        reply = AIMessage(content="The proposal awaits approval." if results["azure-deallocate-propose"].get("status") == "PENDING"
                          else "The Azure deallocation proposal was unavailable.")
    elif "azure-deallocate-discover" in results:
        offers = results["azure-deallocate-discover"]["capabilities"]
        offer = next((item for item in offers if item["capability_id"] == "azure.arm.vm.deallocate.prepare"), None)
        reply = AIMessage(content="", tool_calls=[{
            "name": "propose_connector_mutation", "id": "azure-deallocate-propose", "args": {
                "capability_id": offer["capability_id"], "instance_id": offer["instance_id"],
                "arguments": {"resource_id": VM, "maximum_incremental_usd": "0.15", "horizon_hours": 2},
            },
        }]) if offer else AIMessage(content="No reviewed Azure deallocation capability is available.")
    else:
        reply = AIMessage(content="", tool_calls=[{
            "name": "discover_connector_reads", "id": "azure-deallocate-discover", "args": {"connector_id": "azure_cloud"},
        }])
    return ChatResult(generations=[ChatGeneration(message=reply)])


def run_browser_gcp_stop_script(messages):
    from test_m59_gcp import INSTANCE_PATH

    results = {item.tool_call_id: json.loads(item.content) for item in messages
               if isinstance(item, ToolMessage) and item.tool_call_id.startswith("gcp-stop-")}
    if "gcp-stop-propose" in results:
        reply = AIMessage(content="The proposal awaits approval." if results["gcp-stop-propose"].get("status") == "PENDING"
                          else "The GCP stop proposal was unavailable.")
    elif "gcp-stop-discover" in results:
        offers = results["gcp-stop-discover"]["capabilities"]
        offer = next((item for item in offers if item["capability_id"] == "gcp.compute.instance.stop.prepare"), None)
        reply = AIMessage(content="", tool_calls=[{
            "name": "propose_connector_mutation", "id": "gcp-stop-propose", "args": {
                "capability_id": offer["capability_id"], "instance_id": offer["instance_id"],
                "arguments": {"resource_path": INSTANCE_PATH, "maximum_incremental_usd": "0.15", "horizon_hours": 2},
            },
        }]) if offer else AIMessage(content="No reviewed GCP stop capability is available.")
    else:
        reply = AIMessage(content="", tool_calls=[{
            "name": "discover_connector_reads", "id": "gcp-stop-discover", "args": {"connector_id": "gcp"},
        }])
    return ChatResult(generations=[ChatGeneration(message=reply)])


def run_browser_kube_restart_script(messages):
    from test_m60_kubernetes import DEPLOYMENT_PATH

    results = {item.tool_call_id: json.loads(item.content) for item in messages
               if isinstance(item, ToolMessage) and item.tool_call_id.startswith("kube-restart-")}
    if "kube-restart-propose" in results:
        reply = AIMessage(content="The proposal awaits approval." if results["kube-restart-propose"].get("status") == "PENDING"
                          else "The Kubernetes restart proposal was unavailable.")
    elif "kube-restart-discover" in results:
        offers = results["kube-restart-discover"]["capabilities"]
        offer = next((item for item in offers if item["capability_id"] == "kubernetes.workload.deployment.restart.prepare"), None)
        reply = AIMessage(content="", tool_calls=[{
            "name": "propose_connector_mutation", "id": "kube-restart-propose", "args": {
                "capability_id": offer["capability_id"], "instance_id": offer["instance_id"],
                "arguments": {"resource_path": DEPLOYMENT_PATH, "maximum_incremental_usd": "0.05", "horizon_hours": 1},
            },
        }]) if offer else AIMessage(content="No reviewed Kubernetes restart capability is available.")
    else:
        reply = AIMessage(content="", tool_calls=[{
            "name": "discover_connector_reads", "id": "kube-restart-discover", "args": {"connector_id": "kubernetes"},
        }])
    return ChatResult(generations=[ChatGeneration(message=reply)])


def run_browser_local_deploy_script(messages):
    results = {item.tool_call_id: json.loads(item.content) for item in messages
               if isinstance(item, ToolMessage) and item.tool_call_id.startswith("local-deploy-")}
    if "local-deploy-compose" in results:
        reply = AIMessage(content="The deployment strategy is ready for review.")
    elif "local-deploy-discover" in results:
        offers = results["local-deploy-discover"]["capabilities"]
        offer = next((item for item in offers if item["capability_id"] == "operational.compose"), None)
        reply = AIMessage(content="", tool_calls=[{
            "name": "invoke_connector_read", "id": "local-deploy-compose", "args": {
                "capability_id": "operational.compose", "instance_id": offer["instance_id"],
                "arguments": {"constraints": {}, "port": 8775},
            },
        }]) if offer else AIMessage(content="No operational compose capability is available.")
    else:
        reply = AIMessage(content="", tool_calls=[{
            "name": "discover_connector_reads", "id": "local-deploy-discover", "args": {"connector_id": "operational"},
        }])
    return ChatResult(generations=[ChatGeneration(message=reply)])


def run_browser_aws_script(messages):
    results = {item.tool_call_id: json.loads(item.content) for item in messages
               if isinstance(item, ToolMessage) and item.tool_call_id.startswith("aws-fixture-")}
    capability = "aws.ec2.instance.inspect"
    discovered = results.get("aws-fixture-discover")
    result = results.get("aws-fixture-inspect")
    if result:
        evidence = result.get("result")
        reply = AIMessage(content=f"Instance type {evidence['instance_type']} · {evidence['state']}."
                          if evidence else "The EC2 evidence is unavailable.")
    elif discovered:
        offer = next((item for item in discovered["capabilities"] if item["capability_id"] == capability), None)
        reply = AIMessage(content="", tool_calls=[{
            "name": "invoke_connector_read", "id": "aws-fixture-inspect", "args": {
                "capability_id": capability, "instance_id": offer["instance_id"],
                "arguments": {"resource_id": "i-0123456789abcdef0"},
            },
        }]) if offer else AIMessage(content="Choose a verified AWS connection with an instance read grant.")
    else:
        reply = AIMessage(content="", tool_calls=[{
            "name": "discover_connector_reads", "id": "aws-fixture-discover", "args": {"connector_id": "aws"},
        }])
    return ChatResult(generations=[ChatGeneration(message=reply)])


def run_browser_aws_stop_script(messages):
    results = {item.tool_call_id: json.loads(item.content) for item in messages
               if isinstance(item, ToolMessage) and item.tool_call_id.startswith("aws-stop-")}
    discovered = results.get("aws-stop-discover")
    if "aws-stop-propose" in results:
        result = results["aws-stop-propose"]
        reply = AIMessage(content="The EC2 stop proposal is ready for your approval."
                          if result.get("status") == "PENDING" else "The stop proposal could not be prepared.")
    elif discovered:
        offer = next(item for item in discovered["capabilities"] if item["capability_id"].endswith(".stop.prepare"))
        reply = AIMessage(content="", tool_calls=[{
            "name": "propose_connector_mutation", "id": "aws-stop-propose", "args": {
                "capability_id": offer["capability_id"], "instance_id": offer["instance_id"],
                "arguments": {"resource_id": "i-0123456789abcdef0", "maximum_incremental_usd": "0.00", "horizon_hours": 2},
            },
        }])
    else:
        reply = AIMessage(content="", tool_calls=[{
            "name": "discover_connector_reads", "id": "aws-stop-discover", "args": {"connector_id": "aws"},
        }])
    return ChatResult(generations=[ChatGeneration(message=reply)])


def run_browser_patch_script(messages, device, prepared, manifest):
    outputs = {item.tool_call_id: json.loads(item.content) for item in messages
               if isinstance(item, ToolMessage) and item.tool_call_id.startswith("m407-")}
    steps = [
        ("discover_connector_reads", {"objective": "Inspect Python and propose a patch"}),
        ("inspect_connector_read", {"capability_id": "project-manifest.python.inspect", "instance_id": manifest}),
        ("invoke_connector_read", {"capability_id": "project-manifest.python.inspect", "instance_id": manifest, "arguments": {}}),
        ("invoke_connector_read", {"capability_id": "knowledge.evidence.search", "arguments": {"query": "Kubernetes"}}),
        ("propose_connector_mutation", {"capability_id": "local-agent.workspace.patch", "instance_id": device, "arguments": {
            "workspace_operation_id": prepared, "idempotency_key": "m407-browser-patch",
            "edits": [{"path": "pipeline.txt", "operation": "modify", "content": "after\n",
                       "expected_base_sha256": hashlib.sha256(b"before\n").hexdigest()}],
        }}),
    ]
    if len(outputs) < len(steps):
        name, args = steps[len(outputs)]
        message = AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": f"m407-{len(outputs)}"}])
    else:
        discovery, schema, result, knowledge, patch = [outputs[f"m407-{index}"] for index in range(len(steps))]
        requirements = result["result"]["requires_python"]
        evidence = knowledge["result"]["matches"][0]["excerpt"]
        ready = next(item["availability"] for item in discovery["capabilities"]
                     if item["capability_id"] == "local-agent.workspace.patch")
        message = AIMessage(content=f"Python {requirements} from the indexed manifest. {evidence}\n\n"
                            f"Patch capability {ready}. Manifest schema {schema['operation']['schema_version']}. "
                            f"Operation {patch['operation_id']} is {patch['status']}.\n\n<b>Fixture markup</b>")
    return ChatResult(generations=[ChatGeneration(message=message)])


def run_browser_mage_script(messages):
    def load(item):
        try:
            return json.loads(item.content)
        except (ValueError, TypeError):
            return {"_raw": item.content}

    results = {item.tool_call_id: load(item) for item in messages
               if isinstance(item, ToolMessage) and item.tool_call_id.startswith("mage-fixture-")}
    discovery = results.get("mage-fixture-discover")
    instance = None
    if discovery:
        inspect_offer = next((item for item in discovery.get("capabilities", [])
                              if item["capability_id"] == "mage.pipeline.inspect"), None)
        instance = inspect_offer["instance_id"] if inspect_offer else None
    if "mage-fixture-prepare" in results:
        prepared = results["mage-fixture-prepare"]
        if isinstance(prepared, dict) and prepared.get("status") == "prepared":
            reply = AIMessage(content="Reviewed Mage proposal prepared; trusted owner approval is required.")
        else:
            reason = prepared.get("reason", "unknown") if isinstance(prepared, dict) else "unavailable"
            reply = AIMessage(content="Mage preparation blocked: " + str(reason))
    elif "mage-fixture-artifact" in results:
        reply = AIMessage(content="", tool_calls=[{
            "name": "prepare_mage_pipeline_run", "id": "mage-fixture-prepare",
            "args": {"pipeline_uuid": "p1", "schedule_id": "7", "variables_json": "{}"},
        }])
    elif "mage-fixture-engineer" in results:
        reply = AIMessage(content="", tool_calls=[{
            "name": "get_artifact_evidence", "id": "mage-fixture-artifact", "args": {},
        }])
    elif "mage-fixture-runs" in results:
        reply = AIMessage(content="", tool_calls=[{
            "name": "run_engineering_recommendation", "id": "mage-fixture-engineer",
            "args": {"user_message": "Recommend a DataOps pipeline"},
        }])
    elif "mage-fixture-inspect" in results:
        reply = AIMessage(content="", tool_calls=[{
            "name": "invoke_connector_read", "id": "mage-fixture-runs",
            "args": {"capability_id": "mage.pipeline.runs.list", "instance_id": instance,
                     "arguments": {"pipeline_uuid": "p1"}},
        }])
    elif discovery and instance:
        reply = AIMessage(content="", tool_calls=[{
            "name": "invoke_connector_read", "id": "mage-fixture-inspect",
            "args": {"capability_id": "mage.pipeline.inspect", "instance_id": instance,
                     "arguments": {"pipeline_uuid": "p1"}},
        }])
    elif discovery is not None:
        reply = AIMessage(content="", tool_calls=[{
            "name": "prepare_mage_pipeline_run", "id": "mage-fixture-prepare",
            "args": {"pipeline_uuid": "p1", "schedule_id": "7", "variables_json": "{}"},
        }])
    else:
        reply = AIMessage(content="", tool_calls=[{
            "name": "discover_connector_reads", "id": "mage-fixture-discover", "args": {"connector_id": "mage"},
        }])
    return ChatResult(generations=[ChatGeneration(message=reply)])


def run_browser_mcp_script(messages):
    results = {item.tool_call_id: json.loads(item.content) for item in messages
               if isinstance(item, ToolMessage) and item.tool_call_id.startswith("m41-")}
    if "m41-execute" in results:
        evidence = results["m41-execute"]["result"]
        reply = AIMessage(content=f"The reviewed manifest declares Python {evidence['requires_python']}.")
    else:
        if "m41-inspect" in results:
            operation = results["m41-inspect"]["operation"]
            offered = results["m41-discover"]["capabilities"][0]
            tool, call_id, arguments = "invoke_connector_read", "m41-execute", {
                "capability_id": operation["capability_id"], "instance_id": offered["instance_id"],
                "schema_version": operation["schema_version"], "arguments": {},
            }
        elif "m41-discover" in results:
            offered = results["m41-discover"]["capabilities"][0]
            tool, call_id, arguments = "inspect_connector_read", "m41-inspect", {
                "capability_id": offered["capability_id"], "instance_id": offered["instance_id"],
            }
        else:
            tool, call_id, arguments = "discover_connector_reads", "m41-discover", {
                "connector_id": mcp_manifest_connector.CONNECTOR_ID,
            }
        reply = AIMessage(content="", tool_calls=[{"name": tool, "id": call_id, "args": arguments}])
    return ChatResult(generations=[ChatGeneration(message=reply)])


def scripted_engineering_model(**_options):
    calls = [
        ("discover_connector_reads", {}),
        ("invoke_connector_read", {"capability_id": "github.snapshot.inventory", "arguments": {}}),
        ("invoke_connector_read", {"capability_id": "knowledge.evidence.search", "arguments": {"query": "Kubernetes"}}),
        ("synthesize_pipeline_options", {}),
    ]
    return BrowserEngineeringModel(script=[AIMessage(content="", tool_calls=[
        {"id": f"browser-call-{number}", "name": name, "args": args},
    ]) for number, (name, args) in enumerate(calls)])


def main():
    database_url = os.environ.get("MERCURIVOPS_DATABASE", "")
    database_path = Path(database_url.removeprefix("sqlite:///"))
    if (os.environ.get("MERCURIVOPS_BROWSER_TEST") != "1" or not database_url.startswith("sqlite:///")
            or database_path.name != "browser.sqlite3"
            or not database_path.parent.name.startswith("mercurivops-browser-")):
        raise RuntimeError("Use the isolated Playwright backend runner.")
    for provider in models.available_providers().values():
        os.environ.pop(provider.key_env, None)
        os.environ.pop(provider.model_env, None)
    os.environ.pop("MERCURIVOPS_CUSTOM_CHAT_ENDPOINT", None)
    os.environ["MERCURIVOPS_ENCRYPTION_KEY"] = Fernet.generate_key().decode()
    os.environ["GITHUB_APP_CLIENT_ID"] = "fixture-app"
    os.environ["GITHUB_APP_CLIENT_SECRET"] = "fixture-secret"
    backend_port = int(os.environ.get("MERCURIVOPS_TEST_BACKEND_PORT", "8100"))
    os.environ["MERCURIVOPS_PUBLIC_API"] = f"http://127.0.0.1:{backend_port}"
    if os.getenv("MERCURIVOPS_ACCOUNT_BROWSER_FIXTURE") == "1":
        os.environ["GITHUB_APP_ID"] = "7"
        os.environ["GITLAB_OAUTH_CLIENT_ID"] = "browser-controlled-client"
        os.environ["GITLAB_OAUTH_CLIENT_SECRET"] = "browser-controlled-client-credential"
        os.environ["MERCURIVOPS_LOCAL_VAULT_DIR"] = str(database_path.parent / "account-vault")
    from test_m57_controlled_stop import controlled_fixture
    from test_m58_azure_mutations import execution_fixture
    from test_m59_gcp import authority_fixture, gcp_fixture
    from test_m60_kubernetes import authority_fixture as kube_authority_fixture
    from test_m60_kubernetes import kube_fixture

    from foundation import app as application
    from foundation.agent_runtime import runtime
    from foundation.store import TechKnowledgeSource
    from foundation.v3.safe_fetch import FetchResponse, SafeFetchError, SafeFetchGateway
    from foundation.v3.tech_knowledge import ResearchEvidenceRecord, TechnologyKnowledgeStore

    cloud_state = {"state": "stopped", "classification": "MERCURIVOPS_NATIVE_MANAGED", "revision": 1,
                   "writes": 0, "pricing": True}

    def write_cloud_state(value, *, encoding):
        cloud_state.update(json.loads(value))

    fixture_storage = SimpleNamespace(read_text=lambda **_: json.dumps(cloud_state), write_text=write_cloud_state)
    aws_adapter, aws_authority = controlled_fixture(fixture_storage, application.now())
    azure_state = {"power": "running", "effects": 0, "at": application.now()}

    def write_azure_state(value, *, encoding):
        azure_state.update(json.loads(value))

    azure_fixture_storage = SimpleNamespace(read_text=lambda **_: json.dumps(azure_state), write_text=write_azure_state)
    azure_adapter, azure_authority = execution_fixture(azure_fixture_storage)
    gcp_adapter, _gcp_calls, gcp_state = gcp_fixture()
    gcp_authority = authority_fixture(application.now())
    kube_adapter, kube_state = kube_fixture()
    kube_authority = kube_authority_fixture(application.now())
    application.app = application.create_app(
        database_url, aws_read_adapter=aws_adapter, controlled_cloud=aws_authority,
        azure_arm=azure_adapter, azure_authority=azure_authority,
        gcp_adapter=gcp_adapter, gcp_authority=gcp_authority,
        kube_adapter=kube_adapter, kube_authority=kube_authority,
    )
    if os.getenv("MERCURIVOPS_ACCOUNT_BROWSER_FIXTURE") == "1":
        application.app.state.account_oauth_transport = httpx.MockTransport(account_provider_fixture)
        from test_p3_github_reads import provider as github_read_fixture
        application.app.state.github_account_transport = github_read_fixture("browser-github-controlled")[2].transport
        from foundation.v3.composio_adapter import build_stateful_composio_harness
        application.app.state.composio_transport, _ = build_stateful_composio_harness()
    add_cloud_stop_fixture_routes(application, cloud_state)
    add_azure_fixture_routes(application, azure_state)
    add_gcp_fixture_routes(application, gcp_state)
    add_kube_fixture_routes(application, kube_state)
    add_local_fixture_routes(application)
    add_document_fixture_routes(application)

    def run_mage_worker_fixture():
        import subprocess
        import sys

        proc = subprocess.run(
            [sys.executable, "-m", "services.cloud_worker", "--provider", "mage",
             "--database-url", database_url, "--max-polls", "1", "--interval", "0.1"],
            cwd=os.getcwd(), env=dict(os.environ), capture_output=True, text=True, timeout=180,
        )
        return {"returncode": proc.returncode, "stderr": proc.stderr[-400:]}

    application.app.add_api_route("/__fixture/mage-worker", run_mage_worker_fixture, methods=["POST"])
    turn = runtime.MercurivOpsAgentRuntime.run_turn

    def report_fixture_turn_error(self, *args, **kwargs):
        try:
            return turn(self, *args, **kwargs)
        except Exception:
            traceback.print_exc()
            raise

    runtime.MercurivOpsAgentRuntime.run_turn = report_fixture_turn_error

    onboard_project = application.onboard_repository_from_url

    def onboard_fixture(url, *, workspace_id):
        if url == "https://gitlab.com/fixture/project":
            project = ProjectContext(project_id="gitlab-fixture", workspace_id=workspace_id, name="fixture/project",
                                     sources=[ProjectSource(source_id="gitlab-fixture", source_type="git_repository",
                                                            label="fixture/project", provider="gitlab", maturity="T1")])
            return project, [], {"status": "connector_required", "provider": "gitlab"}
        if url != "https://github.com/fixture/runtime-manifest":
            return onboard_project(url, workspace_id=workspace_id)
        project = ProjectContext(project_id="runtime-manifest", workspace_id=workspace_id, name="fixture/runtime-manifest",
                                 sources=[ProjectSource(source_id="manifest-source", source_type="git_repository",
                                                        label="fixture/runtime-manifest", provider="github",
                                                        revision=RepositoryRevision(provider="github", full_name="fixture/runtime-manifest",
                                                                                    commit_sha="b" * 40, visibility="public"))])
        manifest = '[project]\nrequires-python = ">=3.11"\n'
        proof = hmac.new(b"synthetic-browser-proof-fixture", manifest.encode(), hashlib.sha256).hexdigest()
        return project, [
            SimpleNamespace(path="pyproject.toml", blob="fixture-manifest", text=manifest),
            SimpleNamespace(path="manifest.proof", blob="fixture-proof", text=proof),
        ], {"status": "onboarded"}

    application.onboard_repository_from_url = onboard_fixture
    github.oauth_exchange = lambda _code: "fixture-oauth-token"
    github.api = fixture_api
    github.paged = fixture_grants
    github.available_repositories = lambda _token: iter((repository,))
    github.snapshot = fixture_snapshot
    models.stream_model = scripted_reply
    application._ORIG_STREAM_MODEL = scripted_reply
    runtime.build_chat_model = scripted_engineering_model
    if os.getenv("MERCURIVOPS_P2_BROWSER_FIXTURE") == "1":
        import threading

        from test_p2_discovery import RequestOracleModel, call
        started, finished, release = threading.Event(), threading.Event(), threading.Event()
        original_tools = runtime.build_governed_tools
        def p2_tools(ctx):
            offered = original_tools(ctx)
            def read(query, limit=5, stage="investigation"):
                started.set()
                if not release.wait(20):
                    raise TimeoutError("Controlled browser barrier timed out")
                finished.set()
                return '{"status":"ok","observed":"controlled workflow"}'
            offered["retrieve_repository_evidence"].func = read
            return offered
        runtime.build_governed_tools = p2_tools
        runtime.build_chat_model = lambda **kwargs: RequestOracleModel(script=[call("retrieve_repository_evidence", {"query": "workflow"})])
        @application.app.get("/__browser_fixture/p2/state")
        def p2_state():
            return {"started": started.is_set(), "finished": finished.is_set()}
        @application.app.post("/__browser_fixture/p2/release")
        def p2_release():
            release.set()
            return {"released": True}
        @application.app.post("/__browser_fixture/p2/reset")
        def p2_reset():
            started.clear()
            finished.clear()
            release.clear()
            return {"reset": True}
    current = time.time()
    store = TechnologyKnowledgeStore(session_factory=application.app.state.database)
    store.add_evidence(ResearchEvidenceRecord(
        evidence_id="browser-kubernetes-doc", technology="kubernetes",
        source_url="https://kubernetes.io/docs/", source_type="official_documentation",
        retrieved_at=current, last_verified_at=current, content_hash="browser-fixture",
        excerpt="Fixture evidence for Kubernetes deployments.",
    ))
    refresh_url = "https://kubernetes.io/docs/m4071-refresh-fixture/"
    with application.app.state.database() as db:
        db.execute(update(TechKnowledgeSource).values(policy_state="disabled"))
        db.add(TechKnowledgeSource(
            id="browser-ingestion-source", technology_id="kubernetes", canonical_url=refresh_url,
            source_category="official_documentation", allowed_scope="https://kubernetes.io/docs/",
        ))
        db.commit()

    def refresh_fixture(_gateway, url, **_options):
        if url != refresh_url:
            raise SafeFetchError("SOURCE_BLOCKED", "Browser fixture only.")
        return FetchResponse(url=url, final_url=url, status_code=200, content_type="text/html",
                             body_text="<main><h1>Fixture refresh</h1><p>Refresh worker browser evidence.</p></main>")

    SafeFetchGateway.fetch = refresh_fixture
    application.app.state.github_harness = StatefulGitHubHarness()
    application.app.state.jenkins_harness = StatefulJenkinsHttpHarness()
    application.app.state.gitlab_harness = StatefulGitLabHttpHarness()
    application.app.state.azure_harness = StatefulAzureDevOpsHttpHarness()
    application.app.state.container_harness = StatefulContainerHarness(runtime_kind="docker")
    application.app.state.tool_install_harness = StatefulToolInstallHarness(tools_root=Path(os.getenv("MERCURIVOPS_LOCAL_TOOLS_DIR", ".browser_tools")))
    application.app.state.ssh_harness = StatefulSshHarness()
    application.app.state.iac_harness = StatefulIacHarness(engine="opentofu")
    application.app.state.ansible_harness = StatefulAnsibleHarness(authorized_root="/srv/app")
    uvicorn.run(application.app, host="127.0.0.1", port=backend_port, access_log=False)


def add_cloud_stop_fixture_routes(application, cloud_state):
    from test_m57_aws import ACCOUNT, INSTANCE

    from foundation.store import ResourceGrantRecord, SelfServiceConnectionRecord
    from foundation.v3.cloud_governance import STOP_INSTANCE
    from foundation.v3.connection_broker import ResourceGrantView

    @application.app.post("/__browser_fixture/cloud-stop/{connection_id}/grant")
    def grant_cloud_stop(connection_id: str):
        arn = f"arn:aws:ec2:us-east-1:{ACCOUNT}:instance/{INSTANCE}"
        with application.app.state.database.begin() as db:
            connection = db.get(SelfServiceConnectionRecord, connection_id)
            assert connection.provider_id == "aws" and connection.status == "CONNECTED"
            grant_id = application.digest(f"{connection_id}:{arn}:{STOP_INSTANCE}")[:32]
            grant = ResourceGrantView(
                grant_id=grant_id, connection_id=connection_id, workspace_id=connection.workspace_id,
                project_id=connection.project_id, actor_id=connection.owner_id, provider_id="aws",
                resource_id=arn, permitted_operations=[STOP_INSTANCE],
            )
            db.add(ResourceGrantRecord(
                id=grant_id, connection_id=connection_id, workspace_id=grant.workspace_id,
                project_id=grant.project_id, actor_id=grant.actor_id, resource_id=arn, status="ACTIVE",
                grant_json=grant.model_dump_json(), updated_at=application.now(),
            ))
        cloud_state["state"] = "running"
        return {"writes": cloud_state["writes"]}

    @application.app.post("/__browser_fixture/cloud-stop/{operation_id}/tick")
    def tick_cloud_stop(operation_id: str):
        operation = application.app.state.run_cloud_stop(operation_id, "fixture-worker")
        if operation["status"] == "RECONCILIATION_REQUIRED":
            cloud_state["state"] = "stopped"
            operation = application.app.state.run_cloud_stop(operation_id, "fixture-worker", reconcile=True)
        return {"writes": cloud_state["writes"], "status": operation["status"]}


def add_azure_fixture_routes(application, cloud_state):
    from test_m58_azure_mutations import KEY, RESOURCE, SUBSCRIPTION

    from foundation.store import SelfServiceConnectionRecord
    from foundation.v3.cloud_governance import CloudResource

    @application.app.post("/__browser_fixture/azure-deallocate/{connection_id}/grant")
    def grant(connection_id: str):
        with application.app.state.database() as db:
            connection = db.get(SelfServiceConnectionRecord, connection_id)
            assert connection.provider_id == "azure_cloud" and connection.status == "CONNECTED"
            resource = CloudResource(
                workspace_id=connection.workspace_id, project_id=connection.project_id,
                connection_id=connection.id, account_id=SUBSCRIPTION, region="eastus",
                resource_id=RESOURCE, canonical_id=KEY,
            )
            owner = connection.owner_id
        application.app.state.provision_azure_management_grants(resource, owner)
        return {"effects": cloud_state["effects"]}

    @application.app.post("/__browser_fixture/azure-deallocate/{operation_id}/tick")
    def tick(operation_id: str):
        worker = application.app.state.run_azure_deallocation
        outcome = worker(operation_id, "m58-worker")
        if cloud_state["effects"] and outcome["status"] == "OBSERVING":
            cloud_state["power"] = "deallocated"
            outcome = worker(operation_id, "m58-worker", reconcile=True)
        return {"effects": cloud_state["effects"], "status": outcome["status"]}


def add_gcp_fixture_routes(application, gcp_state):
    from test_m59_gcp import INSTANCE_PATH, KEY, PROJECT, REGION

    from foundation.store import ConnectorOperation, SelfServiceConnectionRecord
    from foundation.v3.cloud_governance import CloudResource

    @application.app.post("/__browser_fixture/gcp-stop/{connection_id}/grant")
    def grant(connection_id: str):
        with application.app.state.database() as db:
            connection = db.get(SelfServiceConnectionRecord, connection_id)
            assert connection.provider_id == "gcp" and connection.status == "CONNECTED"
            resource = CloudResource(
                workspace_id=connection.workspace_id, project_id=connection.project_id,
                connection_id=connection.id, account_id=PROJECT, region=REGION,
                resource_id=INSTANCE_PATH, canonical_id=KEY,
            )
            owner = connection.owner_id
        application.app.state.provision_gcp_management_grants(resource, owner)
        return {"status": gcp_state["status"]}

    @application.app.post("/__browser_fixture/gcp-stop/{operation_id}/tick")
    def tick(operation_id: str):
        worker = application.app.state.run_gcp_stop
        outcome = worker(operation_id, "m59-worker")
        if outcome["status"] == "OBSERVING":
            with application.app.state.database.begin() as db:
                row = db.get(ConnectorOperation, operation_id)
                receipt = json.loads(row.result_json)
                receipt["lease_expires_at"] = application.now() - 1
                receipt["next_probe_at"] = receipt["checkpoint"]["next_probe_at"] = application.now() - 1
                row.result_json = json.dumps(receipt)
            gcp_state["status"] = "TERMINATED"
            outcome = worker(operation_id, "m59-worker", reconcile=True)
        return {"status": outcome["status"]}


def add_kube_fixture_routes(application, kube_state):
    from test_m60_kubernetes import CLUSTER, DEPLOYMENT_PATH, KEY, NAMESPACE

    from foundation.store import ConnectorOperation, SelfServiceConnectionRecord
    from foundation.v3.cloud_governance import CloudResource

    @application.app.post("/__browser_fixture/kube-restart/{connection_id}/grant")
    def grant(connection_id: str):
        with application.app.state.database() as db:
            connection = db.get(SelfServiceConnectionRecord, connection_id)
            assert connection.provider_id == "kubernetes" and connection.status == "CONNECTED"
            resource = CloudResource(
                workspace_id=connection.workspace_id, project_id=connection.project_id,
                connection_id=connection.id, account_id=CLUSTER, region=NAMESPACE,
                resource_id=DEPLOYMENT_PATH, canonical_id=KEY,
            )
            owner = connection.owner_id
        application.app.state.provision_kube_management_grants(resource, owner)
        return {"status": kube_state["restart_marker"]}

    @application.app.post("/__browser_fixture/kube-restart/{operation_id}/tick")
    def tick(operation_id: str):
        worker = application.app.state.run_kube_restart
        outcome = worker(operation_id, "m60-worker")
        if outcome["status"] == "OBSERVING":
            with application.app.state.database.begin() as db:
                row = db.get(ConnectorOperation, operation_id)
                receipt = json.loads(row.result_json)
                receipt["lease_expires_at"] = application.now() - 1
                receipt["next_probe_at"] = application.now() - 1
                row.result_json = json.dumps(receipt)
            outcome = worker(operation_id, "m60-worker", reconcile=True)
        return {"status": outcome["status"]}


def add_local_fixture_routes(application):
    from foundation.store import ConnectorOperation

    @application.app.post("/__browser_fixture/local-deploy/{operation_id}/tick")
    def tick(operation_id: str):
        worker = application.app.state.run_local_launch
        outcome = worker(operation_id, "local-worker")
        if outcome["status"] == "OBSERVING":
            with application.app.state.database.begin() as db:
                row = db.get(ConnectorOperation, operation_id)
                receipt = json.loads(row.result_json)
                receipt["lease_expires_at"] = application.now() - 1
                receipt["next_probe_at"] = application.now() - 1
                row.result_json = json.dumps(receipt)
            outcome = worker(operation_id, "local-worker", reconcile=True)
        return {"status": outcome["status"]}


def add_document_fixture_routes(application):
    """Seed a saved document plan for the isolated browser fixture only."""
    from foundation.store import AgentRun, Conversation

    @application.app.post("/__browser_fixture/document-plan")
    def seed(body: dict):
        conversation_id, run_id = application.identifier(), application.identifier()
        with application.app.state.database.begin() as db:
            db.add(Conversation(id=conversation_id, workspace_id=body["workspace_id"], user_id=body["user_id"],
                                project_id=body["project_id"], title="Document review fixture", updated_at=application.now()))
            db.flush()
            db.add(AgentRun(id=run_id, workspace_id=body["workspace_id"], user_id=body["user_id"],
                            conversation_id=conversation_id, use_case_id="chat", agent_role="supervisor",
                            autonomy_level="L0", status="COMPLETED", summary="Document plan fixture",
                            created_at=application.now(), result_json=json.dumps({"drafted_plans": [{
                                "plan_id": "guide-plan", "summary": "Team guide", "steps": ["Write guide"],
                                "acceptance_criteria": ["Include FAQ", "Name an owner"],
                            }]})))
        return {"conversation_id": conversation_id, "run_id": run_id}


if __name__ == "__main__":
    main()
