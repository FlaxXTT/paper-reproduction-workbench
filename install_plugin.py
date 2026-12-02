"""Register this checkout with an agent host, or print generic stdio configuration."""

import argparse
import json
import os
import sys
from package_plugin import stage
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def execute(argv, cwd=ROOT):
    program = shutil.which(argv[0])
    if not program:
        raise SystemExit(f"Required command is not on PATH: {argv[0]}")
    subprocess.run([program, *argv[1:]], cwd=cwd, check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("host", choices=["codex", "claude", "mcp"])
    args = parser.parse_args()
    script = str(ROOT / "plugin_mcp.py")
    if args.host == "mcp":
        print(
            json.dumps(
                {
                    "mcpServers": {
                        "paper-reproduction": {
                            "command": "uv",
                            "args": ["run", "--script", script],
                        }
                    }
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return
    execute(["uv", "run", "--script", script, "--check"])
    if os.name == "nt":
        storage = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData/Local")
    elif sys.platform == "darwin":
        storage = Path.home() / "Library/Application Support"
    else:
        storage = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
    source = stage(storage / "PaperReproductionWorkbench" / "plugin-sources")
    if args.host == "codex":
        execute(["codex", "plugin", "marketplace", "add", "."], cwd=source)
        execute(["codex", "plugin", "add", "paper-reproduction@paper-workbench"])
    else:
        execute(["claude", "plugin", "marketplace", "add", "./"], cwd=source)
        execute(["claude", "plugin", "install", "paper-reproduction@paper-workbench"])


if __name__ == "__main__":
    main()
