"""Assemble a portable host bundle. Never copy run state, credentials, .git or installed dependencies."""

import argparse
import hashlib
import tempfile
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

ROOT = Path(__file__).resolve().parent
# Explicitly list the runtime closure, including the saved-graph compiler and model adapters.
FILES = (
    ".codex-plugin/plugin.json",
    ".claude-plugin/plugin.json",
    ".claude-plugin/marketplace.json",
    ".agents/plugins/marketplace.json",
    "mcp/codex.json",
    "mcp/claude.json",
    "skills/paper-reproduction/SKILL.md",
    "skills/paper-reproduction/references/plates.md",
    "plugin_mcp.py",
    "portable_runtime.py",
    "visual_report.py",
    "agent_control.py",
    "agent_routes.py",
    "coordinator.py",
    "desktop_engine.py",
    "desktop_extensions.py",
    "desktop_workspace.py",
    "adversarial_review.py",
    "blind_paper.py",
    "reproduction_evidence.py",
    "paper_limits.py",
    "live_adapters.py",
    "paper_materials.py",
    "paper-reproduction.n8n.json",
    "demo-paper.pdf",
    "bootstrap.ps1",
    "install_plugin.py",
    "package_plugin.py",
    "docs/agent-plugin.md",
    "docs/configuration.md",
)


def stage(parent):
    content = {name: (ROOT / name).read_bytes() for name in FILES}
    signature = hashlib.sha256()
    for name, data in content.items():
        signature.update(name.encode() + b"\0" + hashlib.sha256(data).digest())
    final = parent / signature.hexdigest()
    if not final.is_dir():
        parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=parent) as tmp:
            source = Path(tmp) / "marketplace"
            for name, data in content.items():
                file = source / name
                file.parent.mkdir(parents=True, exist_ok=True)
                file.write_bytes(data)
            try:
                source.rename(final)
            except OSError:
                if not final.is_dir():
                    raise
    # Use only the pristine bundle. Never register a directory containing user run data.
    actual = {
        p.relative_to(final).as_posix()
        for p in final.rglob("*")
        if p.is_file() and "__pycache__" not in p.parts
    }
    if actual != set(FILES) or any(
        (final / k).read_bytes() != v for k, v in content.items()
    ):
        raise RuntimeError(
            f"Plugin source differs from its installation snapshot: {final}"
        )
    return final


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    path = parser.parse_args().output
    with ZipFile(path, "x", ZIP_DEFLATED) as out:
        for name in FILES:
            out.write(ROOT / name, name)
    print(path.resolve())
