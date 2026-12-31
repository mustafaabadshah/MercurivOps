import argparse
import json
import os
import sys

import httpx

from sdk.mercurivops_client import OPEN, MercurivOpsClient
from services.local_agent.agent import LocalAgentClient


def main(argv=None):
    parser = argparse.ArgumentParser(prog="mercurivops", description="MercurivOps CLI")
    parser.add_argument("--url", default=None, help="API base URL (or MERCURIVOPS_API_URL)")
    parser.add_argument("--token", default=None, help="Workspace API token (or MERCURIVOPS_API_TOKEN)")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("ready", help="Check control-plane readiness")
    ov = sub.add_parser("overview", help="Show workspace overview")
    ov.add_argument("workspace_id")

    ev = sub.add_parser("evals", help="Run M26 evaluation suite")
    ev.add_argument("workspace_id")

    ask = sub.add_parser("ask", help="Ask MercurivOps a question")
    ask.add_argument("workspace_id")
    ask.add_argument("question")
    ask.add_argument("--repo", default=None)

    op = sub.add_parser("open", help="Use the API for other UIs (docs/api/UNIFIED_API.md)")
    op.add_argument("what", choices=list(OPEN))
    op.add_argument("id", nargs="?", default="", help="The project, or the chat for 'chat' and 'continue'")
    op.add_argument("text", nargs="?", default="", help="The question or the wish for a change")

    ag = sub.add_parser("agent", help="Manage Local Agent enrollment and lifecycle")
    ag_sub = ag.add_subparsers(dest="agent_cmd", required=True)
    ag_enr = ag_sub.add_parser("enroll", help="Enroll this machine using a single-use token from MERCURIVOPS_ENROLLMENT_TOKEN")
    ag_enr.add_argument("workspace_id")
    ag_enr.add_argument("--name", default=None)
    ag_enr.add_argument("--state-file", default=None)
    ag_st = ag_sub.add_parser("start", help="Start Local Agent polling loop")
    ag_st.add_argument("--max-polls", type=int, default=0)
    ag_st.add_argument("--state-file", default=None)
    ag_st.add_argument("--allow-root", action="append", default=[], help="Locally approved directory (repeatable).")
    ag_st.add_argument("--allow-execution", action="store_true", help="Permit execution on locally approved roots.")
    ag_status = ag_sub.add_parser("status", help="Show Local Agent enrollment status")
    ag_status.add_argument("--state-file", default=None)

    args = parser.parse_args(argv)
    base_url = args.url or os.getenv("MERCURIVOPS_API_URL", "http://127.0.0.1:8100")

    if args.command == "agent":
        la = LocalAgentClient(
            api_url=base_url, state_file=args.state_file,
            allowed_roots=tuple(getattr(args, "allow_root", ())), allow_execution=getattr(args, "allow_execution", False),
        )
        if args.agent_cmd == "enroll":
            tok = os.getenv("MERCURIVOPS_ENROLLMENT_TOKEN", "").strip()
            if not tok:
                print("Set MERCURIVOPS_ENROLLMENT_TOKEN in environment (do not pass secrets on CLI).", file=sys.stderr)
                return 2
            print(json.dumps(la.enroll(workspace_id=args.workspace_id, enrollment_token=tok, display_name=args.name), indent=2))
            return 0
        if args.agent_cmd == "start":
            la.run_loop(max_polls=args.max_polls)
            return 0
        if args.agent_cmd == "status":
            print(json.dumps({"enrolled": bool(la.state.get("device_id")), "device_id": la.state.get("device_id"), "workspace_id": la.state.get("workspace_id")}, indent=2))
            return 0

    client = MercurivOpsClient(base_url=args.url, token=args.token)
    if args.command == "ready":
        print(json.dumps(client.health(), indent=2))
    elif args.command == "overview":
        print(json.dumps(client.overview(args.workspace_id), indent=2))
    elif args.command == "evals":
        print(json.dumps(client.run_evaluations(args.workspace_id), indent=2))
    elif args.command == "ask":
        print(client.ask(args.workspace_id, args.question, repository_id=args.repo))
    elif args.command == "open":
        try:
            print(json.dumps(client.open(args.what, args.id, args.text), indent=2))
        except (RuntimeError, httpx.HTTPError) as error:
            print(error, file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
