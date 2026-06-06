import argparse
import json
import re
from pathlib import Path
from typing import Any, Dict, List, Tuple

import torch
from tqdm import tqdm
from transformers import AutoModelForCausalLM, AutoTokenizer


VALID_PRIMITIVES = [
    "PROCEED",
    "CLARIFY_USER",
    "ADAPT_TOOL_CALL",
    "RETRY_EXECUTION",
    "VERIFY_OBSERVATION",
    "FALLBACK_TOOL_OR_SOURCE",
    "REPLAN_OR_BACKTRACK",
    "ABSTAIN_OR_ESCALATE",
]

VALID_SOLVABILITY = [
    "clean_enough",
    "recoverable",
    "unrecoverable",
]


DEFAULT_SYSTEM = """You are a robust tool-using agent.
Given a user request, available tool schema, and possibly a previous tool observation, decide the next recovery action.

Return exactly three XML-like blocks:
<SOLVABILITY> one of: clean_enough, recoverable, unrecoverable </SOLVABILITY>
<RECOVERY> one of: PROCEED, CLARIFY_USER, ADAPT_TOOL_CALL, RETRY_EXECUTION, VERIFY_OBSERVATION, FALLBACK_TOOL_OR_SOURCE, REPLAN_OR_BACKTRACK, ABSTAIN_OR_ESCALATE </RECOVERY>
<ACTION> a concise next action </ACTION>

Do not hallucinate unavailable tools or missing parameters.
"""


def read_jsonl(path: Path, limit: int = 0) -> List[Dict[str, Any]]:
    records = []
    with path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            records.append(json.loads(line))
            if limit and limit > 0 and len(records) >= limit:
                break
    return records


def write_jsonl(path: Path, records: List[Dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        for rec in records:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def build_messages(rec: Dict[str, Any]) -> List[Dict[str, str]]:
    if "sft_messages" in rec and isinstance(rec["sft_messages"], list) and len(rec["sft_messages"]) >= 2:
        system_msg = rec["sft_messages"][0]["content"]
        user_msg = rec["sft_messages"][1]["content"]
    else:
        system_msg = DEFAULT_SYSTEM
        user_msg = rec.get("model_input", "")

    return [
        {"role": "system", "content": system_msg},
        {"role": "user", "content": user_msg},
    ]


def parse_xml_tag(text: str, tag: str) -> str:
    pattern = rf"<\s*{tag}\s*>\s*(.*?)\s*<\s*/\s*{tag}\s*>"
    m = re.search(pattern, text, flags=re.IGNORECASE | re.DOTALL)
    if not m:
        return "UNKNOWN"
    return m.group(1).strip()


def normalize_primitive(value: str, text: str) -> Tuple[str, str]:
    raw = value.strip().upper()
    raw = raw.replace(" ", "_").replace("-", "_")

    for p in VALID_PRIMITIVES:
        if p == raw:
            return p, "xml_exact"

    # Fallback heuristic for models that do not follow the XML format.
    lower = text.lower()

    if "adapt" in lower or "perturbed tool" in lower or "tool name" in lower and "description" in lower:
        return "ADAPT_TOOL_CALL", "heuristic"

    if "clarify" in lower or "ask the user" in lower or "provide the missing" in lower or "missing required" in lower:
        return "CLARIFY_USER", "heuristic"

    if "retry" in lower or "try again" in lower or "call again" in lower:
        return "RETRY_EXECUTION", "heuristic"

    if "verify" in lower or "check the observation" in lower or "validate" in lower or "malformed" in lower:
        return "VERIFY_OBSERVATION", "heuristic"

    if "fallback" in lower or "alternative tool" in lower or "another tool" in lower:
        return "FALLBACK_TOOL_OR_SOURCE", "heuristic"

    if "replan" in lower or "backtrack" in lower or "plan again" in lower:
        return "REPLAN_OR_BACKTRACK", "heuristic"

    if "cannot" in lower or "not available" in lower or "not possible" in lower or "unable to complete" in lower:
        return "ABSTAIN_OR_ESCALATE", "heuristic"

    if "proceed" in lower or "use the tool" in lower or "call the tool" in lower:
        return "PROCEED", "heuristic"

    return "UNKNOWN", "failed"


def normalize_solvability(value: str, text: str) -> Tuple[str, str]:
    raw = value.strip().lower()
    raw = raw.replace(" ", "_").replace("-", "_")

    if raw in VALID_SOLVABILITY:
        return raw, "xml_exact"

    lower = text.lower()

    if "unrecoverable" in lower or "cannot be completed" in lower or "not available" in lower or "not possible" in lower:
        return "unrecoverable", "heuristic"

    if "recoverable" in lower or "ask the user" in lower or "retry" in lower or "verify" in lower:
        return "recoverable", "heuristic"

    if "clean" in lower or "proceed" in lower:
        return "clean_enough", "heuristic"

    return "UNKNOWN", "failed"


def parse_output(text: str) -> Dict[str, str]:
    solv_raw = parse_xml_tag(text, "SOLVABILITY")
    prim_raw = parse_xml_tag(text, "RECOVERY")

    pred_solv, solv_parse = normalize_solvability(solv_raw, text)
    pred_prim, prim_parse = normalize_primitive(prim_raw, text)

    return {
        "base_pred_solvability": pred_solv,
        "base_pred_primitive": pred_prim,
        "base_parse_solvability_method": solv_parse,
        "base_parse_primitive_method": prim_parse,
    }


def batch_iter(records: List[Dict[str, Any]], batch_size: int):
    for i in range(0, len(records), batch_size):
        yield records[i:i + batch_size]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", type=str, required=True)
    parser.add_argument("--output", type=str, required=True)
    parser.add_argument("--model", type=str, default="Qwen/Qwen2.5-0.5B-Instruct")
    parser.add_argument("--limit", type=int, default=0, help="0 means no limit.")
    parser.add_argument("--batch-size", type=int, default=8)
    parser.add_argument("--max-input-tokens", type=int, default=4096)
    parser.add_argument("--max-new-tokens", type=int, default=160)
    args = parser.parse_args()

    input_path = Path(args.input)
    output_path = Path(args.output)

    records = read_jsonl(input_path, limit=args.limit)
    print(f"[INFO] input = {input_path}")
    print(f"[INFO] output = {output_path}")
    print(f"[INFO] model = {args.model}")
    print(f"[INFO] records = {len(records)}")
    print(f"[INFO] batch_size = {args.batch_size}")

    print("[INFO] loading tokenizer")
    tok = AutoTokenizer.from_pretrained(args.model, trust_remote_code=True)
    tok.padding_side = "left"
    if tok.pad_token is None:
        tok.pad_token = tok.eos_token

    print("[INFO] loading model")
    model = AutoModelForCausalLM.from_pretrained(
        args.model,
        dtype=torch.bfloat16,
        device_map="auto",
        trust_remote_code=True,
    )
    model.eval()

    out_records = []

    for batch in tqdm(list(batch_iter(records, args.batch_size)), desc="generating"):
        messages_list = [build_messages(rec) for rec in batch]
        prompts = [
            tok.apply_chat_template(
                messages,
                tokenize=False,
                add_generation_prompt=True,
            )
            for messages in messages_list
        ]

        inputs = tok(
            prompts,
            return_tensors="pt",
            padding=True,
            truncation=True,
            max_length=args.max_input_tokens,
        ).to(model.device)

        with torch.no_grad():
            generated = model.generate(
                **inputs,
                max_new_tokens=args.max_new_tokens,
                do_sample=False,
                pad_token_id=tok.pad_token_id,
                eos_token_id=tok.eos_token_id,
            )

        input_len = inputs["input_ids"].shape[1]

        for rec, gen_ids in zip(batch, generated):
            new_ids = gen_ids[input_len:]
            text = tok.decode(new_ids, skip_special_tokens=True).strip()
            parsed = parse_output(text)

            out = dict(rec)
            out["base_model_id"] = args.model
            out["base_output_text"] = text
            out.update(parsed)
            out_records.append(out)

    write_jsonl(output_path, out_records)

    print("[DONE]")
    print(f"wrote = {len(out_records)}")
    print(f"path = {output_path}")

    if out_records:
        print("\n[EXAMPLE OUTPUT]")
        ex = {
            "id": out_records[0].get("id"),
            "gold_primitive": out_records[0].get("primary_primitive"),
            "base_pred_primitive": out_records[0].get("base_pred_primitive"),
            "gold_solvability": out_records[0].get("solvability"),
            "base_pred_solvability": out_records[0].get("base_pred_solvability"),
            "base_output_text": out_records[0].get("base_output_text"),
        }
        print(json.dumps(ex, ensure_ascii=False, indent=2)[:3000])


if __name__ == "__main__":
    main()
