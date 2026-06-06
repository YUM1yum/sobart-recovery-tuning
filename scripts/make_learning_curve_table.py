import argparse
import json
from pathlib import Path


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

    dev = {r["method"]: r["metrics"] for r in load_rows(args.dev_json)}
    test = {r["method"]: r["metrics"] for r in load_rows(args.test_json)}

    pairs = [
        ("CleanPlus", "CleanPlus500", "CleanPlus2000"),
        ("RandomNoise", "RandomNoise500", "RandomNoise2000"),
        ("SoBaRTBoundary", "SoBaRTBoundary500", "SoBaRTBoundary2000"),
    ]

    headers = [
        "Arm",
        "Dev Relax 500",
        "Dev Relax 2000",
        "Dev Δ",
        "Dev Boundary 500",
        "Dev Boundary 2000",
        "Dev Boundary Δ",
        "Test Relax 500",
        "Test Relax 2000",
        "Test Δ",
        "Test Boundary 500",
        "Test Boundary 2000",
        "Test Boundary Δ",
    ]

    lines = []
    lines.append("| " + " | ".join(headers) + " |")
    lines.append("|" + "|".join(["---"] * len(headers)) + "|")

    for arm, m500, m2000 in pairs:
        d500, d2000 = dev[m500], dev[m2000]
        t500, t2000 = test[m500], test[m2000]

        row = [
            arm,
            f"{pct(d500['relaxed_acc']):.2f}",
            f"{pct(d2000['relaxed_acc']):.2f}",
            f"{pct(d2000['relaxed_acc'] - d500['relaxed_acc']):+.2f}",
            f"{pct(d500['boundary_relaxed_acc']):.2f}",
            f"{pct(d2000['boundary_relaxed_acc']):.2f}",
            f"{pct(d2000['boundary_relaxed_acc'] - d500['boundary_relaxed_acc']):+.2f}",
            f"{pct(t500['relaxed_acc']):.2f}",
            f"{pct(t2000['relaxed_acc']):.2f}",
            f"{pct(t2000['relaxed_acc'] - t500['relaxed_acc']):+.2f}",
            f"{pct(t500['boundary_relaxed_acc']):.2f}",
            f"{pct(t2000['boundary_relaxed_acc']):.2f}",
            f"{pct(t2000['boundary_relaxed_acc'] - t500['boundary_relaxed_acc']):+.2f}",
        ]
        lines.append("| " + " | ".join(row) + " |")

    md = "\n".join(lines) + "\n"
    Path(args.out_md).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out_md).write_text(md, encoding="utf-8")

    print(md)
    print("[WROTE]", args.out_md)


if __name__ == "__main__":
    main()
