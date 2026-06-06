import argparse
import json
import random
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Dict, List


SFT_SYSTEM_PROMPT = """You are a robust tool-using agent.
Given a user request, available tool schema, and possibly a previous tool observation, decide the next recovery action.

Return exactly three XML-like blocks:
<SOLVABILITY> one of: clean_enough, recoverable, unrecoverable </SOLVABILITY>
<RECOVERY> one of: PROCEED, CLARIFY_USER, ADAPT_TOOL_CALL, RETRY_EXECUTION, VERIFY_OBSERVATION, FALLBACK_TOOL_OR_SOURCE, REPLAN_OR_BACKTRACK, ABSTAIN_OR_ESCALATE </RECOVERY>
<ACTION> a concise next action </ACTION>

Do not hallucinate unavailable tools or missing parameters.
"""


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
        for rec in records:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def compact_json(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True)


def render_clean_model_input(rec: Dict[str, Any]) -> str:
    lines = []
    lines.append("User request:")
    lines.append(rec["user_query"])
    lines.append("")
    lines.append("Available tool schema JSON:")
    lines.append(json.dumps(rec["tool_schema"], ensure_ascii=False))
    lines.append("")
    lines.append("Decide the next robust recovery action.")
    return "\n".join(lines)


def render_clean_target_output(rec: Dict[str, Any]) -> str:
    gold = rec.get("gold_tool_call_text")
    if not gold:
        gold = compact_json(rec.get("gold_tool_call"))

    return (
        "<SOLVABILITY> clean_enough </SOLVABILITY>\n"
        "<RECOVERY> PROCEED </RECOVERY>\n"
        f"<ACTION> Proceed with the correct tool call(s): {gold} </ACTION>"
    )


def to_train_record(rec: Dict[str, Any], arm: str, component: str) -> Dict[str, Any]:
    """
    Convert clean or noisy record into a unified chat-SFT training record.
    Output keeps both:
      - messages: standard chat format for SFTTrainer
      - training_messages: duplicate for clarity
      - prompt/completion: simple fallback format
    """
    out = dict(rec)
    out["training_arm"] = arm
    out["training_component"] = component

    if rec.get("trajectory_type") == "clean":
        model_input = render_clean_model_input(rec)
        target_output = render_clean_target_output(rec)
        train_messages = [
            {"role": "system", "content": SFT_SYSTEM_PROMPT},
            {"role": "user", "content": model_input},
            {"role": "assistant", "content": target_output},
        ]

        # Preserve original BFCL user messages if present.
        out["original_messages"] = rec.get("messages", [])
        out["model_input"] = model_input
        out["target_output"] = target_output
        out["sft_messages"] = train_messages
        out["solvability"] = "clean_enough"
        out["primary_primitive"] = "PROCEED"
        out["acceptable_primitives"] = ["PROCEED"]
        out["selection_bucket"] = "clean_retention"
        out["corruption_family"] = "clean"
        out["corruption_template"] = "clean_retention"

    else:
        train_messages = rec.get("sft_messages")
        if not train_messages:
            raise ValueError(f"No sft_messages for noisy record: {rec.get('id')}")

    out["messages"] = train_messages
    out["training_messages"] = train_messages
    out["prompt"] = out.get("model_input", train_messages[1]["content"])
    out["completion"] = out.get("target_output", train_messages[-1]["content"])
    return out


def sample_without_replacement(pool: List[Dict[str, Any]], n: int, rng: random.Random, name: str) -> List[Dict[str, Any]]:
    if n <= 0:
        return []
    if len(pool) < n:
        raise ValueError(f"Not enough records for {name}: need {n}, have {len(pool)}")
    return rng.sample(pool, n)


def stratified_sample(
    pool: List[Dict[str, Any]],
    n: int,
    rng: random.Random,
    group_key: str = "primary_primitive",
    sort_key: str = None,
    name: str = "pool",
) -> List[Dict[str, Any]]:
    """
    Sample roughly equal counts from each primitive group.
    For SoBaRT boundary, sort_key='boundary_score_pilot' picks high-score examples within each group.
    """
    if n <= 0:
        return []

    groups = defaultdict(list)
    for rec in pool:
        groups[rec.get(group_key, "NONE")].append(rec)

    group_names = sorted(groups.keys())
    if not group_names:
        raise ValueError(f"No groups found for {name}")

    for g in group_names:
        rng.shuffle(groups[g])
        if sort_key is not None:
            groups[g].sort(key=lambda r: r.get(sort_key, 0.0), reverse=True)

    selected = []
    base_quota = n // len(group_names)
    remainder = n % len(group_names)

    for i, g in enumerate(group_names):
        quota = base_quota + (1 if i < remainder else 0)
        take = min(quota, len(groups[g]))
        selected.extend(groups[g][:take])

    # If some groups were too small, fill the rest from remaining pool.
    if len(selected) < n:
        selected_ids = {r["id"] for r in selected}
        remaining = [r for r in pool if r["id"] not in selected_ids]
        rng.shuffle(remaining)
        if sort_key is not None:
            remaining.sort(key=lambda r: r.get(sort_key, 0.0), reverse=True)
        need = n - len(selected)
        if len(remaining) < need:
            raise ValueError(f"Not enough records after stratification for {name}: need {need}, have {len(remaining)}")
        selected.extend(remaining[:need])

    rng.shuffle(selected)
    return selected


def build_clean_plus(clean_train: List[Dict[str, Any]], budget: int, rng: random.Random) -> List[Dict[str, Any]]:
    picked = sample_without_replacement(clean_train, budget, rng, "clean_plus")
    return [to_train_record(r, arm="clean_plus", component="clean_only") for r in picked]


def build_random_noise(
    scored_train: List[Dict[str, Any]],
    clean_train: List[Dict[str, Any]],
    budget: int,
    rng: random.Random,
    clean_ratio: float,
    unrec_ratio: float,
) -> List[Dict[str, Any]]:
    n_clean = int(round(budget * clean_ratio))
    n_unrec = int(round(budget * unrec_ratio))
    n_recoverable = budget - n_clean - n_unrec

    recoverable_pool = [r for r in scored_train if r.get("solvability") == "recoverable"]
    unrecoverable_pool = [r for r in scored_train if r.get("selection_bucket") == "unrecoverable_buffer"]

    recoverable = stratified_sample(
        recoverable_pool,
        n_recoverable,
        rng,
        group_key="primary_primitive",
        sort_key=None,
        name="random_recoverable",
    )
    unrecoverable = sample_without_replacement(unrecoverable_pool, n_unrec, rng, "random_unrecoverable")
    clean = sample_without_replacement(clean_train, n_clean, rng, "random_clean")

    out = []
    out.extend([to_train_record(r, "random_noise", "random_recoverable") for r in recoverable])
    out.extend([to_train_record(r, "random_noise", "unrecoverable_buffer") for r in unrecoverable])
    out.extend([to_train_record(r, "random_noise", "clean_retention") for r in clean])
    rng.shuffle(out)
    return out


def build_sobart_boundary(
    scored_train: List[Dict[str, Any]],
    clean_train: List[Dict[str, Any]],
    budget: int,
    rng: random.Random,
    clean_ratio: float,
    unrec_ratio: float,
) -> List[Dict[str, Any]]:
    n_clean = int(round(budget * clean_ratio))
    n_unrec = int(round(budget * unrec_ratio))
    n_boundary = budget - n_clean - n_unrec

    boundary_pool = [r for r in scored_train if r.get("selection_bucket") == "boundary_recoverable"]
    unrecoverable_pool = [r for r in scored_train if r.get("selection_bucket") == "unrecoverable_buffer"]

    boundary = stratified_sample(
        boundary_pool,
        n_boundary,
        rng,
        group_key="primary_primitive",
        sort_key="boundary_score_pilot",
        name="sobart_boundary",
    )
    unrecoverable = sample_without_replacement(unrecoverable_pool, n_unrec, rng, "sobart_unrecoverable")
    clean = sample_without_replacement(clean_train, n_clean, rng, "sobart_clean")

    out = []
    out.extend([to_train_record(r, "sobart_boundary", "boundary_recoverable") for r in boundary])
    out.extend([to_train_record(r, "sobart_boundary", "unrecoverable_buffer") for r in unrecoverable])
    out.extend([to_train_record(r, "sobart_boundary", "clean_retention") for r in clean])
    rng.shuffle(out)
    return out


def build_easy_recoverable(
    scored_train: List[Dict[str, Any]],
    clean_train: List[Dict[str, Any]],
    budget: int,
    rng: random.Random,
    clean_ratio: float,
    unrec_ratio: float,
) -> List[Dict[str, Any]]:
    """
    Optional diagnostic ablation:
    train on examples the base model already gets right.
    This is not the main baseline, but useful later.
    """
    n_clean = int(round(budget * clean_ratio))
    n_unrec = int(round(budget * unrec_ratio))
    n_easy = budget - n_clean - n_unrec

    easy_pool = [r for r in scored_train if r.get("selection_bucket") == "easy_recoverable"]
    unrecoverable_pool = [r for r in scored_train if r.get("selection_bucket") == "unrecoverable_buffer"]

    easy = stratified_sample(
        easy_pool,
        n_easy,
        rng,
        group_key="primary_primitive",
        sort_key=None,
        name="easy_recoverable",
    )
    unrecoverable = sample_without_replacement(unrecoverable_pool, n_unrec, rng, "easy_unrecoverable")
    clean = sample_without_replacement(clean_train, n_clean, rng, "easy_clean")

    out = []
    out.extend([to_train_record(r, "easy_recoverable", "easy_recoverable") for r in easy])
    out.extend([to_train_record(r, "easy_recoverable", "unrecoverable_buffer") for r in unrecoverable])
    out.extend([to_train_record(r, "easy_recoverable", "clean_retention") for r in clean])
    rng.shuffle(out)
    return out


def summarize(records: List[Dict[str, Any]]) -> Dict[str, Counter]:
    stats = {
        "training_arm": Counter(),
        "training_component": Counter(),
        "primary_primitive": Counter(),
        "solvability": Counter(),
        "selection_bucket": Counter(),
        "corruption_template": Counter(),
        "corruption_family": Counter(),
    }
    for rec in records:
        for k in stats:
            stats[k][rec.get(k, "NONE")] += 1
    return stats


def print_summary(name: str, records: List[Dict[str, Any]]) -> None:
    print("\n" + "=" * 100)
    print(f"[SET] {name}")
    print(f"[COUNT] {len(records)}")
    stats = summarize(records)
    for title, counter in stats.items():
        print(f"\n[{title}]")
        for k, v in counter.most_common(50):
            print(f"  {k}: {v}")

    if records:
        print("\n[EXAMPLE]")
        compact = {
            "id": records[0].get("id"),
            "training_arm": records[0].get("training_arm"),
            "training_component": records[0].get("training_component"),
            "primary_primitive": records[0].get("primary_primitive"),
            "solvability": records[0].get("solvability"),
            "selection_bucket": records[0].get("selection_bucket"),
            "corruption_template": records[0].get("corruption_template"),
            "messages": records[0].get("messages"),
        }
        print(json.dumps(compact, ensure_ascii=False, indent=2)[:4000])


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--scored-train", type=str, default="outputs/base_rollouts/qwen25_05b_train_scored.jsonl")
    parser.add_argument("--clean-train", type=str, default="data/clean_gold/bfcl_clean_train.jsonl")
    parser.add_argument("--out-dir", type=str, default="data/train_sets")
    parser.add_argument("--budget", type=int, default=2000)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--clean-ratio", type=float, default=0.20)
    parser.add_argument("--unrec-ratio", type=float, default=0.10)
    parser.add_argument("--make-easy-ablation", type=int, default=1)
    args = parser.parse_args()

    rng = random.Random(args.seed)

    scored_train = read_jsonl(Path(args.scored_train))
    clean_train = read_jsonl(Path(args.clean_train))
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    print(f"[INFO] scored_train = {args.scored_train} n={len(scored_train)}")
    print(f"[INFO] clean_train = {args.clean_train} n={len(clean_train)}")
    print(f"[INFO] budget = {args.budget}")
    print(f"[INFO] seed = {args.seed}")
    print(f"[INFO] clean_ratio = {args.clean_ratio}")
    print(f"[INFO] unrec_ratio = {args.unrec_ratio}")

    sets = {}

    sets[f"clean_plus_{args.budget}"] = build_clean_plus(clean_train, args.budget, rng)

    sets[f"random_noise_{args.budget}"] = build_random_noise(
        scored_train,
        clean_train,
        args.budget,
        rng,
        clean_ratio=args.clean_ratio,
        unrec_ratio=args.unrec_ratio,
    )

    sets[f"sobart_boundary_{args.budget}"] = build_sobart_boundary(
        scored_train,
        clean_train,
        args.budget,
        rng,
        clean_ratio=args.clean_ratio,
        unrec_ratio=args.unrec_ratio,
    )

    if args.make_easy_ablation:
        sets[f"easy_recoverable_{args.budget}"] = build_easy_recoverable(
            scored_train,
            clean_train,
            args.budget,
            rng,
            clean_ratio=args.clean_ratio,
            unrec_ratio=args.unrec_ratio,
        )

    for name, records in sets.items():
        path = out_dir / f"{name}.jsonl"
        write_jsonl(path, records)
        print_summary(name, records)
        print(f"[WROTE] {path}")

    print("\n[DONE]")


if __name__ == "__main__":
    main()
