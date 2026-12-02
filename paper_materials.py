"""Normalize user-supplied source files without compiling LaTeX or fetching references."""

import base64
import hashlib
import re
from pathlib import Path


MARKDOWN = {".md", ".markdown"}
LATEX = {".tex", ".latex"}
TEXT = MARKDOWN | LATEX | {".bib", ".csv", ".tsv", ".txt"}
IMAGES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp"}
DEMO_SOURCE = b"# Synthetic Mean Reproduction\n\nMean of [2, 4, 6] is 4.\n"
MAX_FILES = 32
MAX_FILE = 2 * 1024 * 1024
MAX_TOTAL = 10 * 1024 * 1024
MAX_TEXT = 230_000
MAX_FIGURES = 8


def load_paths(paths):
    if len(paths) > MAX_FILES:
        raise ValueError("一次最多添加 32 个论文材料文件。")
    files = []
    total = 0
    for path in paths:
        with path.open("rb") as source:
            raw = source.read(min(MAX_FILE, MAX_TOTAL - total) + 1)
        total += len(raw)
        if len(raw) > MAX_FILE or total > MAX_TOTAL:
            raise ValueError(f"材料过大：{path.name}。单文件限 2 MiB，总计限 10 MiB。")
        files.append((path.name, raw))
    return files


def decode_files(items):
    if not isinstance(items, list) or len(items) > MAX_FILES:
        raise ValueError("materials 必须为最多 32 个文件的数组。")
    files = []
    total = 0
    for item in items:
        if not isinstance(item, dict) or not isinstance(item.get("base64"), str):
            raise ValueError("材料项须包含文件 name 和 base64。")
        encoded = item["base64"]
        if len(encoded) > 4 * ((MAX_FILE + 2) // 3):
            raise ValueError("单个材料文件不能超过 2 MiB。")
        raw = base64.b64decode(encoded, validate=True)
        total += len(raw)
        if total > MAX_TOTAL:
            raise ValueError("材料总计不能超过 10 MiB。")
        files.append((item.get("name"), raw))
    return files


def normalize(files):
    if not 1 <= len(files) <= MAX_FILES or sum(len(raw) for _, raw in files) > MAX_TOTAL:
        raise ValueError("请提供 1–32 个材料文件，总计不超过 10 MiB。")
    text, figures, manifest = {}, [], []
    names = set()
    for name, raw in files:
        if (not isinstance(name, str) or not 1 <= len(name) <= 180 or name in {".", ".."}
                or name.endswith((" ", ".")) or re.match(r"(?i)^(?:CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[1-9¹²³])(?:\.|$)", name)
                or any(c in name for c in ':*?"<>|') or re.search(r"[/\\\x00-\x1f]", name) or name.casefold() in names):
            raise ValueError(f"材料文件名无效或重复：{name}。请先为同名附件改名。")
        names.add(name.casefold())
        if not raw or len(raw) > MAX_FILE:
            raise ValueError(f"材料为空或超出 2 MiB：{name}。")
        suffix = Path(name).suffix.lower()
        if suffix in TEXT:
            try:
                decoded = raw.decode("utf-8-sig")
            except UnicodeDecodeError as exc:
                raise ValueError(f"请将文本保存为 UTF-8：{name}。") from exc
            if not decoded.strip() or "\x00" in decoded:
                raise ValueError(f"材料没有可读取的文本：{name}。")
            text[name] = (suffix, decoded.strip())
        elif suffix in IMAGES:
            valid = {
                ".png": raw.startswith(b"\x89PNG\r\n\x1a\n"),
                ".jpg": raw.startswith(b"\xff\xd8\xff"),
                ".jpeg": raw.startswith(b"\xff\xd8\xff"),
                ".webp": raw.startswith(b"RIFF") and raw[8:12] == b"WEBP",
            }
            if not valid[suffix]:
                raise ValueError(f"图像内容与扩展名不匹配：{name}。")
            if len(figures) == MAX_FIGURES:
                raise ValueError("一次最多提交 8 张结果图。")
            figures.append({"file": name, "image_data_url": f"data:{IMAGES[suffix]};base64," + base64.b64encode(raw).decode()})
        else:
            raise ValueError(f"不支持 {name}。请提供 Markdown、LaTeX、参考文献、表格或图片。")
        manifest.append({"file": name, "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()})

    primary = next((name for name, (kind, _) in text.items() if kind in MARKDOWN), None)
    if primary is None:
        primary = next((name for name, (kind, _) in text.items() if kind in LATEX), None)
    if primary is None:
        raise ValueError("至少需要一份论文正文：Markdown（.md）或 LaTeX（.tex）。")

    sections = [render(primary, *text[primary], primary=True)]
    sections.extend(render(name, kind, content) for name, (kind, content) in text.items() if name != primary)
    if figures:
        sections.append("## Supplied figures\n\n" + "\n".join(f"- {item['file']}" for item in figures))
    markdown = "\n\n".join(sections) + "\n"
    if len(markdown) > MAX_TEXT:
        raise ValueError("正文与文本附件合计超过 230,000 字符，请移除无关材料。")
    body = text[primary][1]
    title = re.search(r"(?m)^#\s+(.+)$|\\title\s*\{([^{}]+)\}", body)
    candidate = next((value.strip() for value in title.groups() if value), "") if title else ""
    return {"title": candidate or Path(primary).stem,
            "markdown": markdown, "figures": figures, "primary_file": primary, "materials": manifest}


def render(name, kind, content, *, primary=False):
    # Larger fences preserve literal LaTeX and arbitrary text, including nested code fences.
    if kind in MARKDOWN:
        return content if primary else f"## Supplement: {name}\n\n{content}"
    fence = "`" * max(3, 1 + max((len(run) for run in re.findall(r"`+", content)), default=0))
    syntax = "latex" if kind in LATEX else kind.lstrip(".")
    return f"## Source: {name}\n\n{fence}{syntax}\n{content}\n{fence}"
