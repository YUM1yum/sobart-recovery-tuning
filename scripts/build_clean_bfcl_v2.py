import argparse
import hashlib
import json
import random
import re
from collections import Counter
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple


def stable_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def read_records(path: Path) -> List[Dict[str, Any]]:
    """
    Robustly read JSON list, JSON dict, or JSONL.
    """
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


def compact_json(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True)


def extract_id(record: Dict[str, Any], fallback: Optional[str] = None) -> Optional[str]:
    for key in ["id", "question_id", "raw_id", "test_id"]:
        if key in record and record[key] is not None:
            return str(record[key])
    return fallback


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

    messages: List[Dict[str, str]] = []

    for cand in candidates:
        if isinstance(cand, str):
            if cand.strip():
                return [{"role": "user", "content": cand.strip()}]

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
    user_parts = [
        m.get("content", "")
        for m in messages
        if m.get("role") == "user" and m.get("content")
    ]
    if user_parts:
        return "\n".join(user_parts).strip()
    if messages:
        return messages[-1].get("content", "").strip()
    return ""


def extract_tools(record: Dict[str, Any]) -> Any:
    """
    Single-turn BFCL usually stores tool schemas in `function`.
    Multi-turn BFCL often stores function docs elsewhere; we will handle that in a later step.
    """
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
        "solution",
        "expected",
    ]:
        if key in record:
            return record[key]
    return None


def extract_tool_names_from_gold(gold: Any) -> List[str]:
    names = []

    def visit(x: Any):
        if isinstance(x, dict):
            for k, v in x.items():
                # In BFCL possible_answer, {"ToolName": {...}} is common.
                if isinstance(k, str) and k and not k.startswith("_"):
                    names.append(k)
                visit(v)
        elif isinstance(x, list):
            for y in x:
                visit(y)
        elif isinstance(x, str):
            m = re.match(r"\s*([A-Za-z_][A-Za-z0-9_]*)\s*\(", x)
            if m:
                names.append(m.group(1))

    visit(gold)

    # Deduplicate while preserving order.
    out = []
    seen = set()
    for n in names:
        if n not in seen:
            seen.add(n)
            out.append(n)
    return out


def load_possible_answer_maps(root: Path) -> Dict[str, Dict[str, Dict[str, Any]]]:
    """
    Returns:
      {
        "BFCL_v3_simple.json": {
          "simple_0": {
            "gold": ...,
            "answer_record": ...
          }
        }
      }
    """
    answer_dir = root / "possible_answer"
    maps: Dict[str, Dict[str, Dict[str, Any]]] = {}

    if not answer_dir.exists():
        print(f"[WARN] possible_answer directory not found: {answer_dir}")
        return maps

    answer_files = sorted(answer_dir.glob("BFCL_v3*.json"))
    print(f"[INFO] possible_answer files = {len(answer_files)}")

    for path in answer_files:
        recs = read_records(path)
        d: Dict[str, Dict[str, Any]] = {}

        for i, rec in enumerate(recs):
            rid = extract_id(rec, fallback=f"{path.name}:{i}")
            gold = extract_gold(rec)
            if rid is None:
                continue
            if gold is None:
                continue
            d[str(rid)] = {
                "gold": gold,
                "answer_record": rec,
            }

        maps[path.name] = d
        print(f"  - {path.name}: answers={len(d)}")

    return maps


def canonicalize_record(
    record: Dict[str, Any],
    source_file: str,
    local_index: int,
    answer_maps: Dict[str, Dict[str, Dict[str, Any]]],
    require_gold: bool = True,
) -> Tuple[Optional[Dict[str, Any]], str]:
    raw_id = extract_id(record, fallback=f"{source_file}:{local_index}")

    messages = extract_messages(record)
    user_query = extract_user_query(messages)
    tools = extract_tools(record)

    if not user_query:
        return None, "missing_user_query"
    if tools is None:
        return None, "missing_tool_schema"

    raw_gold = extract_gold(record)
    answer_join_source = "raw" if raw_gold is not None else None

    gold = raw_gold
    possible_answer_record = None

    if gold is None and raw_id is not None:
        joined = answer_maps.get(Path(source_file).name, {}).get(str(raw_id))
        if joined is not None:
            gold = joined["gold"]
            possible_answer_record = joined["answer_record"]
            answer_join_source = "possible_answer"

    if require_gold and gold is None:
        return None, "missing_gold"

    source_category = Path(source_file).stem

    hash_input = compact_json(
        {
            "source_file": source_file,
            "raw_id": raw_id,
            "user_query": user_query,
            "tools": tools,
            "gold": gold,
        }
    )
    clean_id = f"bfcl_clean_{stable_hash(hash_input)}"

    gold_tool_names = extract_tool_names_from_gold(gold)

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
        "gold_tool_call_text": compact_json(gold) if gold is not None else None,
        "gold_tool_names": gold_tool_names,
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
            "answer_join_source": answer_join_source,
            "possible_answer_record": possible_answer_record,
            "raw_keys": sorted(list(record.keys())),
        },
    }, "kept"


def write_jsonl(path: Path, records: List[Dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        for rec in records:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=str, default="data/raw/bfcl_hf")
    parser.add_argument("--out", type=str, default="data/clean_gold")
    parser.add_argument("--limit-total", type=int, default=0, help="0 or negative means no limit.")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--require-gold", type=int, default=1)
    args = parser.parse_args()

    root = Path(args.root)
    out_dir = Path(args.out)
    assert root.exists(), f"Missing BFCL root: {root}"

    answer_maps = load_possible_answer_maps(root)

    # Use top-level BFCL files only. Do not scan possible_answer again here.
    candidate_paths = sorted(root.glob("BFCL_v3*.json"))

    print(f"\n[INFO] candidate raw files = {len(candidate_paths)}")
    for p in candidate_paths:
        print(f"  - {p.relative_to(root)}")

    canonical_records: List[Dict[str, Any]] = []
    seen_ids = set()
    global_reasons = Counter()

    print("\n[BUILD]")
    for path in candidate_paths:
        source_file = str(path.relative_to(root))
        try:
            raw_records = read_records(path)
        except Exception as e:
            print(f"[WARN] failed to read {source_file}: {e}")
            continue

        reasons = Counter()

        for i, raw in enumerate(raw_records):
            rec, reason = canonicalize_record(
                raw,
                source_file=source_file,
                local_index=i,
                answer_maps=answer_maps,
                require_gold=bool(args.require_gold),
            )
            reasons[reason] += 1
            global_reasons[reason] += 1

            if rec is None:
                continue
            if rec["id"] in seen_ids:
                reasons["duplicate"] += 1
                global_reasons["duplicate"] += 1
                continue

            seen_ids.add(rec["id"])
            canonical_records.append(rec)

        print(
            f"[INFO] {source_file}: raw={len(raw_records)} "
            + " ".join([f"{k}={v}" for k, v in reasons.most_common()])
        )

    rng = random.Random(args.seed)
    rng.shuffle(canonical_records)

    if args.limit_total and args.limit_total > 0 and len(canonical_records) > args.limit_total:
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

    print("\n[GLOBAL REASONS]")
    for k, v in global_reasons.most_common():
        print(f"  {k}: {v}")

    print("\n[DONE]")
    print(f"all   = {len(canonical_records)} -> {out_dir / 'bfcl_clean_all.jsonl'}")
    print(f"train = {len(train)} -> {out_dir / 'bfcl_clean_train.jsonl'}")
    print(f"dev   = {len(dev)} -> {out_dir / 'bfcl_clean_dev.jsonl'}")
    print(f"test  = {len(test)} -> {out_dir / 'bfcl_clean_test.jsonl'}")

    if canonical_records:
        print("\n[EXAMPLE]")
        print(json.dumps(canonical_records[0], ensure_ascii=False, indent=2)[:5000])


if __name__ == "__main__":
    main()
