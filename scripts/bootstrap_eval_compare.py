import argparse
import json
import random
from pathlib import Path
from typing import Dict, List, Callable, Any

import numpy as np


def read_jsonl(path: Path) -> Dict[str, Dict[str, Any]]:
    out = {}
    with path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                rec = json.loads(line)
                out[rec["id"]] = rec
    return out


def mean_bool(records, key):
    if not records:
        return float("nan")
    return sum(1.0 for r in records if r.get(key)) / len(records)


def pred_prim(rec):
    return rec.get("eval_pred_primitive") or rec.get("pred_primitive") or rec.get("base_pred_primitive") or "UNKNOWN"


def metric_value(records: List[Dict[str, Any]], metric: str) -> float:
    if not records:
        return float("nan")

    if metric == "primitive_acc":
        return mean_bool(records, "primitive_correct")

    if metric == "relaxed_acc":
        return mean_bool(records, "relaxed_primitive_correct")

    if metric == "solvability_acc":
        return mean_bool(records, "solvability_correct")

    if metric == "unknown_rate":
        return sum(1.0 for r in records if pred_prim(r) == "UNKNOWN") / len(records)

    if metric == "false_abstain_rate":
        recs = [r for r in records if r.get("solvability") == "recoverable"]
        if not recs:
            return float("nan")
        return sum(1.0 for r in recs if pred_prim(r) == "ABSTAIN_OR_ESCALATE") / len(recs)

    if metric == "abstain_acc":
        recs = [r for r in records if r.get("primary_primitive") == "ABSTAIN_OR_ESCALATE"]
        if not recs:
            return float("nan")
        return sum(1.0 for r in recs if pred_prim(r) == "ABSTAIN_OR_ESCALATE") / len(recs)

    if metric == "clarify_acc":
        recs = [r for r in records if r.get("primary_primitive") == "CLARIFY_USER"]
        if not recs:
            return float("nan")
        return sum(1.0 for r in recs if pred_prim(r) == "CLARIFY_USER") / len(recs)

    if metric == "adapt_strict_acc":
        recs = [r for r in records if r.get("primary_primitive") == "ADAPT_TOOL_CALL"]
        if not recs:
            return float("nan")
        return sum(1.0 for r in recs if pred_prim(r) == "ADAPT_TOOL_CALL") / len(recs)

    if metric == "adapt_relaxed_acc":
        recs = [r for r in records if r.get("primary_primitive") == "ADAPT_TOOL_CALL"]
        if not recs:
            return float("nan")
        return mean_bool(recs, "relaxed_primitive_correct")

    if metric == "retry_strict_acc":
        recs = [r for r in records if r.get("primary_primitive") == "RETRY_EXECUTION"]
        if not recs:
            return float("nan")
        return sum(1.0 for r in recs if pred_prim(r) == "RETRY_EXECUTION") / len(recs)

    if metric == "retry_relaxed_acc":
        recs = [r for r in records if r.get("primary_primitive") == "RETRY_EXECUTION"]
        if not recs:
            return float("nan")
        return mean_bool(recs, "relaxed_primitive_correct")

    raise ValueError(f"Unknown metric: {metric}")


def subset_filter(rec: Dict[str, Any], subset: str) -> bool:
    if subset == "all":
        return True
    if subset == "base_boundary":
        return rec.get("base_selection_bucket") == "boundary_recoverable"
    if subset == "base_easy":
        return rec.get("base_selection_bucket") == "easy_recoverable"
    if subset == "base_unrecoverable":
        return rec.get("base_selection_bucket") == "unrecoverable_buffer"
    if subset == "gold_clarify":
        return rec.get("primary_primitive") == "CLARIFY_USER"
    if subset == "gold_adapt":
        return rec.get("primary_primitive") == "ADAPT_TOOL_CALL"
    if subset == "gold_retry":
        return rec.get("primary_primitive") == "RETRY_EXECUTION"
    if subset == "gold_abstain":
        return rec.get("primary_primitive") == "ABSTAIN_OR_ESCALATE"
    raise ValueError(f"Unknown subset: {subset}")


def bootstrap_diff(
    a_records: Dict[str, Dict[str, Any]],
    b_records: Dict[str, Dict[str, Any]],
    subset: str,
    metric: str,
    n_boot: int,
    seed: int,
):
    common_ids = sorted(set(a_records.keys()) & set(b_records.keys()))
    common_ids = [i for i in common_ids if subset_filter(a_records[i], subset)]

    if not common_ids:
        return {
            "n": 0,
            "a": None,
            "b": None,
            "diff": None,
            "ci_low": None,
            "ci_high": None,
            "p_diff_le_0": None,
            "p_diff_ge_0": None,
        }

    a_list = [a_records[i] for i in common_ids]
    b_list = [b_records[i] for i in common_ids]

    a_val = metric_value(a_list, metric)
    b_val = metric_value(b_list, metric)
    diff = a_val - b_val

    rng = random.Random(seed)
    diffs = []

    n = len(common_ids)
    for _ in range(n_boot):
        sample_idx = [rng.randrange(n) for _ in range(n)]
        aa = [a_list[j] for j in sample_idx]
        bb = [b_list[j] for j in sample_idx]
        d = metric_value(aa, metric) - metric_value(bb, metric)
        if not np.isnan(d):
            diffs.append(d)

    if not diffs:
        ci_low = ci_high = p_le_0 = p_ge_0 = None
    else:
        arr = np.array(diffs)
        ci_low, ci_high = np.percentile(arr, [2.5, 97.5])
        p_le_0 = float(np.mean(arr <= 0))
        p_ge_0 = float(np.mean(arr >= 0))

    return {
        "n": n,
        "a": a_val,
        "b": b_val,
        "diff": diff,
        "ci_low": None if ci_low is None else float(ci_low),
        "ci_high": None if ci_high is None else float(ci_high),
        "p_diff_le_0": p_le_0,
        "p_diff_ge_0": p_ge_0,
    }


def pct(x):
    if x is None:
        return "NA"
    return f"{100.0 * x:.2f}"


def format_md(results):
    lines = []
    lines.append("| Comparison | Subset | Metric | N | A | B | Diff | 95% CI | p(diff<=0) |")
    lines.append("|---|---|---|---:|---:|---:|---:|---|---:|")

    for r in results:
        ci = "NA"
        if r["ci_low"] is not None:
            ci = f"[{pct(r['ci_low'])}, {pct(r['ci_high'])}]"
        lines.append(
            "| "
            + " | ".join([
                r["comparison"],
                r["subset"],
                r["metric"],
                str(r["n"]),
                pct(r["a"]),
                pct(r["b"]),
                pct(r["diff"]),
                ci,
                "NA" if r["p_diff_le_0"] is None else f"{r['p_diff_le_0']:.4f}",
            ])
            + " |"
        )

    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--methods", nargs="+", required=True, help="Format: Name=path.jsonl")
    parser.add_argument("--comparisons", nargs="+", required=True, help="Format: A>B")
    parser.add_argument("--out-md", type=str, required=True)
    parser.add_argument("--out-json", type=str, required=True)
    parser.add_argument("--n-boot", type=int, default=5000)
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()

    methods = {}
    for item in args.methods:
        name, path = item.split("=", 1)
        methods[name] = read_jsonl(Path(path))

    subsets = [
        "all",
        "base_boundary",
        "base_easy",
        "base_unrecoverable",
        "gold_clarify",
        "gold_adapt",
        "gold_retry",
        "gold_abstain",
    ]

    metrics = [
        "primitive_acc",
        "relaxed_acc",
        "solvability_acc",
        "abstain_acc",
        "false_abstain_rate",
        "unknown_rate",
        "clarify_acc",
        "adapt_strict_acc",
        "adapt_relaxed_acc",
        "retry_strict_acc",
        "retry_relaxed_acc",
    ]

    results = []

    for comp in args.comparisons:
        if ">" not in comp:
            raise ValueError(f"Bad comparison: {comp}")
        a_name, b_name = comp.split(">", 1)
        if a_name not in methods or b_name not in methods:
            raise ValueError(f"Unknown method in comparison: {comp}")

        for subset in subsets:
            for metric in metrics:
                # Skip irrelevant subset-metric pairs to reduce table noise.
                if subset == "gold_clarify" and metric not in ["primitive_acc", "relaxed_acc", "solvability_acc", "clarify_acc", "unknown_rate"]:
                    continue
                if subset == "gold_adapt" and metric not in ["primitive_acc", "relaxed_acc", "solvability_acc", "adapt_strict_acc", "adapt_relaxed_acc", "unknown_rate"]:
                    continue
                if subset == "gold_retry" and metric not in ["primitive_acc", "relaxed_acc", "solvability_acc", "retry_strict_acc", "retry_relaxed_acc", "unknown_rate"]:
                    continue
                if subset == "gold_abstain" and metric not in ["primitive_acc", "relaxed_acc", "solvability_acc", "abstain_acc", "unknown_rate"]:
                    continue

                r = bootstrap_diff(
                    methods[a_name],
                    methods[b_name],
                    subset=subset,
                    metric=metric,
                    n_boot=args.n_boot,
                    seed=args.seed,
                )
                r["comparison"] = comp
                r["subset"] = subset
                r["metric"] = metric
                results.append(r)

    Path(args.out_json).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out_json).write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")

    md = format_md(results)
    Path(args.out_md).write_text(md, encoding="utf-8")

    print(md[:12000])
    print("[WROTE]", args.out_md)
    print("[WROTE]", args.out_json)


if __name__ == "__main__":
    main()
