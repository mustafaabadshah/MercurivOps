"""Create, connect and remove the owner's one app server on AWS, after they approve account, region and limit.

AWS is reached only through its own command line tool, signed in by the owner in the browser, so MercurivOps never
reads an AWS credential. CloudFormation is the record of what exists; a small file on this computer remembers which
stack is ours, so an interrupted setup is picked up again and nothing is created twice.
"""
import hashlib
import json
import os
import re
import shutil
import subprocess
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx

from foundation.execution.local_app import AppRunError, ServerApp
from foundation.v3.container_engineering import _redact_container_logs

STACK = "mercurivops-app-server"
PROFILE = "mercurivops"
SSH_NAME = "mercurivops-server"
TEMPLATE = Path(__file__).resolve().parents[2] / "deploy" / "aws-app-server" / "server.yaml"
REGION = r"^[a-z]{2}(-[a-z]+)+-\d$"
MONTHLY_ESTIMATE = "About 20 US dollars a month (t3.small, address and 20 GB disk). New-account credits may cover it."
BEGIN, END = f"# >>> {SSH_NAME}", f"# <<< {SSH_NAME}"
STEPS = {"key": "Make a key for this server", "stack": "Create the server on AWS", "docker": "Wait for Docker on the server",
         "https": "Check the secure web address"}
# Windows refuses to replace or delete a file while another thread reads it.
_file = threading.RLock()


class SignInNeeded(AppRunError):
    """The owner has to sign in to AWS in the browser."""


def folder() -> Path:
    return Path(os.getenv("MERCURIVOPS_HOME") or Path.home() / ".mercurivops")


def ssh_config() -> Path:
    return Path.home() / ".ssh" / "config"


def read_record() -> dict[str, Any] | None:
    try:
        with _file:
            return json.loads((folder() / "app-server.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        raise AppRunError("The saved server details cannot be read.") from None


def write_record(record: dict[str, Any]) -> None:
    with _file:
        folder().mkdir(parents=True, exist_ok=True)
        draft = folder() / "app-server.json.tmp"
        draft.write_text(json.dumps(record, indent=2), encoding="utf-8")
        draft.replace(folder() / "app-server.json")


def _by_hand() -> bool:
    return bool(os.getenv("MERCURIVOPS_APP_SERVER") or os.getenv("MERCURIVOPS_APP_SERVER_URL"))


def server_problem() -> str:
    """Why no server can be used, or an empty string. Settings in the environment win over a created server."""
    if not _by_hand():
        try:
            record = read_record()
        except AppRunError as error:
            return str(error)
        return "" if record and record["stage"] == "ready" else "No server is connected yet."
    host, url = os.getenv("MERCURIVOPS_APP_SERVER", ""), os.getenv("MERCURIVOPS_APP_SERVER_URL", "")
    if not re.fullmatch(r"ssh://[a-z_][\w-]*@[A-Za-z0-9][\w.-]*(:\d+)?", host):
        return "MERCURIVOPS_APP_SERVER must look like ssh://ubuntu@203.0.113.10."
    if not re.fullmatch(r"https://[A-Za-z0-9][A-Za-z0-9.-]+/?", url):
        return "MERCURIVOPS_APP_SERVER_URL must look like https://app.example.com."
    return ""


def server_app(key: str) -> ServerApp:
    if _by_hand():
        return ServerApp(key, docker_host=os.environ["MERCURIVOPS_APP_SERVER"], url=os.environ["MERCURIVOPS_APP_SERVER_URL"])
    return ServerApp(key, docker_host=f"ssh://{SSH_NAME}", url=(read_record() or {})["url"])


def _run(command: list[str], timeout: float) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=timeout, check=False)
    except subprocess.TimeoutExpired:
        raise AppRunError(f"{Path(command[0]).stem} did not finish within {int(timeout)} seconds.") from None


def _tool(name: str) -> str | None:
    # A tool installed while MercurivOps runs is not on its PATH yet.
    usual = {"aws": Path(os.getenv("ProgramFiles", "C:/Program Files")) / "Amazon/AWSCLIV2/aws.exe"}.get(name)
    return shutil.which(name) or (str(usual) if usual and usual.is_file() else None)


def template_digest() -> str:
    return hashlib.sha256(TEMPLATE.read_bytes()).hexdigest()


class AppServer:
    """One object for the whole installation: there is one server."""

    def __init__(self, *, run: Callable = _run, fetch: Callable = httpx.get, tool: Callable = _tool,
                 wait: Callable[[float], None] = time.sleep):
        self._command, self._fetch, self._tool, self._wait = run, fetch, tool, wait
        self._busy = threading.Lock()
        self._job: dict[str, Any] = {}

    # AWS and the computer

    def aws(self, *args: str, region: str = "", timeout: float = 60.0) -> dict[str, Any]:
        exe = self._tool("aws")
        if not exe:
            raise AppRunError("The AWS command line tool is not installed on this computer.")
        done = self._command([exe, *args, "--profile", PROFILE, "--output", "json",
                              *(("--region", region) if region else ())], timeout)
        if done.returncode != 0:
            text = _redact_container_logs(done.stderr[-800:])[0].strip()
            if re.search(r"aws login|config profile|expired|Unable to locate credentials|reauthenticate", text, re.I):
                raise SignInNeeded("Sign in to AWS to continue.")
            raise AppRunError(f"AWS refused: {text}")
        return json.loads(done.stdout) if done.stdout.strip() else {}

    def _my_address(self) -> str:
        try:
            address = self._fetch("https://checkip.amazonaws.com", timeout=10.0).text.strip()
        except httpx.HTTPError:
            address = ""
        if not re.fullmatch(r"\d{1,3}(\.\d{1,3}){3}", address):
            raise AppRunError("This computer's internet address could not be found. Try again.")
        return f"{address}/32"

    def can_install(self) -> bool:
        return bool(self._tool("winget"))

    def install_tool(self, after: Callable[[str], None]) -> None:
        """Installs AWS's own command line tool with Windows' package manager. Windows may ask for permission."""
        winget = self._tool("winget")
        if not winget:
            raise AppRunError("Windows' package manager is not available. Install the AWS command line tool by hand.")

        def work() -> None:
            done = self._command([winget, "install", "--id", "Amazon.AWSCLI", "--exact", "--silent",
                                  "--accept-source-agreements", "--accept-package-agreements"], 900.0)
            if not self._tool("aws"):
                text = _redact_container_logs(done.stdout[-500:])[0].strip()
                raise AppRunError(f"The install did not finish. Windows said: {text}")

        self._start("INSTALLING", work, after)

    def sign_in(self, region: str) -> None:
        """Opens AWS's own sign-in page in the browser on this computer, and returns without waiting for it."""
        exe = self._tool("aws")
        if not exe:
            raise AppRunError("The AWS command line tool is not installed on this computer.")
        self.aws("configure", "set", "region", region)
        threading.Thread(target=self._sign_in, args=(exe,), daemon=True).start()

    def _sign_in(self, exe: str) -> None:
        try:
            self._command([exe, "login", "--profile", PROFILE], 300.0)
        except AppRunError:
            pass  # not finished in time: the status still says that a sign-in is needed

    # What the owner sees

    def status(self) -> dict[str, Any]:
        if _by_hand():
            return {"state": "BY_HAND", "detail": server_problem()}
        record = read_record()
        if self._job.get("running"):
            return self._view(self._job["state"], record)
        if record and record["stage"] == "ready":
            return self._view("CONNECTED", record)
        if record:
            return self._view("UNFINISHED", record)
        if not self._tool("aws"):
            return {**self._view("NO_TOOL", None), "can_install": self.can_install()}
        try:
            found = self.aws("sts", "get-caller-identity")
        except SignInNeeded:
            return self._view("SIGNED_OUT", None)
        return {**self._view("READY", None), "account": found["Account"], "estimate": MONTHLY_ESTIMATE,
                "template": template_digest()}

    def _view(self, state: str, record: dict[str, Any] | None) -> dict[str, Any]:
        done = self._job.get("done", [])
        return {"state": state, "detail": self._job.get("detail", ""), "stack": STACK,
                "account": (record or {}).get("account", ""), "region": (record or {}).get("region", ""),
                "url": (record or {}).get("url", ""),
                "steps": [{"label": label, "done": key in done} for key, label in STEPS.items()]
                if state == "CREATING" else []}

    # The work, each started by one approval

    def _start(self, state: str, work: Callable[[], None], after: Callable[[str], None]) -> None:
        if not self._busy.acquire(blocking=False):
            raise AppRunError("The server is already being changed. Wait for it to finish.")
        self._job = {"state": state, "running": True, "detail": "", "done": []}

        def body() -> None:
            outcome, detail = "done", ""
            try:
                work()
            except AppRunError as error:
                outcome, detail = "failed", str(error)
            except Exception:
                outcome, detail = "failed", "The work stopped unexpectedly. See the server log."
                raise
            finally:
                try:
                    after(outcome)
                finally:
                    self._job = {"detail": detail}
                    self._busy.release()

        threading.Thread(target=body, daemon=True).start()

    def create(self, *, account: str, region: str, email: str, limit: int, template: str,
               after: Callable[[str], None]) -> None:
        if read_record():
            raise AppRunError("There is already a server. Finish or remove that one first.")
        if template != template_digest():
            raise AppRunError("The server description changed since you looked. Look again.")
        if self.aws("sts", "get-caller-identity")["Account"] != account:
            raise AppRunError("You are now signed in to another AWS account than the one you approved.")

        def work() -> None:
            address = self._my_address()
            key = self._make_key()
            values = {"SshPublicKey": key, "MyIpAddress": address, "AlertEmail": email, "MonthlyLimitUsd": str(limit)}
            request = {"StackName": STACK, "TemplateBody": TEMPLATE.read_text(encoding="utf-8"), "OnFailure": "DELETE",
                       "Parameters": [{"ParameterKey": k, "ParameterValue": v} for k, v in values.items()],
                       "Tags": [{"Key": "created-by", "Value": "mercurivops"}]}
            # Saved before the call: if its answer is lost, the stack can still be found, finished or removed.
            write_record({"stage": "creating", "account": account, "region": region, "stack": STACK})
            draft = folder() / "create-stack.json"
            draft.write_text(json.dumps(request), encoding="utf-8")
            try:
                made = self.aws("cloudformation", "create-stack", "--cli-input-json", f"file://{draft.as_posix()}",
                                region=region)
            except AppRunError as error:
                if "did not finish" not in str(error):  # AWS answered: nothing of ours was made
                    self._delete("app-server.json")
                raise
            finally:
                draft.unlink(missing_ok=True)
            write_record({**read_record(), "stack": made["StackId"]})
            self._follow()

        self._start("CREATING", work, after)

    def finish(self, after: Callable[[str], None]) -> None:
        """Continue an interrupted setup. Creates nothing."""
        if (read_record() or {}).get("stage") not in {"creating", "created"}:
            raise AppRunError("There is no unfinished setup.")
        self._start("CREATING", self._follow, after)

    def _make_key(self) -> str:
        path = folder() / "ssh_key"
        if not path.is_file():
            exe = self._tool("ssh-keygen")
            if not exe:
                raise AppRunError("ssh-keygen is not installed on this computer.")
            folder().mkdir(parents=True, exist_ok=True)
            made = self._command([exe, "-q", "-t", "ed25519", "-N", "", "-C", "mercurivops", "-f", str(path)], 30.0)
            if made.returncode != 0:
                raise AppRunError("The key for the server could not be made.")
        self._job["done"].append("key")
        return path.with_suffix(".pub").read_text(encoding="utf-8").strip()

    def _stack(self, record: dict[str, Any]) -> dict[str, Any] | None:
        try:
            return self.aws("cloudformation", "describe-stacks", "--stack-name", record["stack"],
                            region=record["region"])["Stacks"][0]
        except SignInNeeded:
            raise
        except AppRunError as error:
            if "does not exist" in str(error):
                return None
            raise

    def _settle(self, record: dict[str, Any], minutes: int) -> dict[str, Any] | None:
        for _ in range(minutes * 6):
            stack = self._stack(record)
            if stack is None or not stack["StackStatus"].endswith("_IN_PROGRESS"):
                return stack
            self._wait(10.0)
        raise AppRunError("AWS is still working on the server. Check again in a few minutes.")

    def _follow(self) -> None:
        record = read_record()
        if "key" not in self._job["done"]:
            self._job["done"].append("key")
        stack = self._settle(record, 15)
        if stack is None or stack["StackStatus"] == "DELETE_COMPLETE":
            why = self._why_failed(record) if stack else "AWS has no such server."
            self._forget()
            raise AppRunError(f"AWS could not create the server, and removed what it had started. {why}".strip())
        if stack["StackStatus"] != "CREATE_COMPLETE":
            raise AppRunError(f"AWS reports {stack['StackStatus']}. Remove the server, then try again. "
                              f"{self._why_failed(record)}".strip())
        address = next(item["OutputValue"] for item in stack["Outputs"] if item["OutputKey"] == "ServerAddress")
        if not re.fullmatch(r"\d{1,3}(\.\d{1,3}){3}", address):
            raise AppRunError("AWS returned an unexpected server address.")
        record = {**record, "stage": "created", "stack": stack["StackId"],
                  "url": f"https://{address.replace('.', '-')}.sslip.io"}
        write_record(record)
        self._write_ssh_config(address)
        self._job["done"].append("stack")
        # Read back from the server itself, not from what AWS was asked to do.
        self._until(self._docker_ready, 60, "The server was created, but Docker on it does not answer yet.")
        self._job["done"].append("docker")
        self._until(lambda: self._https_ready(record["url"]), 40,
                    "The server runs, but its secure web address does not answer yet.")
        self._job["done"].append("https")
        write_record({**record, "stage": "ready"})

    def _until(self, check: Callable[[], bool], times: int, problem: str) -> None:
        for _ in range(times):
            if check():
                return
            self._wait(10.0)
        raise AppRunError(f"{problem} It may already cost money. Check again, or remove it.")

    def _docker_ready(self) -> bool:
        exe = self._tool("docker")
        if not exe:
            raise AppRunError("Docker is not installed on this computer.")
        try:
            found = self._command([exe, "--host", f"ssh://{SSH_NAME}", "container", "ls", "--format", "{{.Names}}"], 40.0)
        except AppRunError:
            return False
        return found.returncode == 0 and "web-proxy" in found.stdout.split()

    def _https_ready(self, url: str) -> bool:
        try:
            self._fetch(url, timeout=10.0)  # any answer proves the certificate; no app runs there yet
        except httpx.HTTPError:
            return False
        return True

    def _why_failed(self, record: dict[str, Any]) -> str:
        try:
            events = self.aws("cloudformation", "describe-stack-events", "--stack-name", record["stack"],
                              region=record["region"])["StackEvents"]
        except AppRunError:
            return ""
        reasons = [str(item.get("ResourceStatusReason", "")) for item in events if item["ResourceStatus"].endswith("_FAILED")]
        return reasons[-1][:400] if reasons else ""  # newest first, so the last one is the cause

    def allow_this_address(self) -> str:
        """Let this computer manage the server after its internet address changed, and only this one."""
        record = read_record()
        if not record or record["stage"] == "creating":
            raise AppRunError("There is no server yet.")
        address, region = self._my_address(), record["region"]
        group = self.aws("cloudformation", "describe-stack-resource", "--stack-name", record["stack"],
                         "--logical-resource-id", "Firewall", region=region)["StackResourceDetail"]["PhysicalResourceId"]
        rules = self.aws("ec2", "describe-security-groups", "--group-ids", group, region=region)
        old = [item["CidrIp"] for rule in rules["SecurityGroups"][0]["IpPermissions"] if rule.get("FromPort") == 22
               for item in rule["IpRanges"]]
        change = ("--group-id", group, "--protocol", "tcp", "--port", "22", "--cidr")
        if address not in old:
            self.aws("ec2", "authorize-security-group-ingress", *change, address, region=region)
        for other in old:
            if other != address:
                self.aws("ec2", "revoke-security-group-ingress", *change, other, region=region)
        return address

    def remove(self, after: Callable[[str], None]) -> None:
        record = read_record()
        if not record:
            raise AppRunError("There is no server to remove.")
        if self.aws("sts", "get-caller-identity")["Account"] != record["account"]:
            raise AppRunError("Sign in to the AWS account that holds the server first.")

        def work() -> None:
            self.aws("cloudformation", "delete-stack", "--stack-name", record["stack"], region=record["region"])
            stack = self._settle(record, 15)
            if stack and stack["StackStatus"] != "DELETE_COMPLETE":
                raise AppRunError(f"AWS did not remove everything ({stack['StackStatus']}), so it may still cost money. "
                                  "Try again, or delete the stack in the AWS console.")
            self._forget()

        self._start("REMOVING", work, after)

    # Files on this computer

    def _write_ssh_config(self, address: str) -> None:
        def quoted(name: str) -> str:
            return '"' + (folder() / name).as_posix() + '"'

        self._drop_ssh_config()
        path = ssh_config()
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        before = path.read_bytes() if path.is_file() else b""
        block = "\n".join([
            BEGIN, f"Host {SSH_NAME}", f"  HostName {address}", "  User ubuntu", f"  IdentityFile {quoted('ssh_key')}",
            "  IdentitiesOnly yes", "  BatchMode yes", "  ConnectTimeout 10", "  StrictHostKeyChecking accept-new",
            f"  UserKnownHostsFile {quoted('known_hosts')}", END, ""])
        path.write_bytes(before + (b"\n" if before and not before.endswith(b"\n") else b"") + block.encode("utf-8"))

    def _drop_ssh_config(self) -> None:
        path = ssh_config()
        if path.is_file():
            before = path.read_bytes()
            after = re.sub(re.escape(BEGIN).encode() + rb".*?" + re.escape(END).encode() + rb"\r?\n?", b"", before, flags=re.S)
            if after != before:
                path.write_bytes(after)

    def _forget(self) -> None:
        self._drop_ssh_config()
        self._delete("ssh_key", "ssh_key.pub", "known_hosts", "app-server.json")

    @staticmethod
    def _delete(*names: str) -> None:
        with _file:
            for name in names:
                (folder() / name).unlink(missing_ok=True)
