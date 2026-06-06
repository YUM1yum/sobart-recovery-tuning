import argparse
import json
from collections import Counter
from pathlib import Path


REQUIRED_KEYS = [
    "id",
    "training_arm",
    "training_component",
    "messages",
    "prompt",
    "completion",
    "primary_primitive",
    "solvability",
]


def read_jsonl(path: Path):
    with path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                yield json.loads(line)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("path", type=str)
    parser.add_argument("--show", type=int, default=1)
    args = parser.parse_args()

    path = Path(args.path)
    assert path.exists(), f"Missing file: {path}"

    n = 0
    bad_json = 0
    duplicate_ids = 0
    ids = set()
    missing = Counter()

    stats = {
        "training_arm": Counter(),
        "training_component": Counter(),
        "primary_primitive": Counter(),
        "solvability": Counter(),
        "selection_bucket": Counter(),
        "corruption_template": Counter(),
        "corruption_family": Counter(),
    }

    examples = []

    with path.open("r", encoding="utf-8") as f:
        for line in f:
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

            messages = rec.get("messages")
            if not isinstance(messages, list) or len(messages) < 3:
                missing["messages_valid_chat_format"] += 1
            else:
                roles = [m.get("role") for m in messages[:3]]
                if roles != ["system", "user", "assistant"]:
                    missing["messages_roles_system_user_assistant"] += 1

            for k, counter in stats.items():
                counter[rec.get(k, "NONE")] += 1

            if len(examples) < args.show:
                examples.append(rec)

    print(f"[FILE] {path}")
    print(f"[COUNT] records={n}, bad_json={bad_json}, duplicate_ids={duplicate_ids}")

    print("\n[MISSING / FORMAT ISSUES]")
    if missing:
        for k, v in missing.most_common():
            print(f"  {k}: {v}")
    else:
        print("  none")

    for title, counter in stats.items():
        print(f"\n[{title}]")
        for k, v in counter.most_common(50):
            print(f"  {k}: {v}")

    print("\n[EXAMPLES]")
    for i, rec in enumerate(examples):
        print("-" * 100)
        print(f"Example {i}")
        compact = {
            "id": rec.get("id"),
            "training_arm": rec.get("training_arm"),
            "training_component": rec.get("training_component"),
            "primary_primitive": rec.get("primary_primitive"),
            "solvability": rec.get("solvability"),
            "selection_bucket": rec.get("selection_bucket"),
            "corruption_template": rec.get("corruption_template"),
            "prompt": rec.get("prompt", "")[:1000],
            "completion": rec.get("completion", "")[:1000],
            "messages": rec.get("messages"),
        }
        print(json.dumps(compact, ensure_ascii=False, indent=2)[:5000])


if __name__ == "__main__":
    main()
