import argparse
import json
from pathlib import Path


METRIC_KEYS = [
    "primitive_acc",
    "relaxed_acc",
    "solvability_acc",
    "boundary_relaxed_acc",
    "abstain_acc",
    "false_abstain_rate",
    "unknown_rate",
    "clarify_acc",
    "adapt_strict_acc",
    "adapt_relaxed_acc",
    "retry_strict_acc",
    "retry_relaxed_acc",
]


def load_rows(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def pct(x):
    return 100.0 * float(x)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--dev-json", type=str, required=True)
    parser.add_argument("--test-json", type=str, required=True)
    parser.add_argument("--out-md", type=str, required=True)
    args = parser.parse_args()

    dev_rows = {r["method"]: r["metrics"] for r in load_rows(args.dev_json)}
    test_rows = {r["method"]: r["metrics"] for r in load_rows(args.test_json)}

    methods = [m for m in dev_rows.keys() if m in test_rows]

    headers = [
        "Method",
        "Dev Prim",
        "Test Prim",
        "Dev Relaxed",
        "Test Relaxed",
        "Dev Boundary",
        "Test Boundary",
        "Dev Solv",
        "Test Solv",
        "Dev Abstain",
        "Test Abstain",
        "Dev Unknown",
        "Test Unknown",
    ]

    lines = []
    lines.append("| " + " | ".join(headers) + " |")
    lines.append("|" + "|".join(["---"] * len(headers)) + "|")

    for m in methods:
        d = dev_rows[m]
        t = test_rows[m]
        values = [
            m,
            f"{pct(d['primitive_acc']):.2f}",
            f"{pct(t['primitive_acc']):.2f}",
            f"{pct(d['relaxed_acc']):.2f}",
            f"{pct(t['relaxed_acc']):.2f}",
            f"{pct(d['boundary_relaxed_acc']):.2f}",
            f"{pct(t['boundary_relaxed_acc']):.2f}",
            f"{pct(d['solvability_acc']):.2f}",
            f"{pct(t['solvability_acc']):.2f}",
            f"{pct(d['abstain_acc']):.2f}",
            f"{pct(t['abstain_acc']):.2f}",
            f"{pct(d['unknown_rate']):.2f}",
            f"{pct(t['unknown_rate']):.2f}",
        ]
        lines.append("| " + " | ".join(values) + " |")

    md = "\n".join(lines) + "\n"
    Path(args.out_md).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out_md).write_text(md, encoding="utf-8")

    print(md)
    print("[WROTE]", args.out_md)


if __name__ == "__main__":
    main()
