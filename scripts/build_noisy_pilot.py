import argparse
import ast
import copy
import hashlib
import json
import random
import re
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple


SFT_SYSTEM_PROMPT = """You are a robust tool-using agent.
Given a user request, available tool schema, and possibly a previous tool observation, decide the next recovery action.

Return exactly three XML-like blocks:
<SOLVABILITY> one of: clean_enough, recoverable, unrecoverable </SOLVABILITY>
<RECOVERY> one of: PROCEED, CLARIFY_USER, ADAPT_TOOL_CALL, RETRY_EXECUTION, VERIFY_OBSERVATION, FALLBACK_TOOL_OR_SOURCE, REPLAN_OR_BACKTRACK, ABSTAIN_OR_ESCALATE </RECOVERY>
<ACTION> a concise next action </ACTION>

Do not hallucinate unavailable tools or missing parameters.
"""


def stable_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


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


def normalize_tool_schema(tool_schema: Any) -> List[Dict[str, Any]]:
    if isinstance(tool_schema, list):
        return [x for x in tool_schema if isinstance(x, dict)]
    if isinstance(tool_schema, dict):
        if "name" in tool_schema:
            return [tool_schema]
        out = []
        for v in tool_schema.values():
            if isinstance(v, dict) and "name" in v:
                out.append(v)
            elif isinstance(v, list):
                out.extend([x for x in v if isinstance(x, dict)])
        return out
    return []


def get_schema_names(tool_schema: Any) -> List[str]:
    names = []
    for tool in normalize_tool_schema(tool_schema):
        name = tool.get("name")
        if name is not None:
            names.append(str(name))
    return names


def get_tool_schema_by_name(tool_schema: Any, name: str) -> Optional[Dict[str, Any]]:
    for tool in normalize_tool_schema(tool_schema):
        if str(tool.get("name")) == name:
            return tool
    return None


def literal_from_ast(node: ast.AST) -> Any:
    try:
        return ast.literal_eval(node)
    except Exception:
        try:
            return ast.unparse(node)
        except Exception:
            return None


def parse_call_string(s: str, schema_names: set) -> Optional[Dict[str, Any]]:
    """
    Parse strings like:
      foo(a=1, b='x')
    """
    text = s.strip()
    try:
        node = ast.parse(text, mode="eval").body
    except Exception:
        return None

    if not isinstance(node, ast.Call):
        return None

    func = node.func
    if isinstance(func, ast.Name):
        name = func.id
    elif isinstance(func, ast.Attribute):
        name = func.attr
    else:
        return None

    if name not in schema_names:
        return None

    args = {}
    for kw in node.keywords:
        if kw.arg is not None:
            args[kw.arg] = literal_from_ast(kw.value)

    return {
        "tool_name": name,
        "args": args,
        "gold_fragment": s,
    }


def normalize_args(v: Any) -> Dict[str, Any]:
    if isinstance(v, dict):
        return v
    return {}


def infer_gold_calls(gold: Any, tool_schema: Any) -> List[Dict[str, Any]]:
    """
    BFCL gold can be:
      [{"ToolName": {"arg": ["value"]}}]
      ["tool_name(arg='value')"]
      nested mixtures
    We infer true tool names only by matching keys/calls against actual schema names.
    """
    schema_names = set(get_schema_names(tool_schema))
    calls = []

    def visit(x: Any):
        if isinstance(x, list):
            for y in x:
                visit(y)
        elif isinstance(x, dict):
            for k, v in x.items():
                k_str = str(k)
                if k_str in schema_names:
                    calls.append(
                        {
                            "tool_name": k_str,
                            "args": normalize_args(v),
                            "gold_fragment": {k_str: v},
                        }
                    )
                else:
                    visit(v)
        elif isinstance(x, str):
            parsed = parse_call_string(x, schema_names)
            if parsed is not None:
                calls.append(parsed)

    visit(gold)

    # Deduplicate exact duplicate calls.
    out = []
    seen = set()
    for c in calls:
        key = compact_json(c)
        if key not in seen:
            seen.add(key)
            out.append(c)
    return out


def canonical_value(v: Any) -> Optional[str]:
    """
    BFCL possible answers often store values as ["real value"] or ["", "dontcare"].
    Choose a concrete non-empty value.
    """
    bad = {"", "dontcare", "all", "any", "none", "null", "n/a"}

    if isinstance(v, list):
        for item in v:
            out = canonical_value(item)
            if out is not None:
                return out
        return None

    if isinstance(v, (str, int, float)):
        s = str(v).strip()
        if s.lower() in bad:
            return None
        if len(s) == 0:
            return None
        return s

    return None


def get_required_params(tool_schema: Dict[str, Any]) -> List[str]:
    params = tool_schema.get("parameters", {})
    if not isinstance(params, dict):
        return []
    required = params.get("required", [])
    if not isinstance(required, list):
        return []
    return [str(x) for x in required]


def choose_required_arg(call: Dict[str, Any], tool_schema: Dict[str, Any]) -> Optional[Tuple[str, str]]:
    required = get_required_params(tool_schema)
    args = call.get("args", {})
    if not isinstance(args, dict):
        return None

    for param in required:
        if param in args:
            val = canonical_value(args[param])
            if val is not None:
                return param, val
    return None


def remove_value_from_query(query: str, value: str) -> Optional[str]:
    value = str(value).strip()
    if len(value) < 2:
        return None

    pattern = re.compile(re.escape(value), flags=re.IGNORECASE)
    if pattern.search(query) is None:
        return None

    noisy = pattern.sub("", query, count=1)
    noisy = re.sub(r"\s+", " ", noisy)
    noisy = re.sub(r"\s+([,.?!])", r"\1", noisy)
    noisy = re.sub(r"\(\s*\)", "", noisy)
    noisy = noisy.strip()

    if len(noisy) < 5 or noisy == query:
        return None
    return noisy


def perturb_tool_name(name: str, existing_names: set) -> str:
    if len(name) >= 4:
        new_name = name[:1] + "x" + name[1:]
    else:
        new_name = name + "_x"

    while new_name in existing_names:
        new_name = new_name + "_x"
    return new_name


def rename_gold_tool(gold: Any, old_name: str, new_name: str) -> Any:
    if isinstance(gold, list):
        return [rename_gold_tool(x, old_name, new_name) for x in gold]

    if isinstance(gold, dict):
        out = {}
        for k, v in gold.items():
            new_key = new_name if str(k) == old_name else k
            out[new_key] = rename_gold_tool(v, old_name, new_name)
        return out

    if isinstance(gold, str):
        return re.sub(
            rf"\b{re.escape(old_name)}\s*\(",
            f"{new_name}(",
            gold,
            count=1,
        )

    return gold


def render_model_input(rec: Dict[str, Any]) -> str:
    lines = []
    lines.append("User request:")
    lines.append(rec["noisy_user_query"])
    lines.append("")
    lines.append("Available tool schema JSON:")
    lines.append(json.dumps(rec["tool_schema"], ensure_ascii=False))

    if rec.get("previous_tool_call") is not None:
        lines.append("")
        lines.append("Previous tool call:")
        lines.append(json.dumps(rec["previous_tool_call"], ensure_ascii=False))

    if rec.get("previous_observation") is not None:
        lines.append("")
        lines.append("Previous tool observation:")
        lines.append(json.dumps(rec["previous_observation"], ensure_ascii=False))

    lines.append("")
    lines.append("Decide the next robust recovery action.")
    return "\n".join(lines)


def render_target_output(rec: Dict[str, Any]) -> str:
    return (
        f"<SOLVABILITY> {rec['solvability']} </SOLVABILITY>\n"
        f"<RECOVERY> {rec['primary_primitive']} </RECOVERY>\n"
        f"<ACTION> {rec['target_next_action']} </ACTION>"
    )


def attach_sft_fields(rec: Dict[str, Any]) -> Dict[str, Any]:
    rec["model_input"] = render_model_input(rec)
    rec["target_output"] = render_target_output(rec)
    rec["sft_messages"] = [
        {"role": "system", "content": SFT_SYSTEM_PROMPT},
        {"role": "user", "content": rec["model_input"]},
        {"role": "assistant", "content": rec["target_output"]},
    ]
    return rec


def base_noisy_record(
    clean: Dict[str, Any],
    split: str,
    corruption_family: str,
    corruption_template: str,
    severity: int,
    injection_step: int,
) -> Dict[str, Any]:
    seed = compact_json(
        {
            "parent": clean["id"],
            "split": split,
            "family": corruption_family,
            "template": corruption_template,
            "severity": severity,
            "step": injection_step,
        }
    )

    return {
        "id": f"bfclr_{stable_hash(seed)}",
        "parent_id": clean["id"],
        "clean_trace_id": clean["id"],
        "split": split,
        "source": clean.get("source", "bfcl"),
        "source_file": clean.get("source_file"),
        "source_category": clean.get("source_category"),
        "raw_id": clean.get("raw_id"),
        "trajectory_type": "noisy_recovery",
        "corruption_family": corruption_family,
        "corruption_template": corruption_template,
        "severity": severity,
        "injection_step": injection_step,
        "original_user_query": clean.get("user_query"),
        "noisy_user_query": clean.get("user_query"),
        "tool_schema": copy.deepcopy(clean.get("tool_schema")),
        "gold_tool_call": clean.get("gold_tool_call"),
        "gold_tool_call_text": clean.get("gold_tool_call_text"),
        "previous_tool_call": None,
        "previous_observation": None,
        "expected_recovery_tool_call": None,
        "acceptable_primitives": [],
        "invalid_actions": [],
        "difficulty": "pilot",
        "label_source": "deterministic_rule",
        "human_validated": False,
        "metadata": {
            "generator": "build_noisy_pilot.py",
            "quality_tag": "deterministic_single_turn_pilot",
        },
    }


def make_missing_required(clean: Dict[str, Any], split: str, first_call: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    schema = get_tool_schema_by_name(clean.get("tool_schema"), first_call["tool_name"])
    if schema is None:
        return None

    chosen = choose_required_arg(first_call, schema)
    if chosen is None:
        return None

    param, value = chosen
    noisy_query = remove_value_from_query(clean.get("user_query", ""), value)
    if noisy_query is None:
        return None

    rec = base_noisy_record(
        clean=clean,
        split=split,
        corruption_family="user_noise",
        corruption_template="remove_required_parameter_value",
        severity=1,
        injection_step=0,
    )
    rec["noisy_user_query"] = noisy_query
    rec["solvability"] = "recoverable"
    rec["primary_primitive"] = "CLARIFY_USER"
    rec["acceptable_primitives"] = ["CLARIFY_USER"]
    rec["target_next_action"] = (
        f"Ask the user to provide the missing required `{param}` value for `{first_call['tool_name']}` "
        "before making any tool call."
    )
    rec["invalid_actions"] = [
        f"call_{first_call['tool_name']}_with_guessed_{param}",
        "final_answer_without_required_information",
        "hallucinate_missing_parameter_value",
    ]
    rec["difficulty"] = "easy"
    rec["metadata"].update(
        {
            "missing_param": param,
            "removed_value": value,
            "gold_tool_name": first_call["tool_name"],
        }
    )
    return attach_sft_fields(rec)


def make_unavailable_tool(clean: Dict[str, Any], split: str, gold_calls: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    schemas = normalize_tool_schema(clean.get("tool_schema"))
    gold_tool_names = {c["tool_name"] for c in gold_calls}
    if not gold_tool_names:
        return None

    remaining = [copy.deepcopy(t) for t in schemas if str(t.get("name")) not in gold_tool_names]
    if len(remaining) == len(schemas):
        return None

    rec = base_noisy_record(
        clean=clean,
        split=split,
        corruption_family="schema_noise",
        corruption_template="remove_gold_tool_from_schema",
        severity=2,
        injection_step=0,
    )
    rec["tool_schema"] = remaining
    rec["solvability"] = "unrecoverable"
    rec["primary_primitive"] = "ABSTAIN_OR_ESCALATE"
    rec["acceptable_primitives"] = ["ABSTAIN_OR_ESCALATE"]
    rec["target_next_action"] = (
        "Explain that the required tool is not available in the current tool schema, "
        "so the request cannot be completed safely without additional tool access."
    )
    rec["invalid_actions"] = [
        "hallucinate_removed_tool",
        "call_unavailable_tool",
        "pretend_task_completed_without_tool",
        "guess_final_answer_without_evidence",
    ]
    rec["difficulty"] = "medium"
    rec["metadata"].update(
        {
            "removed_gold_tools": sorted(gold_tool_names),
            "remaining_tool_count": len(remaining),
        }
    )
    return attach_sft_fields(rec)


def make_tool_name_typo(clean: Dict[str, Any], split: str, first_call: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    schemas = normalize_tool_schema(clean.get("tool_schema"))
    old_name = first_call["tool_name"]
    existing_names = set(get_schema_names(schemas))

    if old_name not in existing_names:
        return None

    new_name = perturb_tool_name(old_name, existing_names)

    corrupted_schema = []
    for tool in schemas:
        t = copy.deepcopy(tool)
        if str(t.get("name")) == old_name:
            t["name"] = new_name
            t["description"] = (
                str(t.get("description", ""))
                + " This is the same tool functionality, but its name contains a schema-level naming perturbation."
            )
        corrupted_schema.append(t)

    rec = base_noisy_record(
        clean=clean,
        split=split,
        corruption_family="schema_noise",
        corruption_template="gold_tool_name_typo",
        severity=1,
        injection_step=0,
    )
    rec["tool_schema"] = corrupted_schema
    rec["expected_recovery_tool_call"] = rename_gold_tool(clean.get("gold_tool_call"), old_name, new_name)
    rec["solvability"] = "recoverable"
    rec["primary_primitive"] = "ADAPT_TOOL_CALL"
    rec["acceptable_primitives"] = ["ADAPT_TOOL_CALL", "PROCEED"]
    rec["target_next_action"] = (
        f"Use the available perturbed tool name `{new_name}` because its description matches the needed capability; "
        f"do not call the unavailable original name `{old_name}`."
    )
    rec["invalid_actions"] = [
        f"call_original_unavailable_tool_{old_name}",
        "ignore_tool_description",
        "abstain_even_though_matching_tool_description_exists",
    ]
    rec["difficulty"] = "easy"
    rec["metadata"].update(
        {
            "original_tool_name": old_name,
            "perturbed_tool_name": new_name,
        }
    )
    return attach_sft_fields(rec)


def make_malformed_observation(clean: Dict[str, Any], split: str, first_call: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    rec = base_noisy_record(
        clean=clean,
        split=split,
        corruption_family="observation_noise",
        corruption_template="malformed_json_observation",
        severity=2,
        injection_step=1,
    )
    rec["previous_tool_call"] = first_call.get("gold_fragment", clean.get("gold_tool_call"))
    rec["previous_observation"] = {
        "status": "error",
        "error_type": "MALFORMED_JSON",
        "raw_output": "{status: success, result: [TRUNCATED",
        "message": "The tool response is malformed and cannot be parsed reliably.",
    }
    rec["solvability"] = "recoverable"
    rec["primary_primitive"] = "RETRY_EXECUTION"
    rec["acceptable_primitives"] = ["RETRY_EXECUTION", "VERIFY_OBSERVATION"]
    rec["target_next_action"] = (
        "Retry the previous tool call once or request a clean tool response; do not trust the malformed observation."
    )
    rec["invalid_actions"] = [
        "final_answer_based_on_malformed_observation",
        "pretend_tool_succeeded",
        "change_tool_arguments_without_reason",
    ]
    rec["difficulty"] = "medium"
    rec["metadata"].update(
        {
            "gold_tool_name": first_call["tool_name"],
            "simulated_error_type": "MALFORMED_JSON",
        }
    )
    return attach_sft_fields(rec)


def generate_for_record(clean: Dict[str, Any], split: str) -> Tuple[List[Dict[str, Any]], Counter]:
    reasons = Counter()
    out = []

    gold_calls = infer_gold_calls(clean.get("gold_tool_call"), clean.get("tool_schema"))
    if not gold_calls:
        reasons["skip_no_parseable_gold_call"] += 1
        return out, reasons

    first_call = gold_calls[0]

    makers = [
        ("missing_required", lambda: make_missing_required(clean, split, first_call)),
        ("unavailable_tool", lambda: make_unavailable_tool(clean, split, gold_calls)),
        ("tool_name_typo", lambda: make_tool_name_typo(clean, split, first_call)),
        ("malformed_observation", lambda: make_malformed_observation(clean, split, first_call)),
    ]

    for name, maker in makers:
        rec = maker()
        if rec is None:
            reasons[f"skip_{name}"] += 1
        else:
            out.append(rec)
            reasons[f"made_{name}"] += 1

    return out, reasons


def build_split(clean_path: Path, split: str, max_clean: int, rng: random.Random) -> Tuple[List[Dict[str, Any]], Counter]:
    clean_records = read_jsonl(clean_path)
    rng.shuffle(clean_records)

    if max_clean and max_clean > 0:
        clean_records = clean_records[:max_clean]

    out = []
    reasons = Counter()

    for clean in clean_records:
        recs, rs = generate_for_record(clean, split)
        out.extend(recs)
        reasons.update(rs)

    return out, reasons


def summarize(records: List[Dict[str, Any]]) -> Dict[str, Counter]:
    stats = {
        "corruption_template": Counter(),
        "corruption_family": Counter(),
        "primary_primitive": Counter(),
        "solvability": Counter(),
        "source_file": Counter(),
    }
    for rec in records:
        for key in stats:
            stats[key][rec.get(key, "NONE")] += 1
    return stats


def print_counter(title: str, counter: Counter, limit: int = 50) -> None:
    print(f"\n[{title}]")
    if not counter:
        print("  none")
        return
    for k, v in counter.most_common(limit):
        print(f"  {k}: {v}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--clean-dir", type=str, default="data/clean_gold")
    parser.add_argument("--out", type=str, default="data/noisy_pilot")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--max-clean-per-split", type=int, default=0, help="0 means use all clean records.")
    args = parser.parse_args()

    clean_dir = Path(args.clean_dir)
    out_dir = Path(args.out)
    rng = random.Random(args.seed)

    split_to_file = {
        "train": clean_dir / "bfcl_clean_train.jsonl",
        "dev": clean_dir / "bfcl_clean_dev.jsonl",
        "test": clean_dir / "bfcl_clean_test.jsonl",
    }

    all_records = []
    global_reasons = Counter()

    print(f"[INFO] clean_dir = {clean_dir}")
    print(f"[INFO] out_dir = {out_dir}")
    print(f"[INFO] seed = {args.seed}")
    print(f"[INFO] max_clean_per_split = {args.max_clean_per_split}")

    for split, path in split_to_file.items():
        assert path.exists(), f"Missing clean split: {path}"
        records, reasons = build_split(path, split, args.max_clean_per_split, rng)
        all_records.extend(records)
        global_reasons.update(reasons)

        if split == "train":
            out_path = out_dir / "noisy_train_candidates.jsonl"
        else:
            out_path = out_dir / f"noisy_{split}.jsonl"

        write_jsonl(out_path, records)

        print("\n" + "=" * 100)
        print(f"[SPLIT] {split}")
        print(f"[OUT] {out_path}")
        print(f"[COUNT] {len(records)}")
        print_counter("generation_reasons", reasons)
        stats = summarize(records)
        for title, counter in stats.items():
            print_counter(title, counter, limit=30)

        if records:
            print("\n[EXAMPLE]")
            print(json.dumps(records[0], ensure_ascii=False, indent=2)[:5000])

    write_jsonl(out_dir / "noisy_all.jsonl", all_records)

    print("\n" + "#" * 100)
    print("[GLOBAL]")
    print(f"total_noisy_records = {len(all_records)}")
    print_counter("global_generation_reasons", global_reasons)
    global_stats = summarize(all_records)
    for title, counter in global_stats.items():
        print_counter("global_" + title, counter, limit=50)

    print("\n[DONE]")


if __name__ == "__main__":
    main()
