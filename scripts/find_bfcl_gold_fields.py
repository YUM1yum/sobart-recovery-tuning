import argparse
import json
import re
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Dict, List


PATTERN = re.compile(
    r"(answer|ground|gold|target|reference|possible|expected|solution|label|correct)",
    re.IGNORECASE,
)

ID_KEYS = [
    "id",
    "question_id",
    "raw_id",
    "test_id",
    "test_category",
]


def read_records(path: Path) -> List[Any]:
    text = path.read_text(encoding="utf-8")

    try:
        obj = json.loads(text)
        if isinstance(obj, list):
            return obj
        if isinstance(obj, dict):
            for key in ["data", "examples", "items", "records", "instances"]:
                if key in obj and isinstance(obj[key], list):
                    return obj[key]
            return [obj]
    except json.JSONDecodeError:
        pass

    records = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            records.append(json.loads(line))
        except json.JSONDecodeError:
            pass
    return records


def compact(v: Any, limit: int = 500) -> str:
    try:
        s = json.dumps(v, ensure_ascii=False, sort_keys=True)
    except TypeError:
        s = repr(v)
    s = s.replace("\n", "\\n")
    if len(s) > limit:
        s = s[:limit] + "..."
    return s


def walk(obj: Any, prefix: str = ""):
    if isinstance(obj, dict):
        for k, v in obj.items():
            path = f"{prefix}.{k}" if prefix else str(k)
            yield path, k, v
            yield from walk(v, path)
    elif isinstance(obj, list):
        for i, v in enumerate(obj[:20]):
            path = f"{prefix}[{i}]"
            yield from walk(v, path)


def get_any_id(rec: Any):
    if not isinstance(rec, dict):
        return None
    for k in ID_KEYS:
        if k in rec:
            return rec[k]
    return None


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=str, default="data/raw/bfcl_hf")
    parser.add_argument("--max-samples-per-file", type=int, default=5)
    parser.add_argument("--max-records-per-file", type=int, default=20000)
    args = parser.parse_args()

    root = Path(args.root)
    assert root.exists(), f"Missing root: {root}"

    files = sorted(root.rglob("*.json"))
    print(f"[INFO] root: {root}")
    print(f"[INFO] json files: {len(files)}")

    global_candidate_files = []
    global_key_counter = Counter()

    for path in files:
        rel = str(path.relative_to(root))
        try:
            records = read_records(path)
        except Exception as e:
            print(f"\n[ERROR] {rel}: {e}")
            continue

        key_counter = Counter()
        sample_values = defaultdict(list)
        top_keys = Counter()
        id_count = 0

        for rec_idx, rec in enumerate(records[: args.max_records_per_file]):
            if isinstance(rec, dict):
                top_keys.update(rec.keys())
                if get_any_id(rec) is not None:
                    id_count += 1

            for full_path, key, value in walk(rec):
                if PATTERN.search(str(key)) or PATTERN.search(full_path):
                    key_counter[full_path] += 1
                    global_key_counter[full_path] += 1
                    if len(sample_values[full_path]) < args.max_samples_per_file:
                        sample_values[full_path].append(
                            {
                                "record_idx": rec_idx,
                                "record_id": get_any_id(rec),
                                "value": compact(value),
                            }
                        )

        if key_counter:
            global_candidate_files.append(rel)
            print("\n" + "=" * 100)
            print(f"[CANDIDATE FILE] {rel}")
            print(f"[RECORDS] {len(records)}")
            print(f"[RECORDS_WITH_TOP_LEVEL_ID] {id_count}")
            print("[TOP LEVEL KEYS]")
            for k, v in top_keys.most_common(30):
                print(f"  {k}: {v}")

            print("[ANSWER-LIKE PATHS]")
            for k, v in key_counter.most_common(30):
                print(f"  {k}: {v}")
                for sample in sample_values[k][:2]:
                    print(
                        f"    - idx={sample['record_idx']} id={sample['record_id']} "
                        f"value={sample['value']}"
                    )

    print("\n" + "#" * 100)
    print("[SUMMARY] candidate files with answer-like fields:")
    for f in global_candidate_files:
        print("  -", f)

    print("\n[SUMMARY] global answer-like paths:")
    for k, v in global_key_counter.most_common(100):
        print(f"  {k}: {v}")


if __name__ == "__main__":
    main()
