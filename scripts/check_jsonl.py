import argparse
import json
from collections import Counter
from pathlib import Path


REQUIRED_KEYS = [
    "id",
    "source",
    "source_file",
    "trajectory_type",
    "user_query",
    "tool_schema",
    "solvability",
    "primary_primitive",
    "acceptable_primitives",
    "target_next_action",
]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("path", type=str)
    parser.add_argument("--show", type=int, default=2)
    args = parser.parse_args()

    path = Path(args.path)
    assert path.exists(), f"Missing file: {path}"

    n = 0
    bad_json = 0
    missing = Counter()
    source_files = Counter()
    primitives = Counter()
    solvability = Counter()
    has_gold = Counter()
    examples = []

    with path.open("r", encoding="utf-8") as f:
        for line_idx, line in enumerate(f, start=1):
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                bad_json += 1
                continue

            n += 1
            for key in REQUIRED_KEYS:
                if key not in rec or rec[key] in [None, ""]:
                    missing[key] += 1

            source_files[rec.get("source_file", "NONE")] += 1
            primitives[rec.get("primary_primitive", "NONE")] += 1
            solvability[rec.get("solvability", "NONE")] += 1
            has_gold[str(rec.get("metadata", {}).get("has_gold_tool_call", False))] += 1

            if len(examples) < args.show:
                examples.append(rec)

    print(f"[FILE] {path}")
    print(f"[COUNT] records={n}, bad_json={bad_json}")

    print("\n[MISSING REQUIRED KEYS]")
    if missing:
        for k, v in missing.items():
            print(f"  {k}: {v}")
    else:
        print("  none")

    print("\n[SOURCE FILES]")
    for k, v in source_files.most_common(20):
        print(f"  {k}: {v}")

    print("\n[PRIMITIVES]")
    for k, v in primitives.most_common():
        print(f"  {k}: {v}")

    print("\n[SOLVABILITY]")
    for k, v in solvability.most_common():
        print(f"  {k}: {v}")

    print("\n[HAS GOLD TOOL CALL]")
    for k, v in has_gold.most_common():
        print(f"  {k}: {v}")

    print("\n[EXAMPLES]")
    for i, rec in enumerate(examples):
        print("-" * 100)
        print(f"Example {i}")
        print(json.dumps(rec, ensure_ascii=False, indent=2)[:3000])


if __name__ == "__main__":
    main()
