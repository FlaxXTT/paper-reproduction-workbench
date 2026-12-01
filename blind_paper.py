"""Build an allowlisted methods view. Never give a model the original file to mask."""

import math
import re
import unicodedata
from decimal import Decimal


METHODS = re.compile(
    r"(?ix)^(?:materials?\s+and\s+methods?|(?:research\s+|study\s+)?methods?(?:ology)?"
    r"|experimental\s+(?:design|setup|protocol|methods?)|implementation(?:\s+details)?"
    r"|model\s+architecture|data\s+collection|evaluation\s+protocol|statistical\s+analysis\s+plan"
    r"|研究方法|方法学|材料与方法|方法|实验设计|实验设置|实验方法|实现细节|数据采集|评估方案)"
    r"(?:\s*[:：]\s*(?:overview|setup|protocol))?$"
)
HIDDEN = re.compile(r"(?i)\b(abstract|results?|discussion|conclusions?|findings|outcomes?|references|appendi[xc]|supplement)\b|摘要|结果|讨论|结论|参考文献|附录")
REPORTED = re.compile(
    r"(?i)\b(?:we (?:found|observed|achieved|obtained)|results? (?:show|indicate|suggest|demonstrate)|"
    r"(?:achiev\w*|obtain\w*|report\w*|observ\w*|yield\w*|measur\w*)\b.{0,60}\d|outperform\w*)\b"
    r"|结果表明|优于|实测|已达到|取得了"
)
RESOURCE = re.compile(
    r"https?://[^\s)>]+|\bwww\.[^\s)>]+|!?\[([^\]\n]*)\]\([^\n)]*\)|!?\[([^\]\n]*)\]\[[^\]\n]*\]"
    r"|\\(?:input|include|includegraphics|bibliography|cite\w*|href|url|ref|autoref|label)\s*(?:\[[^\]]*\])?\s*\{[^{}]*\}"
)
HEADING = re.compile(r"^\s*(#{1,6})\s+(.+?)\s*#*\s*$")
TEX_HEADING = re.compile(r"^\s*\\(section|subsection|subsubsection)\*?(?:\[[^\]]*\])?\{([^{}]+)\}\s*$")
NUMBERS = re.compile(r"(?<![A-Za-z0-9_.])[-+]?(?:\d+(?:\.\d+)?|\.\d+)(?:[eE][-+]?\d+)?(?![A-Za-z0-9_.])")


def withhold_values(text, plan):
    hidden = set()
    for target in plan["targets"]:
        expected = Decimal(str(target["expected"]))
        hidden.add(expected)
        if target["metric"] == "accuracy":
            hidden.add(expected * 100)

    def replace(match):
        token = match.group()
        if len(token) > 32:
            return "[withheld]"
        return "[value withheld]" if Decimal(token) in hidden else token

    return NUMBERS.sub(replace, text)


def clean_line(line):
    line = RESOURCE.sub(lambda match: (match[1] or match[2] or "") + " [reference withheld]"
                        if match[1] is not None or match[2] is not None else "[reference withheld]", line)
    return re.sub(r"\\[A-Za-z]+\{[^{}]*\}", "", line) if line.lstrip().startswith("\\") else line


def methods_view(source, plan):
    source = unicodedata.normalize("NFKC", source)
    source = re.sub(r"(?is)<!--.*?(?:-->|$)|\\begin\{(?:abstract|figure\*?|table\*?|comment)\}.*?(?:\\end\{(?:abstract|figure\*?|table\*?|comment)\}|$)", "", source)
    lines = source.splitlines()
    method_level = blocked = None
    fenced = False
    kept = []
    for index, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith(("```", "~~~")):
            fenced = not fenced
            continue
        if fenced:
            continue
        match, tex = HEADING.fullmatch(line), TEX_HEADING.fullmatch(line)
        numbered = re.fullmatch(r"\s*(\d+(?:\.\d+)*\.?)\s+([A-Za-z一-鿿][^.!?]{0,75})\s*", line)
        setext = (index + 1 < len(lines) and len(stripped) < 80 and stripped
                  and re.fullmatch(r"\s*(=+|-{2,})\s*", lines[index + 1]))
        if match:
            level, heading = len(match[1]), match[2]
        elif tex:
            level, heading = ("section", "subsection", "subsubsection").index(tex[1]) + 1, tex[2]
        elif numbered and (METHODS.fullmatch(numbered[2]) or HIDDEN.search(numbered[2])):
            level, heading = numbered[1].rstrip(".").count(".") + 1, numbered[2]
        elif setext:
            level, heading = (1 if "=" in lines[index + 1] else 2), stripped
        elif len(stripped) < 80 and (METHODS.fullmatch(stripped) or HIDDEN.fullmatch(stripped)):
            level, heading = 1, stripped
        else:
            heading = None
        if heading is not None:
            heading = re.sub(r"^\s*\d+(?:\.\d+)*[.\s]+", "", heading).strip()
            if method_level is not None and level <= method_level:
                method_level, blocked = None, None
            if blocked is not None and level <= blocked:
                blocked = None
            if HIDDEN.search(heading):
                blocked = level
            elif METHODS.fullmatch(heading) and blocked is None:
                method_level = level if method_level is None else method_level
                kept.append("## " + heading)
            elif method_level is not None and blocked is None:
                kept.append("### " + clean_line(heading))
            continue
        if method_level is None or blocked is not None or not stripped or stripped.startswith(("%", "|", "![", "<")):
            continue
        if re.match(r"(?i)^(?:figure|fig\.|table|图|表)\s*\d", stripped) or REPORTED.search(stripped):
            continue
        if re.match(r"(?i)^\[[^\]]+\]:|^doi\s*:|^10\.\d{4,9}/", stripped):
            continue
        if re.fullmatch(r"[-=]+\s*", stripped):
            continue
        if "%" in line and "\\begin{document}" in source:
            line = re.split(r"(?<!\\)%", line, maxsplit=1)[0]
        kept.append(clean_line(line))
    if not any(line.strip() and not line.startswith("#") for line in kept):
        raise ValueError("无法安全识别方法章节。请提供有明确 Methods/Methodology/研究方法标题的正文。")
    return {"markdown": withhold_values("\n\n".join(kept), plan), "figures": [], "visibility": "methods_only"}


def blind_targets(plan):
    return {"targets": [{"id": f"claim_{index:02d}", "metric": target["metric"]}
                        for index, target in enumerate(plan["targets"], 1)]}


def blind_execution_plan(plan):
    from reproduction_evidence import execution_plan

    context = execution_plan(plan)
    for key in ("dataset_ref", "environment_ref", "split", "command"):
        values = context[key] if isinstance(context[key], list) else [context[key]]
        if any(
            re.search(r"(?i)(?:https?://|www\.|10\.\d{4,9}/|(?:^|[/_.-])(?:results?|abstract|test[-_]labels|answer[-_]key)(?:[/_.-]|$))", value)
            or REPORTED.search(value) for value in values
        ):
            raise ValueError("盲态执行计划的资源/命令可能暴露结果；请用执行器自己的不透明标识引用数据、环境和命令。")
    return context


def safe_repairs(context, candidate_sources=()):
    """Return predeclared diagnostic actions, never model prose or revealed feedback."""
    issues = context.get("issues", []) if context else []
    actions = set()
    locations = []
    role_checks = {
        "method": "Reconcile the implementation's algorithm, transformations and assumptions with the allowed methodology.",
        "experiment": "Recheck split selection, preprocessing order and execution settings against the locked protocol.",
        "result": "Audit output aggregation, units and sample coverage without targeting a particular observed value.",
        "triage": "Recheck the exact steps and conventions in the allowed methodology, including documentation of what was run.",
    }
    for number, issue in enumerate(issues, 1):
        assertion = issue.get("assertion") or ""
        if assertion.endswith(":samples"):
            actions.add("Check that every required sample in the locked dataset split is processed exactly once.")
        elif assertion.endswith(":reported"):
            actions.add("Derive the reported statistic from the actual raw outputs of this execution.")
        elif assertion.endswith(":replay") or assertion.startswith("verifier:"):
            actions.add("Check deterministic execution and archive a clean, repeatable source snapshot and raw output.")
        elif assertion.startswith("runner:"):
            actions.add("Verify the pinned inputs, command, environment and fresh execution evidence.")
        elif issue.get("role") in role_checks:
            actions.add(role_checks[issue["role"]])
        else:
            actions.add("Recheck the implementation against the supplied method and the locked execution protocol.")
        # A candidate source path is usable in a blind repair: it names the runner's own
        # output, rather than a result, observed value, or free-form reviewer conclusion.
        for ref in issue.get("evidence", []):
            if not isinstance(ref, dict) or not re.fullmatch(r"candidate-\d+\.json", str(ref.get("file", ""))):
                continue
            path = str(ref.get("pointer", "")).removeprefix("/artifacts/code/")
            if path == ref.get("pointer") or not re.fullmatch(r"[A-Za-z0-9_.~-]{1,180}", path):
                continue
            source = path.replace("~1", "/").replace("~0", "~")
            if source not in candidate_sources:
                continue
            locations.append({"issue_id": f"check_{number:03d}", "candidate_source": source})
            break
    ids = [f"check_{i:03d}" for i, _ in enumerate(issues, 1)]
    return {"actions": sorted(actions), "issue_ids": ids, "source_locations": locations}
