import argparse
import json
import math
from collections import Counter
from pathlib import Path
from statistics import mean
from typing import Any, Dict, List

import torch
from transformers import AutoModelForCausalLM, AutoTokenizer


def read_jsonl(path: Path, limit: int = 0) -> List[Dict[str, Any]]:
    records = []
    with path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                records.append(json.loads(line))
            if limit and len(records) >= limit:
                break
    return records


def encode_record(rec, tok, max_length):
    messages = rec["messages"]
    prompt_messages = messages[:-1]
    assistant_content = messages[-1]["content"]

    prompt_text = tok.apply_chat_template(
        prompt_messages,
        tokenize=False,
        add_generation_prompt=True,
    )
    completion_text = assistant_content + (tok.eos_token or "")

    prompt_ids = tok(prompt_text, add_special_tokens=False)["input_ids"]
    completion_ids = tok(completion_text, add_special_tokens=False)["input_ids"]

    input_ids = prompt_ids + completion_ids
    labels = [-100] * len(prompt_ids) + completion_ids.copy()

    if len(input_ids) > max_length:
        input_ids = input_ids[-max_length:]
        labels = labels[-max_length:]

    supervised = sum(x != -100 for x in labels)
    if supervised == 0:
        raise ValueError(f"No supervised tokens: {rec.get('id')}")

    return {
        "id": rec.get("id"),
        "input_ids": input_ids,
        "attention_mask": [1] * len(input_ids),
        "labels": labels,
        "supervised": supervised,
        "total_len": len(input_ids),
        "primitive": rec.get("primary_primitive"),
        "component": rec.get("training_component"),
    }


def collate(items, tok, pad_to_multiple_of=8):
    max_len = max(len(x["input_ids"]) for x in items)
    if pad_to_multiple_of:
        rem = max_len % pad_to_multiple_of
        if rem:
            max_len += pad_to_multiple_of - rem

    pad_id = tok.pad_token_id
    if pad_id is None:
        pad_id = tok.eos_token_id

    input_ids = []
    attention_mask = []
    labels = []

    for x in items:
        pad_len = max_len - len(x["input_ids"])
        input_ids.append(x["input_ids"] + [pad_id] * pad_len)
        attention_mask.append(x["attention_mask"] + [0] * pad_len)
        labels.append(x["labels"] + [-100] * pad_len)

    return {
        "input_ids": torch.tensor(input_ids, dtype=torch.long),
        "attention_mask": torch.tensor(attention_mask, dtype=torch.long),
        "labels": torch.tensor(labels, dtype=torch.long),
    }


def is_finite_number(x):
    return x is not None and math.isfinite(float(x))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", type=str, default="Qwen/Qwen2.5-0.5B-Instruct")
    parser.add_argument("--train-file", type=str, required=True)
    parser.add_argument("--max-length", type=int, default=2048)
    parser.add_argument("--batch-size", type=int, default=4)
    parser.add_argument("--dtype", type=str, choices=["bf16", "fp32"], default="bf16")
    parser.add_argument("--limit", type=int, default=0)
    args = parser.parse_args()

    print("[INFO] model:", args.model)
    print("[INFO] train_file:", args.train_file)
    print("[INFO] max_length:", args.max_length)
    print("[INFO] batch_size:", args.batch_size)
    print("[INFO] dtype:", args.dtype)

    records = read_jsonl(Path(args.train_file), args.limit)
    print("[INFO] records:", len(records))

    tok = AutoTokenizer.from_pretrained(args.model, trust_remote_code=True)
    if tok.pad_token is None:
        tok.pad_token = tok.eos_token
    tok.padding_side = "right"

    encoded = []
    skipped = 0
    for rec in records:
        try:
            encoded.append(encode_record(rec, tok, args.max_length))
        except Exception as e:
            skipped += 1
            print("[BAD_ENCODE]", rec.get("id"), repr(e))

    print("[INFO] encoded:", len(encoded))
    print("[INFO] skipped:", skipped)

    sup_counts = [x["supervised"] for x in encoded]
    total_lens = [x["total_len"] for x in encoded]
    primitives = Counter(x["primitive"] for x in encoded)
    components = Counter(x["component"] for x in encoded)

    print("\n[TOKEN STATS]")
    print("  supervised_min:", min(sup_counts))
    print("  supervised_max:", max(sup_counts))
    print("  supervised_mean:", round(mean(sup_counts), 2))
    print("  total_min:", min(total_lens))
    print("  total_max:", max(total_lens))
    print("  total_mean:", round(mean(total_lens), 2))

    print("\n[PRIMITIVES]")
    for k, v in primitives.most_common():
        print(f"  {k}: {v}")

    print("\n[COMPONENTS]")
    for k, v in components.most_common():
        print(f"  {k}: {v}")

    dtype = torch.bfloat16 if args.dtype == "bf16" else torch.float32

    print("\n[INFO] loading model")
    model = AutoModelForCausalLM.from_pretrained(
        args.model,
        dtype=dtype,
        device_map="auto",
        trust_remote_code=True,
    )
    model.eval()

    finite_batches = 0
    nonfinite_batches = 0
    zero_loss_batches = 0

    with torch.no_grad():
        for start in range(0, len(encoded), args.batch_size):
            batch_items = encoded[start:start + args.batch_size]
            batch = collate(batch_items, tok)
            batch = {k: v.to(model.device) for k, v in batch.items()}

            out = model(**batch)
            loss = float(out.loss.detach().cpu())

            if not is_finite_number(loss):
                nonfinite_batches += 1
                print("\n[NONFINITE_BATCH]", start, "loss=", loss)
                print("ids:", [x["id"] for x in batch_items])

                # Check each sample individually.
                for item in batch_items:
                    one = collate([item], tok)
                    one = {k: v.to(model.device) for k, v in one.items()}
                    one_out = model(**one)
                    one_loss = float(one_out.loss.detach().cpu())
                    print(
                        "  [ONE]",
                        item["id"],
                        "loss=",
                        one_loss,
                        "supervised=",
                        item["supervised"],
                        "len=",
                        item["total_len"],
                        "primitive=",
                        item["primitive"],
                    )
            else:
                finite_batches += 1
                if abs(loss) < 1e-12:
                    zero_loss_batches += 1
                    print("\n[ZERO_LOSS_BATCH]", start, "loss=", loss)
                    print("ids:", [x["id"] for x in batch_items])
                if start < args.batch_size * 3:
                    print("[BATCH]", start, "loss=", round(loss, 6))

    print("\n[SUMMARY]")
    print("  finite_batches:", finite_batches)
    print("  nonfinite_batches:", nonfinite_batches)
    print("  zero_loss_batches:", zero_loss_batches)
    print("[DONE]")


if __name__ == "__main__":
    main()
