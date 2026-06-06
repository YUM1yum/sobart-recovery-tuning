import argparse
import json
from collections import Counter, defaultdict
from pathlib import Path


REQUIRED_KEYS = [
    "id",
    "parent_id",
    "split",
    "trajectory_type",
    "corruption_family",
    "corruption_template",
    "solvability",
    "primary_primitive",
    "acceptable_primitives",
    "noisy_user_query",
    "tool_schema",
    "target_next_action",
    "invalid_actions",
    "model_input",
    "target_output",
    "sft_messages",
]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("path", type=str)
    parser.add_argument("--show-per-primitive", type=int, default=1)
    args = parser.parse_args()

    path = Path(args.path)
    assert path.exists(), f"Missing file: {path}"

    n = 0
    bad_json = 0
    missing = Counter()
    corruption_template = Counter()
    corruption_family = Counter()
    primitive = Counter()
    solvability = Counter()
    split = Counter()
    source_file = Counter()
    examples_by_primitive = defaultdict(list)

    ids = set()
    duplicate_ids = 0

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
            rec_id = rec.get("id")
            if rec_id in ids:
                duplicate_ids += 1
            ids.add(rec_id)

            for key in REQUIRED_KEYS:
                if key not in rec or rec[key] in [None, ""]:
                    missing[key] += 1

            corruption_template[rec.get("corruption_template", "NONE")] += 1
            corruption_family[rec.get("corruption_family", "NONE")] += 1
            primitive[rec.get("primary_primitive", "NONE")] += 1
            solvability[rec.get("solvability", "NONE")] += 1
            split[rec.get("split", "NONE")] += 1
            source_file[rec.get("source_file", "NONE")] += 1

            p = rec.get("primary_primitive", "NONE")
            if len(examples_by_primitive[p]) < args.show_per_primitive:
                examples_by_primitive[p].append(rec)

    print(f"[FILE] {path}")
    print(f"[COUNT] records={n}, bad_json={bad_json}, duplicate_ids={duplicate_ids}")

    print("\n[MISSING REQUIRED KEYS]")
    if missing:
        for k, v in missing.most_common():
            print(f"  {k}: {v}")
    else:
        print("  none")

    def show_counter(title, counter, limit=50):
        print(f"\n[{title}]")
        if not counter:
            print("  none")
            return
        for k, v in counter.most_common(limit):
            print(f"  {k}: {v}")

    show_counter("SPLIT", split)
    show_counter("CORRUPTION FAMILY", corruption_family)
    show_counter("CORRUPTION TEMPLATE", corruption_template)
    show_counter("PRIMITIVE", primitive)
    show_counter("SOLVABILITY", solvability)
    show_counter("SOURCE FILE", source_file, limit=30)

    print("\n[EXAMPLES BY PRIMITIVE]")
    for prim, examples in examples_by_primitive.items():
        for i, rec in enumerate(examples):
            print("-" * 100)
            print(f"Primitive={prim} example={i}")
            compact = {
                "id": rec.get("id"),
                "parent_id": rec.get("parent_id"),
                "corruption_template": rec.get("corruption_template"),
                "solvability": rec.get("solvability"),
                "primary_primitive": rec.get("primary_primitive"),
                "noisy_user_query": rec.get("noisy_user_query"),
                "target_next_action": rec.get("target_next_action"),
                "target_output": rec.get("target_output"),
                "metadata": rec.get("metadata"),
            }
            print(json.dumps(compact, ensure_ascii=False, indent=2)[:4000])


if __name__ == "__main__":
    main()
