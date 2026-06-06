import argparse
import json
from pathlib import Path
from pprint import pprint


def read_records(path: Path):
    """
    Robustly read BFCL files that may be JSON list, JSON dict, or JSONL.
    """
    text = path.read_text(encoding="utf-8")

    try:
        obj = json.loads(text)
        if isinstance(obj, list):
            return obj
        if isinstance(obj, dict):
            # Common cases: {"data": [...]}, {"examples": [...]}, etc.
            for key in ["data", "examples", "items", "records", "instances"]:
                if key in obj and isinstance(obj[key], list):
                    return obj[key]
            # Otherwise treat the dict itself as one record.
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
            continue
    return records


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=str, default="data/raw/bfcl_hf")
    parser.add_argument("--max-files", type=int, default=12)
    parser.add_argument("--max-records", type=int, default=2)
    args = parser.parse_args()

    root = Path(args.root)
    assert root.exists(), f"Missing root: {root}"

    files = sorted(root.rglob("*.json"))
    print(f"[INFO] root = {root}")
    print(f"[INFO] json files = {len(files)}")

    for file_idx, path in enumerate(files[: args.max_files]):
        rel = path.relative_to(root)
        print("\n" + "=" * 100)
        print(f"[FILE {file_idx}] {rel}")
        try:
            records = read_records(path)
        except Exception as e:
            print(f"[ERROR] failed to read: {e}")
            continue

        print(f"[INFO] records = {len(records)}")

        for i, rec in enumerate(records[: args.max_records]):
            print("-" * 100)
            print(f"[RECORD {i}] type={type(rec)}")
            if isinstance(rec, dict):
                print("[KEYS]")
                print(list(rec.keys()))
                print("[PREVIEW]")
                preview = {}
                for k, v in rec.items():
                    if isinstance(v, str):
                        preview[k] = v[:500]
                    elif isinstance(v, (int, float, bool)) or v is None:
                        preview[k] = v
                    elif isinstance(v, list):
                        preview[k] = {
                            "_type": "list",
                            "_len": len(v),
                            "_first": v[0] if len(v) > 0 else None,
                        }
                    elif isinstance(v, dict):
                        preview[k] = {
                            "_type": "dict",
                            "_keys": list(v.keys())[:20],
                        }
                    else:
                        preview[k] = str(type(v))
                pprint(preview, width=120, sort_dicts=False)
            else:
                pprint(rec, width=120)


if __name__ == "__main__":
    main()
