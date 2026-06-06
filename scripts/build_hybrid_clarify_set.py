import argparse
import json
import random
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List, Callable


def read_jsonl(path: Path) -> List[Dict[str, Any]]:
    records = []
    with path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                records.append(json.loads(line))
    return records


def write_jsonl(path: Path, records: List[Dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        for r in records:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")


def sample_exact(
    records: List[Dict[str, Any]],
    predicate: Callable[[Dict[str, Any]], bool],
    n: int,
    rng: random.Random,
    name: str,
) -> List[Dict[str, Any]]:
    pool = [r for r in records if predicate(r)]
    if len(pool) < n:
        raise ValueError(f"Not enough records for {name}: need={n}, have={len(pool)}")
    rng.shuffle(pool)
    return pool[:n]


def clone_for_hybrid(rec: Dict[str, Any], component: str) -> Dict[str, Any]:
    out = dict(rec)
    out["training_arm"] = "sobart_hybrid_clarify"
    out["training_component"] = component
    out["hybrid_source_original_arm"] = rec.get("training_arm")
    out["hybrid_source_original_component"] = rec.get("training_component")

    # Keep messages/prompt/completion unchanged.
    # This is important: we are testing selection, not target rewriting.
    return out


def summarize(records: List[Dict[str, Any]]) -> None:
    keys = [
        "training_arm",
        "training_component",
        "hybrid_source_original_arm",
        "hybrid_source_original_component",
        "primary_primitive",
        "solvability",
        "selection_bucket",
        "corruption_template",
        "corruption_family",
    ]

    print(f"[COUNT] {len(records)}")

    for key in keys:
        c = Counter(r.get(key, "NONE") for r in records)
        print(f"\n[{key}]")
        for k, v in c.most_common(50):
            print(f"  {k}: {v}")

    print("\n[EXAMPLE]")
    if records:
        compact = {
            "id": records[0].get("id"),
            "training_arm": records[0].get("training_arm"),
            "training_component": records[0].get("training_component"),
            "hybrid_source_original_arm": records[0].get("hybrid_source_original_arm"),
            "primary_primitive": records[0].get("primary_primitive"),
            "solvability": records[0].get("solvability"),
            "selection_bucket": records[0].get("selection_bucket"),
            "corruption_template": records[0].get("corruption_template"),
            "completion": records[0].get("completion", "")[:1000],
        }
        print(json.dumps(compact, ensure_ascii=False, indent=2))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--random-train", type=str, default="data/train_sets/random_noise_2000.jsonl")
    parser.add_argument("--sobart-train", type=str, default="data/train_sets/sobart_boundary_2000.jsonl")
    parser.add_argument("--out", type=str, default="data/train_sets/sobart_hybrid_clarify_2000.jsonl")
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()

    rng = random.Random(args.seed)

    random_records = read_jsonl(Path(args.random_train))
    sobart_records = read_jsonl(Path(args.sobart_train))

    print("[INFO] random records:", len(random_records), args.random_train)
    print("[INFO] sobart records:", len(sobart_records), args.sobart_train)

    # Target budget = 2000.
    # 20% clean, 10% unrecoverable, 70% recoverable split over CLARIFY/ADAPT/RETRY.
    clean_n = 400
    unrec_n = 200
    clarify_n = 467
    adapt_n = 467
    retry_n = 466

    clean = sample_exact(
        sobart_records,
        lambda r: r.get("training_component") == "clean_retention"
        or r.get("selection_bucket") == "clean_retention"
        or r.get("primary_primitive") == "PROCEED",
        clean_n,
        rng,
        "clean_retention_from_sobart",
    )

    unrec = sample_exact(
        sobart_records,
        lambda r: r.get("primary_primitive") == "ABSTAIN_OR_ESCALATE",
        unrec_n,
        rng,
        "unrecoverable_from_sobart",
    )

    clarify = sample_exact(
        random_records,
        lambda r: r.get("primary_primitive") == "CLARIFY_USER",
        clarify_n,
        rng,
        "clarify_from_random",
    )

    adapt = sample_exact(
        sobart_records,
        lambda r: r.get("primary_primitive") == "ADAPT_TOOL_CALL",
        adapt_n,
        rng,
        "adapt_from_sobart",
    )

    retry = sample_exact(
        sobart_records,
        lambda r: r.get("primary_primitive") == "RETRY_EXECUTION",
        retry_n,
        rng,
        "retry_from_sobart",
    )

    out = []
    out += [clone_for_hybrid(r, "clean_retention_from_sobart") for r in clean]
    out += [clone_for_hybrid(r, "unrecoverable_from_sobart") for r in unrec]
    out += [clone_for_hybrid(r, "clarify_from_random") for r in clarify]
    out += [clone_for_hybrid(r, "adapt_from_sobart") for r in adapt]
    out += [clone_for_hybrid(r, "retry_from_sobart") for r in retry]

    ids = [r["id"] for r in out]
    dup_count = len(ids) - len(set(ids))
    if dup_count:
        raise ValueError(f"Duplicate ids detected in hybrid set: {dup_count}")

    rng.shuffle(out)

    write_jsonl(Path(args.out), out)

    print("\n[DONE]")
    print("[WROTE]", args.out)
    summarize(out)


if __name__ == "__main__":
    main()
