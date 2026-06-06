import argparse
import json
from pathlib import Path


def read_records(path: Path):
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
        if line:
            records.append(json.loads(line))
    return records


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--file", type=str, required=True)
    parser.add_argument("--idx", type=int, default=0)
    args = parser.parse_args()

    path = Path(args.file)
    records = read_records(path)
    print(f"[FILE] {path}")
    print(f"[N_RECORDS] {len(records)}")
    print(f"[IDX] {args.idx}")
    print(json.dumps(records[args.idx], ensure_ascii=False, indent=2)[:12000])


if __name__ == "__main__":
    main()
