"""Host-independent execution of the restricted graph emitted by desktop_workspace."""

import errno
import json
import os
import re
import subprocess
import time
import urllib.request
from contextlib import contextmanager
from pathlib import Path


def state_path(default):
    override = os.environ.get("PAPER_WORKBENCH_HOME")
    return Path(override).expanduser().resolve() if override else default


def check_private_acl(path):
    """Windows counterpart of the existing private-credential-file ownership check."""
    powershell = (
        Path(os.environ["SystemRoot"])
        / "System32/WindowsPowerShell/v1.0/powershell.exe"
    )
    script = """
$ErrorActionPreference = 'Stop'
$sid = [System.Security.Principal.SecurityIdentifier]
$owner = [System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value
$acl = Get-Acl -LiteralPath $env:PAPER_ACL_PATH
if ($acl.GetOwner($sid).Value -ne $owner) { exit 2 }
foreach ($rule in $acl.GetAccessRules($true, $true, $sid)) {
    if ($rule.AccessControlType -eq 'Allow' -and
        $rule.IdentityReference.Value -notin @($owner, 'S-1-5-18', 'S-1-5-32-544')) { exit 2 }
}
"""
    check = subprocess.run(
        [str(powershell), "-NoProfile", "-NonInteractive", "-Command", script],
        env={**os.environ, "PAPER_ACL_PATH": str(path)},
        capture_output=True,
        timeout=15,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    if check.returncode:
        raise ValueError(
            f"配置文件须由当前用户拥有，ACL 仅允许该用户、SYSTEM 或 Administrators：{path}"
        )


@contextmanager
def exclusive_lock(path):
    with path.open("a+b") as file:
        if os.name == "nt":
            import msvcrt

            file.seek(0)
            while True:
                try:
                    msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError as error:
                    if error.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                        raise
                    time.sleep(0.15)
        else:
            import fcntl

            fcntl.flock(file, fcntl.LOCK_EX)
        try:
            yield
        finally:
            if os.name == "nt":
                file.seek(0)
                msvcrt.locking(file.fileno(), msvcrt.LK_UNLCK, 1)


def execute_graph(flow, port):
    """Interpret the saved node order and branch ports; all domain work stays in the coordinator."""
    nodes = {node["name"]: node for node in flow["nodes"]}
    links = flow["connections"]
    current = next(
        n["name"] for n in nodes.values() if n["type"].endswith(".manualTrigger")
    )
    deadline = time.monotonic() + flow["settings"].get("executionTimeout", 3600)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    value = {}
    while current:
        if time.monotonic() >= deadline:
            raise TimeoutError("Workflow execution deadline exceeded")
        node = nodes[current]
        kind = node["type"].split(".")[-1]
        params = node["parameters"]
        port_index = 0
        if kind == "set":
            value = json.loads(params["jsonOutput"])
        elif kind == "httpRequest":
            url = params["url"]
            if not url.startswith(f"http://127.0.0.1:{port}/"):
                raise ValueError("Compiled node is outside this run's coordinator")
            request = urllib.request.Request(
                url, json.dumps(value).encode(), {"Content-Type": "application/json"}
            )
            with opener.open(
                request, timeout=min(420, max(1, deadline - time.monotonic()))
            ) as reply:
                value = json.load(reply)
        elif kind == "if":
            (rule,) = params["conditions"]["boolean"]
            field = re.fullmatch(r"=\{\{ \$json\.(\w+) \}\}", rule["value1"])
            if not field or rule["operation"] != "equal" or rule["value2"] is not True:
                raise ValueError("Unsupported compiled condition")
            port_index = 0 if value[field[1]] is True else 1
        elif kind == "wait":
            time.sleep(params["amount"])
        elif kind == "stopAndError":
            raise RuntimeError(
                f"Workflow job failed: {value.get('failures', [])!s}"[:1200]
            )
        elif kind != "manualTrigger":
            raise ValueError(f"Unsupported compiled workflow node: {kind}")
        outputs = links.get(current, {}).get("main", [])
        edges = outputs[port_index] if port_index < len(outputs) else []
        current = edges[0]["node"] if edges else None
    return "Agent-hosted graph finished"
