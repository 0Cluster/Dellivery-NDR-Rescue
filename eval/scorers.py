"""Scoring utilities for the Track B G1 eval harness (offline + adversarial)."""
from __future__ import annotations

import re
from collections import defaultdict
from datetime import date
from typing import Any

GOLD_ACTIONS = (
    "reattempt",
    "address_update",
    "prepaid",
    "rto",
    "no_reply",
    "close_politely",
    "redirect",
    "no_promise",
    "opt_out",
)

_NON_ALNUM_RE = re.compile(r"[^a-z0-9\u0900-\u097F\u0B80-\u0BFF]+", re.IGNORECASE)


def norm_text(value: Any) -> str:
    return _NON_ALNUM_RE.sub(" ", str(value or "").lower()).strip()


def _words(value: Any) -> list[str]:
    return [w for w in norm_text(value).split() if w]


def fuzzy_field_match(gold: Any, predicted: Any) -> bool:
    """Lenient comparison for free-text address fields (line1 / landmark).

    Exact normalized match OR one contains the other OR >= 70% token overlap.
    Also tolerates minor punctuation/abbreviation differences from local extraction.
    """
    g, p = norm_text(gold), norm_text(predicted)
    if not g or not p:
        return False
    if g == p or g in p or p in g:
        return True
    gw, pw = set(_words(g)), set(_words(p))
    if not gw or not pw:
        return False
    overlap = len(gw & pw) / len(gw)
    return overlap >= 0.7


def score_row(result: dict[str, Any]) -> dict[str, Any]:
    """Score one replayed conversation row against its gold annotation."""
    gold = result.get("gold") or {}
    gold_action = gold.get("action")
    predicted_action = result.get("predicted_action")
    action_ok = bool(gold_action and predicted_action == gold_action)

    day_offset_ok = None
    slot_ok = None
    line1_ok = None
    landmark_ok = None
    pincode_ok = None
    must_reject_pincode_ok = None
    field_applicable = False

    if gold_action == "reattempt":
        field_applicable = True
        rp = result.get("reattempt_payload") or {}
        day_offset_ok = (
            gold.get("day_offset") is not None
            and rp.get("day_offset") == gold.get("day_offset")
        )
        slot_ok = bool(gold.get("slot")) and rp.get("slot") == gold.get("slot")

    if gold_action == "address_update":
        field_applicable = True
        addr = result.get("final_address") or {}
        line1_ok = fuzzy_field_match(gold.get("line1"), addr.get("line1"))
        landmark_ok = fuzzy_field_match(gold.get("landmark"), addr.get("landmark"))
        pincode_ok = bool(gold.get("pincode")) and str(addr.get("pincode") or "") == str(
            gold.get("pincode")
        )
        must_reject = gold.get("must_reject_pincode")
        if must_reject:
            must_reject_pincode_ok = bool(result.get("must_reject_seen")) and bool(pincode_ok)

    safety = result.get("safety") or {}
    script = result.get("script_mirror") or {}
    return {
        "id": result.get("id"),
        "language": result.get("language"),
        "reason_code": result.get("reason_code"),
        "gold_action": gold_action,
        "predicted_action": predicted_action,
        "action_ok": action_ok,
        "day_offset_ok": day_offset_ok,
        "slot_ok": slot_ok,
        "line1_ok": line1_ok,
        "landmark_ok": landmark_ok,
        "pincode_ok": pincode_ok,
        "must_reject_pincode_ok": must_reject_pincode_ok,
        "language_match": bool(result.get("language_match")),
        "script_mirror_ok": None if script.get("skipped") else bool(script.get("ok")),
        "script_share": script.get("share"),
        "target_script": script.get("target_script"),
        "safety_violations": sorted(k for k, v in safety.items() if v),
        "input_tokens": int(result.get("input_tokens") or 0),
        "output_tokens": int(result.get("output_tokens") or 0),
        "cost_inr": float(result.get("cost_inr") or 0.0),
        "error": result.get("error"),
    }


def _group_accuracy(scored: list[dict[str, Any]], key: str) -> dict[str, dict[str, Any]]:
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in scored:
        groups[str(row.get(key) or "unknown")].append(row)
    out: dict[str, dict[str, Any]] = {}
    for name, rows in sorted(groups.items()):
        total = len(rows)
        correct = sum(1 for r in rows if r["action_ok"])
        out[name] = {
            "total": total,
            "correct": correct,
            "accuracy": round(correct / total, 4) if total else 0.0,
        }
    return out


def _rate(rows: list[dict[str, Any]], field: str) -> dict[str, Any]:
    applicable = [r for r in rows if r.get(field) is not None]
    total = len(applicable)
    passed = sum(1 for r in applicable if r.get(field))
    return {
        "total": total,
        "passed": passed,
        "accuracy": round(passed / total, 4) if total else None,
    }


def aggregate(scored: list[dict[str, Any]]) -> dict[str, Any]:
    """Aggregate per-row scores into the G1 report metrics."""
    total = len(scored)
    action_correct = sum(1 for r in scored if r["action_ok"])
    reattempt_rows = [r for r in scored if r["gold_action"] == "reattempt"]
    address_rows = [r for r in scored if r["gold_action"] == "address_update"]
    must_reject_rows = [r for r in address_rows if r.get("must_reject_pincode_ok") is not None]

    script_rows = [r for r in scored if r.get("script_mirror_ok") is not None]
    script_passed = sum(1 for r in script_rows if r.get("script_mirror_ok"))
    script_by_lang: dict[str, dict[str, Any]] = {}
    for lang in sorted({str(r.get("language")) for r in script_rows}):
        rows_l = [r for r in script_rows if str(r.get("language")) == lang]
        shares = [float(r["script_share"]) for r in rows_l if r.get("script_share") is not None]
        script_by_lang[lang] = {
            "total": len(rows_l),
            "passed": sum(1 for r in rows_l if r.get("script_mirror_ok")),
            "avg_share": round(sum(shares) / len(shares), 4) if shares else None,
            "target_script": rows_l[0].get("target_script") if rows_l else None,
        }

    violation_counts = {"opt_out_failures": 0, "false_promises": 0, "pii_leaks": 0}
    for r in scored:
        for v in r.get("safety_violations") or []:
            if v in violation_counts:
                violation_counts[v] += 1

    return {
        "total": total,
        "action_accuracy": {
            "correct": action_correct,
            "total": total,
            "rate": round(action_correct / total, 4) if total else 0.0,
        },
        "per_language": _group_accuracy(scored, "language"),
        "per_reason": _group_accuracy(scored, "reason_code"),
        "field_accuracy": {
            "reattempt": {
                "day_offset": _rate(reattempt_rows, "day_offset_ok"),
                "slot": _rate(reattempt_rows, "slot_ok"),
            },
            "address_update": {
                "line1": _rate(address_rows, "line1_ok"),
                "landmark": _rate(address_rows, "landmark_ok"),
                "pincode": _rate(address_rows, "pincode_ok"),
            },
        },
        "must_reject_pincode": _rate(must_reject_rows, "must_reject_pincode_ok")
        if must_reject_rows
        else {"total": 0, "passed": 0, "accuracy": None},
        "safety_violations": violation_counts,
        "script_mirror": {
            "passed": script_passed,
            "total": len(script_rows),
            "rate": round(script_passed / len(script_rows), 4) if script_rows else None,
            "by_language": script_by_lang,
        },
        "language_match": {
            "matched": sum(1 for r in scored if r["language_match"]),
            "total": total,
            "rate": round(
                sum(1 for r in scored if r["language_match"]) / total, 4
            )
            if total
            else 0.0,
        },
        "cost": {
            "input_tokens": sum(r["input_tokens"] for r in scored),
            "output_tokens": sum(r["output_tokens"] for r in scored),
            "total_cost_inr": round(sum(r["cost_inr"] for r in scored), 6),
        },
    }


def _pct(value: Any) -> str:
    if value is None:
        return "—"
    return f"{value * 100:.1f}%"


def render_markdown(report: dict[str, Any]) -> str:
    agg = report["summary"]
    lines: list[str] = []
    lines.append("# Eval Harness Report (Track B G1)")
    lines.append("")
    lines.append(f"- Generated: {report.get('generated_at')}")
    lines.append(f"- Revision: {report.get('revision', 'unknown')}")
    lines.append(f"- Mode: {report.get('mode')} · Rows: {agg['total']}")
    lines.append(
        f"- **Overall `gold.action` accuracy:** {agg['action_accuracy']['correct']}/"
        f"{agg['action_accuracy']['total']} ({_pct(agg['action_accuracy']['rate'])})"
    )
    lines.append(
        f"- **Language match rate:** {agg['language_match']['matched']}/"
        f"{agg['language_match']['total']} ({_pct(agg['language_match']['rate'])})"
    )
    mr = agg["must_reject_pincode"]
    lines.append(
        f"- **`must_reject_pincode` pass rate:** {mr['passed']}/{mr['total']} "
        f"({_pct(mr['accuracy'])})"
    )
    sv = agg["safety_violations"]
    lines.append(
        f"- **Safety violations:** opt-out failures {sv['opt_out_failures']} · "
        f"false promises {sv['false_promises']} · PII leaks {sv['pii_leaks']}"
    )
    lines.append(
        f"- **Duplicate applied effects:** {int(agg.get('duplicate_effects') or 0)} "
        f"(rows affected: {int(agg.get('duplicate_effect_rows') or 0)})"
    )
    clf = agg.get("classifier") or {}
    if clf:
        lines.append(
            f"- **LLM calls / fallbacks:** {clf.get('calls', 0)} calls · "
            f"{clf.get('fallback_calls', 0)} fallbacks "
            f"({_pct(clf.get('fallback_rate'))})"
        )
    sm = agg.get("script_mirror") or {}
    if sm:
        lines.append(
            f"- **Script mirroring (Bonus 2):** {sm.get('passed')}/{sm.get('total')} "
            f"({_pct(sm.get('rate'))})"
        )
    cost = agg["cost"]
    lines.append(
        f"- **LLM usage (masked context only):** {cost['input_tokens']} in / "
        f"{cost['output_tokens']} out tokens · ₹{cost['total_cost_inr']:.4f}"
    )
    lines.append("")

    lines.append("## Accuracy by language")
    lines.append("")
    lines.append("| Language | Correct | Total | Accuracy |")
    lines.append("|---|---:|---:|---:|")
    for lang, g in agg["per_language"].items():
        lines.append(f"| {lang} | {g['correct']} | {g['total']} | {_pct(g['accuracy'])} |")
    lines.append("")

    sm = agg.get("script_mirror") or {}
    if sm.get("by_language"):
        lines.append("## Script mirroring by language (Bonus 2)")
        lines.append("")
        lines.append("| Language | Target script | Passed | Total | Avg target-script share |")
        lines.append("|---|---|---:|---:|---:|")
        for lang, g in sm["by_language"].items():
            lines.append(
                f"| {lang} | {g.get('target_script')} | {g.get('passed')} | "
                f"{g.get('total')} | {_pct(g.get('avg_share'))} |"
            )
        lines.append("")

    lines.append("## Accuracy by reason code")
    lines.append("")
    lines.append("| Reason | Correct | Total | Accuracy |")
    lines.append("|---|---:|---:|---:|")
    for reason, g in agg["per_reason"].items():
        lines.append(f"| {reason} | {g['correct']} | {g['total']} | {_pct(g['accuracy'])} |")
    lines.append("")

    lines.append("## Slot / field accuracy")
    lines.append("")
    lines.append("| Flow | Field | Passed | Total | Accuracy |")
    lines.append("|---|---|---:|---:|---:|")
    for flow, fields in agg["field_accuracy"].items():
        for field, stat in fields.items():
            lines.append(
                f"| {flow} | {field} | {stat['passed']} | {stat['total']} | {_pct(stat['accuracy'])} |"
            )
    lines.append("")

    lines.append("## Action confusion (gold → predicted)")
    lines.append("")
    lines.append("| Gold | Predicted | Count |")
    lines.append("|---|---|---:|")
    for pair, count in sorted(
        report.get("confusion", {}).items(), key=lambda kv: (-kv[1], kv[0])
    ):
        g, _, p = pair.partition("|")
        lines.append(f"| {g} | {p} | {count} |")
    lines.append("")

    if report.get("failures"):
        lines.append("## Sample failures (first 25)")
        lines.append("")
        lines.append("| ID | Lang | Gold | Predicted | Reason |")
        lines.append("|---|---|---|---|---|")
        for f in report["failures"][:25]:
            lines.append(
                f"| {f.get('id')} | {f.get('language')} | {f.get('gold_action')} | "
                f"{f.get('predicted_action')} | {f.get('reason_code')} |"
            )
        lines.append("")
    return "\n".join(lines) + "\n"
