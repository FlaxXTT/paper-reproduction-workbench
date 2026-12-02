"""Register this checkout with an agent host, or print generic stdio configuration."""
import argparse
import json
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def execute(argv):
    program=shutil.which(argv[0])
    if not program:
        raise SystemExit(f"Required command is not on PATH: {argv[0]}")
    subprocess.run([program,*argv[1:]],cwd=ROOT,check=True)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("host",choices=["codex","claude","mcp"])
    args=parser.parse_args()
    script=str(ROOT/"plugin_mcp.py")
    if args.host=="mcp":
        print(json.dumps({"mcpServers":{"paper-reproduction":{"command":"uv","args":["run","--script",script]}}},
                         ensure_ascii=False,indent=2))
        return
    execute(["uv","run","--script",script,"--check"])
    if args.host=="codex":
        execute(["codex","plugin","marketplace","add","."])
        execute(["codex","plugin","add","paper-reproduction@paper-workbench"])
    else:
        execute(["claude","plugin","marketplace","add","."])
        execute(["claude","plugin","install","paper-reproduction@paper-workbench"])


if __name__=="__main__":
    main()

