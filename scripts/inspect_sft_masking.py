import argparse
import json
from pathlib import Path
from statistics import mean

from transformers import AutoTokenizer


def read_jsonl(path, limit=0):
    records = []
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                records.append(json.loads(line))
            if limit and len(records) >= limit:
                break
    return records


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", type=str, default="Qwen/Qwen2.5-0.5B-Instruct")
    parser.add_argument("--train-file", type=str, required=True)
    parser.add_argument("--limit", type=int, default=64)
    parser.add_argument("--max-length", type=int, default=2048)
    args = parser.parse_args()

    tok = AutoTokenizer.from_pretrained(args.model, trust_remote_code=True)
    if tok.pad_token is None:
        tok.pad_token = tok.eos_token

    records = read_jsonl(args.train_file, args.limit)

    old_counts = []
    new_counts = []
    total_counts = []

    for rec in records:
        messages = rec["messages"]
        prompt_messages = messages[:-1]
        assistant_content = messages[-1]["content"]

        # Old style: compare separately rendered full vs prompt.
        old_prompt_text = tok.apply_chat_template(
            prompt_messages,
            tokenize=False,
            add_generation_prompt=True,
        )
        old_full_text = tok.apply_chat_template(
            messages,
            tokenize=False,
            add_generation_prompt=False,
        )
        old_prompt_ids = tok(old_prompt_text, add_special_tokens=False)["input_ids"]
        old_full_ids = tok(old_full_text, add_special_tokens=False)["input_ids"]
        old_labels = old_full_ids.copy()
        old_prompt_len = min(len(old_prompt_ids), len(old_labels))
        old_labels[:old_prompt_len] = [-100] * old_prompt_len
        if len(old_labels) > args.max_length:
            old_labels = old_labels[-args.max_length:]
        old_supervised = sum(x != -100 for x in old_labels)

        # New style: prompt + assistant content directly.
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

        if len(input_ids) > args.max_length:
            input_ids = input_ids[-args.max_length:]
            labels = labels[-args.max_length:]

        new_supervised = sum(x != -100 for x in labels)

        old_counts.append(old_supervised)
        new_counts.append(new_supervised)
        total_counts.append(len(input_ids))

    def show(name, values):
        print(f"[{name}]")
        print("  n:", len(values))
        print("  min:", min(values))
        print("  max:", max(values))
        print("  mean:", round(mean(values), 2))
        print("  first20:", values[:20])

    print("[FILE]", args.train_file)
    show("old_supervised_token_count", old_counts)
    show("new_supervised_token_count", new_counts)
    show("new_total_token_count", total_counts)

    print("\n[EXAMPLE COMPLETION]")
    print(records[0]["messages"][-1]["content"][:1000])


if __name__ == "__main__":
    main()
