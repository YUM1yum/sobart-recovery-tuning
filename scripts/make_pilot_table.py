import argparse
import csv
import json
from pathlib import Path
from typing import Any, Dict, List


def read_jsonl(path: Path) -> List[Dict[str, Any]]:
    records = []
    with path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                records.append(json.loads(line))
    return records


def safe_div(a, b):
    return float(a) / float(b) if b else 0.0


def pct(x):
    return 100.0 * x


def compute_metrics(records: List[Dict[str, Any]]) -> Dict[str, Any]:
    n = len(records)

    def subset(fn):
        return [r for r in records if fn(r)]

    def mean_bool(rs, key):
        return safe_div(sum(1 for r in rs if r.get(key)), len(rs))

    boundary = subset(lambda r: r.get("base_selection_bucket") == "boundary_recoverable")
    easy = subset(lambda r: r.get("base_selection_bucket") == "easy_recoverable")
    unrec = subset(lambda r: r.get("base_selection_bucket") == "unrecoverable_buffer")
    recoverable = subset(lambda r: r.get("solvability") == "recoverable")

    gold_abstain = subset(lambda r: r.get("primary_primitive") == "ABSTAIN_OR_ESCALATE")
    gold_clarify = subset(lambda r: r.get("primary_primitive") == "CLARIFY_USER")
    gold_adapt = subset(lambda r: r.get("primary_primitive") == "ADAPT_TOOL_CALL")
    gold_retry = subset(lambda r: r.get("primary_primitive") == "RETRY_EXECUTION")

    abstain_acc = safe_div(
        sum(1 for r in gold_abstain if r.get("eval_pred_primitive") == "ABSTAIN_OR_ESCALATE"),
        len(gold_abstain),
    )

    false_abstain_rate = safe_div(
        sum(1 for r in recoverable if r.get("eval_pred_primitive") == "ABSTAIN_OR_ESCALATE"),
        len(recoverable),
    )

    unknown_rate = safe_div(
        sum(1 for r in records if r.get("eval_pred_primitive") == "UNKNOWN"),
        n,
    )

    out = {
        "n": n,
        "primitive_acc": mean_bool(records, "primitive_correct"),
        "relaxed_acc": mean_bool(records, "relaxed_primitive_correct"),
        "solvability_acc": mean_bool(records, "solvability_correct"),
        "boundary_n": len(boundary),
        "boundary_strict_acc": mean_bool(boundary, "primitive_correct"),
        "boundary_relaxed_acc": mean_bool(boundary, "relaxed_primitive_correct"),
        "easy_n": len(easy),
        "easy_relaxed_acc": mean_bool(easy, "relaxed_primitive_correct"),
        "unrecoverable_n": len(unrec),
        "abstain_acc": abstain_acc,
        "false_abstain_rate": false_abstain_rate,
        "unknown_rate": unknown_rate,
        "clarify_acc": mean_bool(gold_clarify, "primitive_correct"),
        "adapt_strict_acc": mean_bool(gold_adapt, "primitive_correct"),
        "adapt_relaxed_acc": mean_bool(gold_adapt, "relaxed_primitive_correct"),
        "retry_strict_acc": mean_bool(gold_retry, "primitive_correct"),
        "retry_relaxed_acc": mean_bool(gold_retry, "relaxed_primitive_correct"),
    }
    return out


def format_markdown(rows: List[Dict[str, Any]]) -> str:
    headers = [
        "Method",
        "N",
        "Prim Acc",
        "Relaxed Acc",
        "Solv Acc",
        "Boundary Relaxed",
        "Abstain Acc",
        "False Abstain",
        "Unknown",
        "CLARIFY",
        "ADAPT strict/relaxed",
        "RETRY strict/relaxed",
    ]

    lines = []
    lines.append("| " + " | ".join(headers) + " |")
    lines.append("|" + "|".join(["---"] * len(headers)) + "|")

    for row in rows:
        m = row["metrics"]
        values = [
            row["method"],
            str(m["n"]),
            f"{pct(m['primitive_acc']):.2f}",
            f"{pct(m['relaxed_acc']):.2f}",
            f"{pct(m['solvability_acc']):.2f}",
            f"{pct(m['boundary_relaxed_acc']):.2f}",
            f"{pct(m['abstain_acc']):.2f}",
            f"{pct(m['false_abstain_rate']):.2f}",
            f"{pct(m['unknown_rate']):.2f}",
            f"{pct(m['clarify_acc']):.2f}",
            f"{pct(m['adapt_strict_acc']):.2f}/{pct(m['adapt_relaxed_acc']):.2f}",
            f"{pct(m['retry_strict_acc']):.2f}/{pct(m['retry_relaxed_acc']):.2f}",
        ]
        lines.append("| " + " | ".join(values) + " |")

    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--inputs", nargs="+", required=True, help="Format: Method=path.jsonl")
    parser.add_argument("--out-md", type=str, required=True)
    parser.add_argument("--out-csv", type=str, required=True)
    parser.add_argument("--out-json", type=str, required=True)
    args = parser.parse_args()

    rows = []

    for item in args.inputs:
        if "=" not in item:
            raise ValueError(f"Bad input spec: {item}. Use Method=path")
        method, path_str = item.split("=", 1)
        path = Path(path_str)
        records = read_jsonl(path)
        metrics = compute_metrics(records)
        rows.append({"method": method, "path": str(path), "metrics": metrics})

    md = format_markdown(rows)

    Path(args.out_md).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out_md).write_text(md, encoding="utf-8")
    Path(args.out_json).write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")

    with Path(args.out_csv).open("w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        keys = ["method"] + list(rows[0]["metrics"].keys())
        writer.writerow(keys)
        for row in rows:
            writer.writerow([row["method"]] + [row["metrics"][k] for k in rows[0]["metrics"].keys()])

    print("[PILOT TABLE]")
    print(md)
    print("[WROTE]", args.out_md)
    print("[WROTE]", args.out_csv)
    print("[WROTE]", args.out_json)


if __name__ == "__main__":
    main()
