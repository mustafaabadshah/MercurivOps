"""Operate the trusted disposable project used by the real-backend Edge test."""

import argparse
import json
import os
from pathlib import Path

from services.local_agent.agent import LocalAgentClient


def main():
    if os.environ.get("MERCURIVOPS_BROWSER_TEST") != "1":
        raise RuntimeError("Run through the isolated Playwright suite.")
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["enroll", "poll"])
    parser.add_argument("root", type=Path)
    parser.add_argument("--workspace")
    parser.add_argument("--command-fixture", action="store_true")
    args = parser.parse_args()
    source = args.root / "source"
    if args.action == "enroll":
        source.mkdir(parents=True)
        (source / "pipeline.txt").write_bytes(b"before\n")
    if args.action == "enroll" and args.command_fixture:
        (source / "verify_fixture.py").write_text(
            'import sys\nimport time\n'
            'mode = sys.argv[1]\n'
            'print("<b>trusted fixture output</b>", flush=True)\n'
            'print("fixture stderr", file=sys.stderr, flush=True)\n'
            'print("CI_TOKEN=synthetic-redaction-fixture", flush=True)\n'
            'print(\'{"api_key":"synthetic-json-redaction-fixture"}\', flush=True)\n'
            'if mode == "large":\n    print("x" * 4000)\n'
            'if mode == "timeout":\n    time.sleep(3)\n'
            'sys.exit(7 if mode == "failure" else 0)\n',
            encoding="utf-8",
        )
    worker = LocalAgentClient(
        api_url="http://127.0.0.1:8100", state_file=args.root / "agent.json",
        allowed_roots=(source,), allow_execution=True,
        # The command journey runs one script this file wrote itself, on the test machine.
        allow_unsandboxed_commands=args.command_fixture,
    )
    result = (worker.enroll(workspace_id=args.workspace, enrollment_token=os.environ["M407_ENROLLMENT_TOKEN"])
              if args.action == "enroll" else worker.poll_once(include_env=False))
    print(json.dumps({**result, "worker_pid": os.getpid()}))


if __name__ == "__main__":
    main()
