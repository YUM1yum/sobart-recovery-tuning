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


def get_pred_primitive(rec: Dict[str, Any]) -> str:
    return rec.get("pred_primitive") or rec.get("base_pred_primitive") or "UNKNOWN"


def get_pred_solvability(rec: Dict[str, Any]) -> str:
    return rec.get("pred_solvability") or rec.get("base_pred_solvability") or "UNKNOWN"


def compute_pred_based_bucket(gold_solv: str, relaxed_correct: bool) -> str:
    if gold_solv == "recoverable":
        return "easy_recoverable" if relaxed_correct else "boundary_recoverable"
    if gold_solv == "unrecoverable":
        return "unrecoverable_buffer"
    return "clean_or_other"


def score_record(rec: Dict[str, Any], preserve_base_bucket: bool = True) -> Dict[str, Any]:
    gold_prim = rec.get("primary_primitive")
    pred_prim = get_pred_primitive(rec)
    gold_solv = rec.get("solvability")
    pred_solv = get_pred_solvability(rec)
    acceptable = rec.get("acceptable_primitives", [])

    primitive_correct = pred_prim == gold_prim
    relaxed_primitive_correct = pred_prim in acceptable
    solvability_correct = pred_solv == gold_solv

    false_abstain = gold_solv == "recoverable" and pred_prim == "ABSTAIN_OR_ESCALATE"
    missed_abstain = gold_solv == "unrecoverable" and pred_prim != "ABSTAIN_OR_ESCALATE"
    unknown_pred = pred_prim == "UNKNOWN"

    pred_based_bucket = compute_pred_based_bucket(gold_solv, relaxed_primitive_correct)

    # For fair evaluation, keep Step 3 base-defined bucket.
    base_bucket = rec.get("base_selection_bucket") or rec.get("selection_bucket") or pred_based_bucket
    eval_bucket = base_bucket if preserve_base_bucket else pred_based_bucket

    cost = PRIMITIVE_COST.get(gold_prim, 1.0)

    out = dict(rec)
    out["eval_pred_primitive"] = pred_prim
    out["eval_pred_solvability"] = pred_solv
    out["primitive_correct"] = primitive_correct
    out["relaxed_primitive_correct"] = relaxed_primitive_correct
    out["solvability_correct"] = solvability_correct
    out["false_abstain_on_recoverable"] = false_abstain
    out["missed_abstain_on_unrecoverable"] = missed_abstain
    out["unknown_pred_primitive"] = unknown_pred
    out["pred_based_selection_bucket"] = pred_based_bucket
    out["base_selection_bucket"] = base_bucket
    out["eval_selection_bucket"] = eval_bucket
    out["recovery_cost_pilot"] = cost
    return out


def summarize(records: List[Dict[str, Any]]) -> Dict[str, Any]:
    n = len(records)

    c = Counter()
    by_gold = defaultdict(Counter)
    by_template = defaultdict(Counter)
    by_family = defaultdict(Counter)
    by_base_bucket = defaultdict(Counter)
    by_eval_bucket = defaultdict(Counter)
    confusion = defaultdict(Counter)

    for rec in records:
        gold = rec.get("primary_primitive")
        pred = rec.get("eval_pred_primitive", "UNKNOWN")
        template = rec.get("corruption_template")
        family = rec.get("corruption_family")
        base_bucket = rec.get("base_selection_bucket")
        eval_bucket = rec.get("eval_selection_bucket")

        c["n"] += 1
        c["primitive_correct"] += int(rec["primitive_correct"])
        c["relaxed_primitive_correct"] += int(rec["relaxed_primitive_correct"])
        c["solvability_correct"] += int(rec["solvability_correct"])
        c["false_abstain_on_recoverable"] += int(rec["false_abstain_on_recoverable"])
        c["missed_abstain_on_unrecoverable"] += int(rec["missed_abstain_on_unrecoverable"])
        c["unknown_pred_primitive"] += int(rec["unknown_pred_primitive"])

        c[f"base_bucket::{base_bucket}"] += 1
        c[f"eval_bucket::{eval_bucket}"] += 1
        c[f"gold::{gold}"] += 1
        c[f"pred::{pred}"] += 1

        for group_counter in [by_gold[gold], by_template[template], by_family[family], by_base_bucket[base_bucket], by_eval_bucket[eval_bucket]]:
            group_counter["n"] += 1
            group_counter["primitive_correct"] += int(rec["primitive_correct"])
            group_counter["relaxed_primitive_correct"] += int(rec["relaxed_primitive_correct"])
            group_counter["solvability_correct"] += int(rec["solvability_correct"])

        confusion[gold][pred] += 1

    def group_summary(counter_dict):
        out = {}
        for name, counter in counter_dict.items():
            out[name] = {
                "n": counter["n"],
                "primitive_accuracy": safe_div(counter["primitive_correct"], counter["n"]),
                "relaxed_primitive_accuracy": safe_div(counter["relaxed_primitive_correct"], counter["n"]),
                "solvability_accuracy": safe_div(counter["solvability_correct"], counter["n"]),
            }
        return out

    summary = {
        "n": n,
        "method_name": records[0].get("method_name", "UNKNOWN") if records else "UNKNOWN",
        "overall": {
            "primitive_accuracy": safe_div(c["primitive_correct"], n),
            "relaxed_primitive_accuracy": safe_div(c["relaxed_primitive_correct"], n),
            "solvability_accuracy": safe_div(c["solvability_correct"], n),
            "false_abstain_on_recoverable_rate": safe_div(c["false_abstain_on_recoverable"], n),
            "missed_abstain_on_unrecoverable_rate": safe_div(c["missed_abstain_on_unrecoverable"], n),
            "unknown_pred_primitive_rate": safe_div(c["unknown_pred_primitive"], n),
        },
        "counts": dict(c),
        "by_gold_primitive": group_summary(by_gold),
        "by_template": group_summary(by_template),
        "by_family": group_summary(by_family),
        "by_base_selection_bucket": group_summary(by_base_bucket),
        "by_eval_selection_bucket": group_summary(by_eval_bucket),
        "confusion": {k: dict(v) for k, v in confusion.items()},
    }

    return summary


def print_summary(summary: Dict[str, Any]) -> None:
    print(f"[METHOD] {summary.get('method_name')}")
    print(f"[N] {summary['n']}")

    print("\n[OVERALL]")
    for k, v in summary["overall"].items():
        print(f"  {k}: {v:.4f}")

    print("\n[COUNTS]")
    for k, v in sorted(summary["counts"].items()):
        print(f"  {k}: {v}")

    print("\n[BY GOLD PRIMITIVE]")
    for k, v in summary["by_gold_primitive"].items():
        print(f"  {k}: n={v['n']} acc={v['primitive_accuracy']:.4f} relaxed={v['relaxed_primitive_accuracy']:.4f} solv={v['solvability_accuracy']:.4f}")

    print("\n[BY BASE SELECTION BUCKET]")
    for k, v in summary["by_base_selection_bucket"].items():
        print(f"  {k}: n={v['n']} acc={v['primitive_accuracy']:.4f} relaxed={v['relaxed_primitive_accuracy']:.4f} solv={v['solvability_accuracy']:.4f}")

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
    parser.add_argument("--preserve-base-bucket", type=int, default=1)
    args = parser.parse_args()

    input_path = Path(args.input)
    output_path = Path(args.output)
    summary_path = Path(args.summary)

    records = read_jsonl(input_path)
    scored = [score_record(rec, preserve_base_bucket=bool(args.preserve_base_bucket)) for rec in records]
    summary = summarize(scored)

    write_jsonl(output_path, scored)
    summary_path.parent.mkdir(parents=True, exist_ok=True)
    summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"[INPUT] {input_path}")
    print(f"[OUTPUT] {output_path}")
    print(f"[SUMMARY] {summary_path}")
    print_summary(summary)


if __name__ == "__main__":
    main()
