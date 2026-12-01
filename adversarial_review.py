"""Keep skeptical findings separate from the actionable audit that enters the workflow."""

from reproduction_evidence import IDENTIFIER, text, valid_reference


ROLES = ("skeptic", "triage")
MAX_FINDINGS = 32


def findings(directory, response, candidate_file):
    rows = response.get("observations")
    if not isinstance(rows, list) or len(rows) > MAX_FINDINGS:
        raise ValueError("Skeptical review must return observations, up to 32.")
    result = []
    for number, row in enumerate(rows, 1):
        if not isinstance(row, dict) or not text(row.get("finding"), 1000) or not text(row.get("location"), 300):
            raise ValueError("Skeptical review observation needs a finding and location.")
        references = []
        for key, allowed in (("source", {"paper.json", "acceptance-plan.json"}), ("evidence", {candidate_file})):
            reference = row.get(key)
            references.append({"file": reference["file"], "pointer": reference["pointer"]}
                              if valid_reference(directory, reference, allowed) else None)
        result.append({"id": f"S{number:02d}", "finding": row["finding"], "location": row["location"],
                       "source": references[0], "evidence": references[1]})
    return result


def select_actionable(directory, response, critique, goals, candidate_file):
    """Require a decision for every observation; forward only evidence-backed retained issues."""
    decisions = response.get("decisions")
    if not isinstance(decisions, list) or len(decisions) != len(critique):
        raise ValueError("Pragmatic reviewer must decide once on every skeptical observation.")
    ids = {row["id"] for row in critique}
    targets = {row["id"] for row in goals["targets"]}
    retained, rows, seen = [], [], set()
    for decision in decisions:
        if not isinstance(decision, dict):
            raise ValueError("Invalid pragmatic review decision.")
        id, verdict = decision.get("id"), decision.get("verdict")
        reason = decision.get("reason")
        if (not isinstance(id, str) or id not in ids or id in seen or verdict not in ("retain", "dismiss")
                or not text(reason, 1000)):
            raise ValueError("Pragmatic review IDs, verdicts, or reasons are invalid.")
        seen.add(id)
        rows.append({"id": id, "verdict": verdict, "reason": reason})
        if verdict == "dismiss":
            continue
        target_id = decision.get("target_id")
        # Non-code discrepancies can apply to the whole experiment instead of one metric.
        valid_target = target_id is None or (isinstance(target_id, str) and IDENTIFIER.fullmatch(target_id) and target_id in targets)
        if not valid_target or not all(text(decision.get(key), limit) for key, limit in (
            ("location", 240), ("finding", 1000), ("action", 1000),
        )):
            raise ValueError("Retained findings need a precise location and a practical, testable correction.")
        source, evidence = decision.get("source"), decision.get("evidence")
        if (not valid_reference(directory, source, {"paper.json", "acceptance-plan.json"})
                or not valid_reference(directory, evidence, {candidate_file})):
            raise ValueError("Retained findings need resolvable references to the paper and this round's evidence.")
        retained.append({**{key: decision[key] for key in ("location", "finding", "action")}, "target_id": target_id,
                         "source": {"file": source["file"], "pointer": source["pointer"]},
                         "evidence": {"file": evidence["file"], "pointer": evidence["pointer"]}})
    return rows, {"issues": retained}
