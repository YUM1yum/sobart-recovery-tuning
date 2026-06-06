import argparse
import json
from collections import Counter, defaultdict
from pathlib import Path
from typing import Dict, Any


def read_jsonl(path: Path) -> Dict[str, Dict[str, Any]]:
    out = {}
    with path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                r = json.loads(line)
                out[r["id"]] = r
    return out


def pred_prim(r):
    return r.get("eval_pred_primitive") or r.get("pred_primitive") or r.get("base_pred_primitive") or "UNKNOWN"


def is_correct(r, mode):
    if mode == "strict":
        return bool(r.get("primitive_correct"))
    if mode == "relaxed":
        return bool(r.get("relaxed_primitive_correct"))
    raise ValueError(mode)


def compact_case(a, b, mode):
    return {
        "id": a["id"],
        "gold": a.get("primary_primitive"),
        "solvability": a.get("solvability"),
        "template": a.get("corruption_template"),
        "family": a.get("corruption_family"),
        "base_bucket": a.get("base_selection_bucket"),
        "a_pred": pred_prim(a),
        "b_pred": pred_prim(b),
        "a_correct": is_correct(a, mode),
        "b_correct": is_correct(b, mode),
        "query": a.get("noisy_user_query", "")[:500],
        "a_output": a.get("model_output_text", "")[:800],
        "b_output": b.get("model_output_text", "")[:800],
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--a", type=str, required=True)
    parser.add_argument("--b", type=str, required=True)
    parser.add_argument("--a-name", type=str, required=True)
    parser.add_argument("--b-name", type=str, required=True)
    parser.add_argument("--mode", choices=["strict", "relaxed"], default="relaxed")
    parser.add_argument("--out-md", type=str, required=True)
    parser.add_argument("--out-json", type=str, required=True)
    parser.add_argument("--max-examples", type=int, default=20)
    args = parser.parse_args()

    A = read_jsonl(Path(args.a))
    B = read_jsonl(Path(args.b))

    common_ids = sorted(set(A) & set(B))

    cats = {
        "a_win": [],
        "b_win": [],
        "both_right": [],
        "both_wrong": [],
    }

    for i in common_ids:
        a = A[i]
        b = B[i]
        ac = is_correct(a, args.mode)
        bc = is_correct(b, args.mode)

        if ac and not bc:
            cats["a_win"].append((a, b))
        elif bc and not ac:
            cats["b_win"].append((a, b))
        elif ac and bc:
            cats["both_right"].append((a, b))
        else:
            cats["both_wrong"].append((a, b))

    def summarize_group(pairs):
        stats = {
            "gold": Counter(),
            "template": Counter(),
            "family": Counter(),
            "base_bucket": Counter(),
            "a_pred": Counter(),
            "b_pred": Counter(),
        }
        for a, b in pairs:
            stats["gold"][a.get("primary_primitive")] += 1
            stats["template"][a.get("corruption_template")] += 1
            stats["family"][a.get("corruption_family")] += 1
            stats["base_bucket"][a.get("base_selection_bucket")] += 1
            stats["a_pred"][pred_prim(a)] += 1
            stats["b_pred"][pred_prim(b)] += 1
        return {k: dict(v.most_common()) for k, v in stats.items()}

    report = {
        "a_name": args.a_name,
        "b_name": args.b_name,
        "mode": args.mode,
        "n_common": len(common_ids),
        "counts": {k: len(v) for k, v in cats.items()},
        "summary": {k: summarize_group(v) for k, v in cats.items()},
        "examples": {
            k: [compact_case(a, b, args.mode) for a, b in v[:args.max_examples]]
            for k, v in cats.items()
        },
    }

    Path(args.out_json).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out_json).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    lines = []
    lines.append(f"# Error overlap: {args.a_name} vs {args.b_name} ({args.mode})\n")
    lines.append(f"N common: {len(common_ids)}\n")
    lines.append("## Counts\n")
    lines.append("| Category | Count |")
    lines.append("|---|---:|")
    for k, v in report["counts"].items():
        lines.append(f"| {k} | {v} |")

    for cat in ["a_win", "b_win", "both_right", "both_wrong"]:
        lines.append(f"\n## {cat}\n")
        lines.append("### By gold primitive\n")
        lines.append(str(report["summary"][cat]["gold"]))
        lines.append("\n### By template\n")
        lines.append(str(report["summary"][cat]["template"]))
        lines.append("\n### By base bucket\n")
        lines.append(str(report["summary"][cat]["base_bucket"]))

        lines.append("\n### Examples\n")
        for ex in report["examples"][cat][:5]:
            lines.append("```json")
            lines.append(json.dumps(ex, ensure_ascii=False, indent=2))
            lines.append("```")

    md = "\n".join(lines) + "\n"
    Path(args.out_md).write_text(md, encoding="utf-8")

    print(md[:12000])
    print("[WROTE]", args.out_md)
    print("[WROTE]", args.out_json)


if __name__ == "__main__":
    main()
