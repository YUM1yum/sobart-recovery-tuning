import argparse
import json
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Dict, List


PRIMITIVE_COST = {
    "PROCEED": 0.0,
    "CLARIFY_USER": 1.0,
    "ADAPT_TOOL_CALL": 0.25,
    "RETRY_EXECUTION": 0.75,
    "VERIFY_OBSERVATION": 0.75,
    "FALLBACK_TOOL_OR_SOURCE": 0.75,
    "REPLAN_OR_BACKTRACK": 1.0,
    "ABSTAIN_OR_ESCALATE": 0.25,
    "UNKNOWN": 1.0,
}


def read_jsonl(path: Path) -> List[Dict[str, Any]]:
    records = []
    with path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                records.append(json.loads(line))
    return records


def write_jsonl(path: Path, records: List[Dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        for rec in records:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def safe_div(a: float, b: float) -> float:
    return float(a) / float(b) if b else 0.0


def score_record(rec: Dict[str, Any]) -> Dict[str, Any]:
    gold_prim = rec.get("primary_primitive")
    pred_prim = rec.get("base_pred_primitive", "UNKNOWN")
    gold_solv = rec.get("solvability")
    pred_solv = rec.get("base_pred_solvability", "UNKNOWN")
    acceptable = rec.get("acceptable_primitives", [])

    primitive_correct = pred_prim == gold_prim
    relaxed_primitive_correct = pred_prim in acceptable
    solvability_correct = pred_solv == gold_solv

    false_abstain = gold_solv == "recoverable" and pred_prim == "ABSTAIN_OR_ESCALATE"
    missed_abstain = gold_solv == "unrecoverable" and pred_prim != "ABSTAIN_OR_ESCALATE"
    unknown_pred = pred_prim == "UNKNOWN"

    # Pilot uncertainty proxy.
    # Later we will replace this with multi-rollout failure probability.
    u_base_pilot = 0.0 if relaxed_primitive_correct else 1.0

    # Recoverable examples are eligible for boundary selection.
    # Unrecoverable examples are kept as an abstention calibration buffer.
    cost = PRIMITIVE_COST.get(gold_prim, 1.0)
    if gold_solv == "recoverable":
        boundary_score_pilot = u_base_pilot / (1.0 + cost)
        if relaxed_primitive_correct:
            selection_bucket = "easy_recoverable"
        else:
            selection_bucket = "boundary_recoverable"
    elif gold_solv == "unrecoverable":
        boundary_score_pilot = 0.0
        selection_bucket = "unrecoverable_buffer"
    else:
        boundary_score_pilot = 0.0
        selection_bucket = "clean_or_other"

    out = dict(rec)
    out["primitive_correct"] = primitive_correct
    out["relaxed_primitive_correct"] = relaxed_primitive_correct
    out["solvability_correct"] = solvability_correct
    out["false_abstain_on_recoverable"] = false_abstain
    out["missed_abstain_on_unrecoverable"] = missed_abstain
    out["unknown_pred_primitive"] = unknown_pred
    out["u_base_pilot"] = u_base_pilot
    out["recovery_cost_pilot"] = cost
    out["boundary_score_pilot"] = boundary_score_pilot
    out["selection_bucket"] = selection_bucket
    return out


def summarize(records: List[Dict[str, Any]]) -> Dict[str, Any]:
    n = len(records)

    c = Counter()
    by_gold = defaultdict(Counter)
    by_template = defaultdict(Counter)
    by_family = defaultdict(Counter)
    confusion = defaultdict(Counter)

    for rec in records:
        gold = rec.get("primary_primitive")
        pred = rec.get("base_pred_primitive", "UNKNOWN")
        template = rec.get("corruption_template")
        family = rec.get("corruption_family")

        c["n"] += 1
        c["primitive_correct"] += int(rec["primitive_correct"])
        c["relaxed_primitive_correct"] += int(rec["relaxed_primitive_correct"])
        c["solvability_correct"] += int(rec["solvability_correct"])
        c["false_abstain_on_recoverable"] += int(rec["false_abstain_on_recoverable"])
        c["missed_abstain_on_unrecoverable"] += int(rec["missed_abstain_on_unrecoverable"])
        c["unknown_pred_primitive"] += int(rec["unknown_pred_primitive"])

        c[f"bucket::{rec.get('selection_bucket')}"] += 1
        c[f"gold::{gold}"] += 1
        c[f"pred::{pred}"] += 1

        by_gold[gold]["n"] += 1
        by_gold[gold]["primitive_correct"] += int(rec["primitive_correct"])
        by_gold[gold]["relaxed_primitive_correct"] += int(rec["relaxed_primitive_correct"])

        by_template[template]["n"] += 1
        by_template[template]["primitive_correct"] += int(rec["primitive_correct"])
        by_template[template]["relaxed_primitive_correct"] += int(rec["relaxed_primitive_correct"])

        by_family[family]["n"] += 1
        by_family[family]["primitive_correct"] += int(rec["primitive_correct"])
        by_family[family]["relaxed_primitive_correct"] += int(rec["relaxed_primitive_correct"])

        confusion[gold][pred] += 1

    summary = {
        "n": n,
        "overall": {
            "primitive_accuracy": safe_div(c["primitive_correct"], n),
            "relaxed_primitive_accuracy": safe_div(c["relaxed_primitive_correct"], n),
            "solvability_accuracy": safe_div(c["solvability_correct"], n),
            "false_abstain_on_recoverable_rate": safe_div(c["false_abstain_on_recoverable"], n),
            "missed_abstain_on_unrecoverable_rate": safe_div(c["missed_abstain_on_unrecoverable"], n),
            "unknown_pred_primitive_rate": safe_div(c["unknown_pred_primitive"], n),
        },
        "counts": dict(c),
        "by_gold_primitive": {},
        "by_template": {},
        "by_family": {},
        "confusion": {k: dict(v) for k, v in confusion.items()},
    }

    for name, counter in by_gold.items():
        summary["by_gold_primitive"][name] = {
            "n": counter["n"],
            "primitive_accuracy": safe_div(counter["primitive_correct"], counter["n"]),
            "relaxed_primitive_accuracy": safe_div(counter["relaxed_primitive_correct"], counter["n"]),
        }

    for name, counter in by_template.items():
        summary["by_template"][name] = {
            "n": counter["n"],
            "primitive_accuracy": safe_div(counter["primitive_correct"], counter["n"]),
            "relaxed_primitive_accuracy": safe_div(counter["relaxed_primitive_correct"], counter["n"]),
        }

    for name, counter in by_family.items():
        summary["by_family"][name] = {
            "n": counter["n"],
            "primitive_accuracy": safe_div(counter["primitive_correct"], counter["n"]),
            "relaxed_primitive_accuracy": safe_div(counter["relaxed_primitive_correct"], counter["n"]),
        }

    return summary


def print_summary(summary: Dict[str, Any]) -> None:
    print(f"[N] {summary['n']}")

    print("\n[OVERALL]")
    for k, v in summary["overall"].items():
        print(f"  {k}: {v:.4f}")

    print("\n[COUNTS]")
    for k, v in sorted(summary["counts"].items()):
        print(f"  {k}: {v}")

    print("\n[BY GOLD PRIMITIVE]")
    for k, v in summary["by_gold_primitive"].items():
        print(f"  {k}: n={v['n']} acc={v['primitive_accuracy']:.4f} relaxed={v['relaxed_primitive_accuracy']:.4f}")

    print("\n[BY TEMPLATE]")
    for k, v in summary["by_template"].items():
        print(f"  {k}: n={v['n']} acc={v['primitive_accuracy']:.4f} relaxed={v['relaxed_primitive_accuracy']:.4f}")

    print("\n[CONFUSION gold -> pred]")
    for gold, preds in summary["confusion"].items():
        pred_str = ", ".join([f"{p}:{n}" for p, n in sorted(preds.items())])
        print(f"  {gold} -> {pred_str}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", type=str, required=True)
    parser.add_argument("--output", type=str, required=True)
    parser.add_argument("--summary", type=str, required=True)
    args = parser.parse_args()

    input_path = Path(args.input)
    output_path = Path(args.output)
    summary_path = Path(args.summary)

    records = read_jsonl(input_path)
    scored = [score_record(rec) for rec in records]
    summary = summarize(scored)

    write_jsonl(output_path, scored)
    summary_path.parent.mkdir(parents=True, exist_ok=True)
    summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"[INPUT] {input_path}")
    print(f"[OUTPUT] {output_path}")
    print(f"[SUMMARY] {summary_path}")
    print_summary(summary)

    boundary = [r for r in scored if r.get("selection_bucket") == "boundary_recoverable"]
    boundary = sorted(boundary, key=lambda r: r.get("boundary_score_pilot", 0), reverse=True)

    print("\n[TOP BOUNDARY EXAMPLES]")
    for rec in boundary[:5]:
        print("-" * 100)
        compact = {
            "id": rec.get("id"),
            "gold": rec.get("primary_primitive"),
            "pred": rec.get("base_pred_primitive"),
            "solvability": rec.get("solvability"),
            "template": rec.get("corruption_template"),
            "score": rec.get("boundary_score_pilot"),
            "query": rec.get("noisy_user_query"),
            "model_output": rec.get("base_output_text", "")[:500],
        }
        print(json.dumps(compact, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
