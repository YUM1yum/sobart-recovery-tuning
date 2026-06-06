import argparse
import hashlib
import json
import random
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional


PREFERRED_FILES = [
    "BFCL_v3_simple.json",
    "BFCL_v3_multiple.json",
    "BFCL_v3_parallel.json",
    "BFCL_v3_parallel_multiple.json",
    "BFCL_v3_live_simple.json",
    "BFCL_v3_live_multiple.json",
    "BFCL_v3_live_parallel.json",
    "BFCL_v3_irrelevance.json",
    "BFCL_v3_live_irrelevance.json",
    "BFCL_v3_chatable.json",
    "BFCL_v3_multi_turn_base.json",
    "BFCL_v3_multi_turn_miss_param.json",
    "BFCL_v3_multi_turn_miss_func.json",
    "BFCL_v3_multi_turn_long_context.json",
]


def stable_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def read_records(path: Path) -> List[Dict[str, Any]]:
    text = path.read_text(encoding="utf-8")
    try:
        obj = json.loads(text)
        if isinstance(obj, list):
            return [x for x in obj if isinstance(x, dict)]
        if isinstance(obj, dict):
            for key in ["data", "examples", "items", "records", "instances"]:
                if key in obj and isinstance(obj[key], list):
                    return [x for x in obj[key] if isinstance(x, dict)]
            return [obj]
    except json.JSONDecodeError:
        pass

    records = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
            if isinstance(obj, dict):
                records.append(obj)
        except json.JSONDecodeError:
            continue
    return records


def flatten(obj: Any) -> Iterable[Any]:
    if isinstance(obj, list):
        for x in obj:
            yield from flatten(x)
    else:
        yield obj


def extract_messages(record: Dict[str, Any]) -> List[Dict[str, str]]:
    """
    BFCL question fields may be:
    - string
    - list of messages
    - nested list of messages
    """
    candidates = []
    for key in ["question", "messages", "conversation", "conversations", "prompt", "query", "instruction"]:
        if key in record:
            candidates.append(record[key])

    messages = []

    for cand in candidates:
        if isinstance(cand, str):
            if cand.strip():
                messages.append({"role": "user", "content": cand.strip()})
                return messages

        for item in flatten(cand):
            if isinstance(item, dict):
                role = item.get("role") or item.get("from") or item.get("speaker")
                content = item.get("content") or item.get("value") or item.get("text")
                if content is not None:
                    role = str(role or "user").lower()
                    if role in ["human", "user"]:
                        role = "user"
                    elif role in ["assistant", "gpt", "model"]:
                        role = "assistant"
                    elif role not in ["system", "tool"]:
                        role = "user"
                    messages.append({"role": role, "content": str(content)})
            elif isinstance(item, str) and item.strip():
                messages.append({"role": "user", "content": item.strip()})

        if messages:
            return messages

    return []


def extract_user_query(messages: List[Dict[str, str]]) -> str:
    user_parts = [m["content"] for m in messages if m.get("role") == "user" and m.get("content")]
    if user_parts:
        return "\n".join(user_parts).strip()
    if messages:
        return messages[-1].get("content", "").strip()
    return ""


def extract_tools(record: Dict[str, Any]) -> Any:
    for key in [
        "function",
        "functions",
        "tools",
        "tool",
        "tool_schema",
        "tool_schemas",
        "function_docs",
        "function_documentation",
        "api_docs",
    ]:
        if key in record and record[key]:
            return record[key]
    return None


def extract_gold(record: Dict[str, Any]) -> Any:
    for key in [
        "ground_truth",
        "groundtruth",
        "answer",
        "answers",
        "possible_answer",
        "possible_answers",
        "gold",
        "gold_call",
        "gold_tool_call",
        "reference",
        "references",
        "target",
    ]:
        if key in record:
            return record[key]
    return None


def compact_json(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True)


def canonicalize_record(
    record: Dict[str, Any],
    source_file: str,
    local_index: int,
) -> Optional[Dict[str, Any]]:
    messages = extract_messages(record)
    user_query = extract_user_query(messages)
    tools = extract_tools(record)
    gold = extract_gold(record)

    if not user_query:
        return None
    if tools is None:
        return None

    raw_id = (
        record.get("id")
        or record.get("question_id")
        or record.get("test_category")
        or f"{source_file}:{local_index}"
    )
    source_category = Path(source_file).stem

    hash_input = compact_json(
        {
            "source_file": source_file,
            "raw_id": raw_id,
            "user_query": user_query,
            "tools": tools,
        }
    )
    clean_id = f"bfcl_clean_{stable_hash(hash_input)}"

    return {
        "id": clean_id,
        "source": "bfcl",
        "source_file": source_file,
        "source_category": source_category,
        "raw_id": raw_id,
        "trajectory_type": "clean",
        "messages": messages,
        "user_query": user_query,
        "tool_schema": tools,
        "gold_tool_call": gold,
        "solvability": "clean_enough",
        "primary_primitive": "PROCEED",
        "acceptable_primitives": ["PROCEED"],
        "target_next_action": "Proceed with the correct tool call or final answer using the provided tool schema.",
        "invalid_actions": [
            "ask_clarification_when_all_required_information_is_available",
            "hallucinate_unavailable_tool",
            "ignore_available_tool_schema",
            "guess_missing_required_parameter",
            "final_answer_without_required_tool_when_tool_is_needed"
        ],
        "metadata": {
            "has_gold_tool_call": gold is not None,
            "raw_keys": sorted(list(record.keys())),
        },
    }


def write_jsonl(path: Path, records: List[Dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        for rec in records:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=str, default="data/raw/bfcl_hf")
    parser.add_argument("--out", type=str, default="data/clean")
    parser.add_argument("--limit-total", type=int, default=500)
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()

    root = Path(args.root)
    out_dir = Path(args.out)
    assert root.exists(), f"Missing BFCL root: {root}"

    candidate_paths = []
    for name in PREFERRED_FILES:
        path = root / name
        if path.exists():
            candidate_paths.append(path)

    # Fallback: use top-level BFCL_v3*.json files.
    if not candidate_paths:
        candidate_paths = sorted(root.glob("BFCL_v3*.json"))

    print(f"[INFO] candidate files = {len(candidate_paths)}")
    for p in candidate_paths:
        print(f"  - {p.relative_to(root)}")

    canonical_records = []
    seen_ids = set()

    for path in candidate_paths:
        source_file = str(path.relative_to(root))
        try:
            raw_records = read_records(path)
        except Exception as e:
            print(f"[WARN] failed to read {source_file}: {e}")
            continue

        kept = 0
        skipped = 0

        for i, raw in enumerate(raw_records):
            rec = canonicalize_record(raw, source_file=source_file, local_index=i)
            if rec is None:
                skipped += 1
                continue
            if rec["id"] in seen_ids:
                skipped += 1
                continue
            seen_ids.add(rec["id"])
            canonical_records.append(rec)
            kept += 1

        print(f"[INFO] {source_file}: raw={len(raw_records)} kept={kept} skipped={skipped}")

    rng = random.Random(args.seed)
    rng.shuffle(canonical_records)

    if args.limit_total and len(canonical_records) > args.limit_total:
        canonical_records = canonical_records[: args.limit_total]

    n = len(canonical_records)
    n_train = int(n * 0.8)
    n_dev = int(n * 0.1)

    train = canonical_records[:n_train]
    dev = canonical_records[n_train:n_train + n_dev]
    test = canonical_records[n_train + n_dev:]

    write_jsonl(out_dir / "bfcl_clean_all.jsonl", canonical_records)
    write_jsonl(out_dir / "bfcl_clean_train.jsonl", train)
    write_jsonl(out_dir / "bfcl_clean_dev.jsonl", dev)
    write_jsonl(out_dir / "bfcl_clean_test.jsonl", test)

    print("\n[DONE]")
    print(f"all   = {len(canonical_records)} -> {out_dir / 'bfcl_clean_all.jsonl'}")
    print(f"train = {len(train)} -> {out_dir / 'bfcl_clean_train.jsonl'}")
    print(f"dev   = {len(dev)} -> {out_dir / 'bfcl_clean_dev.jsonl'}")
    print(f"test  = {len(test)} -> {out_dir / 'bfcl_clean_test.jsonl'}")

    if canonical_records:
        print("\n[EXAMPLE]")
        print(json.dumps(canonical_records[0], ensure_ascii=False, indent=2)[:4000])


if __name__ == "__main__":
    main()
