import argparse
import inspect
import json
import os
import random
from pathlib import Path
from typing import Any, Dict, List

import torch
from torch.utils.data import Dataset

from transformers import (
    AutoModelForCausalLM,
    AutoTokenizer,
    Trainer,
    TrainingArguments,
)

from peft import LoraConfig, TaskType, get_peft_model


def read_jsonl(path: Path, limit: int = 0, seed: int = 42) -> List[Dict[str, Any]]:
    records = []
    with path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                records.append(json.loads(line))

    if limit and limit > 0 and len(records) > limit:
        rng = random.Random(seed)
        rng.shuffle(records)
        records = records[:limit]

    return records


class ChatSFTDataset(Dataset):
    """
    Chat SFT dataset with assistant-only loss masking.

    Each JSONL record must have:
      messages = [
        {"role": "system", "content": "..."},
        {"role": "user", "content": "..."},
        {"role": "assistant", "content": "..."}
      ]

    We train only on assistant tokens.
    """

    def __init__(self, records: List[Dict[str, Any]], tokenizer, max_length: int):
        self.records = records
        self.tokenizer = tokenizer
        self.max_length = max_length

    def __len__(self):
        return len(self.records)

    def __getitem__(self, idx: int) -> Dict[str, List[int]]:
        rec = self.records[idx]
        messages = rec["messages"]

        if not isinstance(messages, list) or len(messages) < 3:
            raise ValueError(f"Bad messages format in record: {rec.get('id')}")

        prompt_messages = messages[:-1]
        full_messages = messages

        prompt_text = self.tokenizer.apply_chat_template(
            prompt_messages,
            tokenize=False,
            add_generation_prompt=True,
        )

        full_text = self.tokenizer.apply_chat_template(
            full_messages,
            tokenize=False,
            add_generation_prompt=False,
        )

        prompt_ids = self.tokenizer(
            prompt_text,
            add_special_tokens=False,
        )["input_ids"]

        full_ids = self.tokenizer(
            full_text,
            add_special_tokens=False,
        )["input_ids"]

        labels = full_ids.copy()
        prompt_len = min(len(prompt_ids), len(labels))
        labels[:prompt_len] = [-100] * prompt_len

        # Left truncate to preserve assistant answer at the end.
        if len(full_ids) > self.max_length:
            overflow = len(full_ids) - self.max_length
            full_ids = full_ids[overflow:]
            labels = labels[overflow:]

        # In rare cases the assistant span may be truncated away.
        # Keep the final token supervised to avoid all -100 labels.
        if all(x == -100 for x in labels):
            labels[-1] = full_ids[-1]

        return {
            "input_ids": full_ids,
            "attention_mask": [1] * len(full_ids),
            "labels": labels,
        }


class CausalDataCollator:
    def __init__(self, tokenizer, pad_to_multiple_of: int = 8):
        self.tokenizer = tokenizer
        self.pad_to_multiple_of = pad_to_multiple_of

    def __call__(self, features: List[Dict[str, List[int]]]) -> Dict[str, torch.Tensor]:
        max_len = max(len(f["input_ids"]) for f in features)

        if self.pad_to_multiple_of:
            remainder = max_len % self.pad_to_multiple_of
            if remainder:
                max_len += self.pad_to_multiple_of - remainder

        batch_input_ids = []
        batch_attention_mask = []
        batch_labels = []

        pad_id = self.tokenizer.pad_token_id
        if pad_id is None:
            pad_id = self.tokenizer.eos_token_id

        for f in features:
            length = len(f["input_ids"])
            pad_len = max_len - length

            batch_input_ids.append(f["input_ids"] + [pad_id] * pad_len)
            batch_attention_mask.append(f["attention_mask"] + [0] * pad_len)
            batch_labels.append(f["labels"] + [-100] * pad_len)

        return {
            "input_ids": torch.tensor(batch_input_ids, dtype=torch.long),
            "attention_mask": torch.tensor(batch_attention_mask, dtype=torch.long),
            "labels": torch.tensor(batch_labels, dtype=torch.long),
        }


def make_training_args(args) -> TrainingArguments:
    """
    TrainingArguments names can differ slightly across transformers versions.
    We filter kwargs by the installed signature.
    """
    kwargs = {
        "output_dir": args.output_dir,
        "overwrite_output_dir": True,
        "num_train_epochs": args.epochs,
        "max_steps": args.max_steps if args.max_steps and args.max_steps > 0 else -1,
        "per_device_train_batch_size": args.per_device_train_batch_size,
        "gradient_accumulation_steps": args.gradient_accumulation_steps,
        "learning_rate": args.learning_rate,
        "warmup_ratio": args.warmup_ratio,
        "lr_scheduler_type": "cosine",
        "logging_steps": args.logging_steps,
        "save_strategy": "epoch",
        "save_total_limit": 2,
        "bf16": args.bf16,
        "fp16": False,
        "optim": "adamw_torch",
        "max_grad_norm": 1.0,
        "report_to": [],
        "remove_unused_columns": False,
        "gradient_checkpointing": args.gradient_checkpointing,
        "dataloader_num_workers": 2,
        "disable_tqdm": False,
    }

    sig = inspect.signature(TrainingArguments.__init__)
    accepted = set(sig.parameters.keys())
    filtered = {k: v for k, v in kwargs.items() if k in accepted}

    dropped = sorted(set(kwargs.keys()) - set(filtered.keys()))
    if dropped:
        print("[WARN] Dropped unsupported TrainingArguments keys:", dropped)

    return TrainingArguments(**filtered)


def parse_target_modules(value: str) -> List[str]:
    return [x.strip() for x in value.split(",") if x.strip()]


def main():
    parser = argparse.ArgumentParser()

    parser.add_argument("--model", type=str, default="Qwen/Qwen2.5-0.5B-Instruct")
    parser.add_argument("--train-file", type=str, required=True)
    parser.add_argument("--output-dir", type=str, required=True)

    parser.add_argument("--limit-train", type=int, default=0)
    parser.add_argument("--seed", type=int, default=42)

    parser.add_argument("--max-length", type=int, default=2048)
    parser.add_argument("--epochs", type=float, default=1.0)
    parser.add_argument("--max-steps", type=int, default=0)

    parser.add_argument("--per-device-train-batch-size", type=int, default=4)
    parser.add_argument("--gradient-accumulation-steps", type=int, default=8)
    parser.add_argument("--learning-rate", type=float, default=2e-4)
    parser.add_argument("--warmup-ratio", type=float, default=0.03)
    parser.add_argument("--logging-steps", type=int, default=5)

    parser.add_argument("--lora-r", type=int, default=16)
    parser.add_argument("--lora-alpha", type=int, default=32)
    parser.add_argument("--lora-dropout", type=float, default=0.05)
    parser.add_argument(
        "--target-modules",
        type=str,
        default="q_proj,k_proj,v_proj,o_proj,gate_proj,up_proj,down_proj",
    )

    parser.add_argument("--bf16", type=int, default=1)
    parser.add_argument("--gradient-checkpointing", type=int, default=1)

    args = parser.parse_args()

    torch.manual_seed(args.seed)
    random.seed(args.seed)

    print("[INFO] model:", args.model)
    print("[INFO] train_file:", args.train_file)
    print("[INFO] output_dir:", args.output_dir)
    print("[INFO] limit_train:", args.limit_train)
    print("[INFO] max_length:", args.max_length)

    train_records = read_jsonl(Path(args.train_file), limit=args.limit_train, seed=args.seed)
    print("[INFO] train records:", len(train_records))

    print("[INFO] loading tokenizer")
    tokenizer = AutoTokenizer.from_pretrained(
        args.model,
        trust_remote_code=True,
    )
    tokenizer.padding_side = "right"
    if tokenizer.pad_token is None:
        tokenizer.pad_token = tokenizer.eos_token

    print("[INFO] loading model")
    model = AutoModelForCausalLM.from_pretrained(
        args.model,
        dtype=torch.bfloat16 if args.bf16 else torch.float32,
        device_map="auto",
        trust_remote_code=True,
    )

    if hasattr(model.config, "use_cache"):
        model.config.use_cache = False

    target_modules = parse_target_modules(args.target_modules)
    print("[INFO] target_modules:", target_modules)

    lora_config = LoraConfig(
        task_type=TaskType.CAUSAL_LM,
        r=args.lora_r,
        lora_alpha=args.lora_alpha,
        lora_dropout=args.lora_dropout,
        target_modules=target_modules,
        bias="none",
        inference_mode=False,
    )

    model = get_peft_model(model, lora_config)
    model.print_trainable_parameters()

    train_dataset = ChatSFTDataset(
        records=train_records,
        tokenizer=tokenizer,
        max_length=args.max_length,
    )

    data_collator = CausalDataCollator(tokenizer)

    training_args = make_training_args(args)

    trainer = Trainer(
        model=model,
        args=training_args,
        train_dataset=train_dataset,
        data_collator=data_collator,
    )

    print("[INFO] starting training")
    trainer.train()

    print("[INFO] saving adapter and tokenizer")
    trainer.save_model(args.output_dir)
    tokenizer.save_pretrained(args.output_dir)

    meta = {
        "model": args.model,
        "train_file": args.train_file,
        "output_dir": args.output_dir,
        "limit_train": args.limit_train,
        "max_length": args.max_length,
        "epochs": args.epochs,
        "max_steps": args.max_steps,
        "per_device_train_batch_size": args.per_device_train_batch_size,
        "gradient_accumulation_steps": args.gradient_accumulation_steps,
        "learning_rate": args.learning_rate,
        "lora_r": args.lora_r,
        "lora_alpha": args.lora_alpha,
        "lora_dropout": args.lora_dropout,
        "target_modules": target_modules,
        "seed": args.seed,
    }

    Path(args.output_dir).mkdir(parents=True, exist_ok=True)
    Path(args.output_dir, "training_meta.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    print("[DONE]")
    print("[SAVED]", args.output_dir)


if __name__ == "__main__":
    main()
