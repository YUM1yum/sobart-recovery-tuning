import argparse
import inspect
import json
import random
from pathlib import Path
from statistics import mean
from typing import Any, Dict, List

import torch
from torch.utils.data import Dataset

from transformers import AutoModelForCausalLM, AutoTokenizer, Trainer, TrainingArguments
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
    Robust chat SFT dataset with assistant-only loss masking.

    Important:
    We do NOT compute labels by subtracting two independently rendered chat templates.
    Instead:
      prompt_text = system + user + assistant generation prefix
      completion_text = assistant content + eos
      input_ids = prompt_ids + completion_ids
      labels = -100 for prompt_ids, completion_ids for assistant answer
    """

    def __init__(self, records: List[Dict[str, Any]], tokenizer, max_length: int):
        self.records = records
        self.tokenizer = tokenizer
        self.max_length = max_length

    def __len__(self):
        return len(self.records)

    def encode_one(self, rec: Dict[str, Any]) -> Dict[str, List[int]]:
        messages = rec["messages"]

        if not isinstance(messages, list) or len(messages) < 3:
            raise ValueError(f"Bad messages format in record: {rec.get('id')}")

        prompt_messages = messages[:-1]
        assistant_content = messages[-1]["content"]

        prompt_text = self.tokenizer.apply_chat_template(
            prompt_messages,
            tokenize=False,
            add_generation_prompt=True,
        )

        completion_text = assistant_content + (self.tokenizer.eos_token or "")

        prompt_ids = self.tokenizer(
            prompt_text,
            add_special_tokens=False,
        )["input_ids"]

        completion_ids = self.tokenizer(
            completion_text,
            add_special_tokens=False,
        )["input_ids"]

        input_ids = prompt_ids + completion_ids
        labels = [-100] * len(prompt_ids) + completion_ids.copy()

        # Left-truncate so the assistant answer remains supervised.
        if len(input_ids) > self.max_length:
            input_ids = input_ids[-self.max_length:]
            labels = labels[-self.max_length:]

        supervised = sum(x != -100 for x in labels)
        if supervised == 0:
            raise ValueError(f"No supervised tokens after truncation for record: {rec.get('id')}")

        return {
            "input_ids": input_ids,
            "attention_mask": [1] * len(input_ids),
            "labels": labels,
        }

    def __getitem__(self, idx: int) -> Dict[str, List[int]]:
        return self.encode_one(self.records[idx])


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

        pad_id = self.tokenizer.pad_token_id
        if pad_id is None:
            pad_id = self.tokenizer.eos_token_id

        input_ids = []
        attention_mask = []
        labels = []

        for f in features:
            pad_len = max_len - len(f["input_ids"])
            input_ids.append(f["input_ids"] + [pad_id] * pad_len)
            attention_mask.append(f["attention_mask"] + [0] * pad_len)
            labels.append(f["labels"] + [-100] * pad_len)

        return {
            "input_ids": torch.tensor(input_ids, dtype=torch.long),
            "attention_mask": torch.tensor(attention_mask, dtype=torch.long),
            "labels": torch.tensor(labels, dtype=torch.long),
        }


def make_training_args(args) -> TrainingArguments:
    kwargs = {
        "output_dir": args.output_dir,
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
        "bf16": bool(args.bf16),
        "fp16": False,
        "optim": "adamw_torch",
        "max_grad_norm": 1.0,
        "report_to": [],
        "remove_unused_columns": False,
        "gradient_checkpointing": bool(args.gradient_checkpointing),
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


def print_dataset_stats(dataset: ChatSFTDataset, n: int = 32):
    counts = []
    lengths = []
    for i in range(min(n, len(dataset))):
        item = dataset[i]
        labels = item["labels"]
        counts.append(sum(x != -100 for x in labels))
        lengths.append(len(item["input_ids"]))

    print("[DATASET TOKEN STATS]")
    print("  inspected:", len(counts))
    print("  supervised_min:", min(counts))
    print("  supervised_max:", max(counts))
    print("  supervised_mean:", round(mean(counts), 2))
    print("  total_min:", min(lengths))
    print("  total_max:", max(lengths))
    print("  total_mean:", round(mean(lengths), 2))
    print("  supervised_first10:", counts[:10])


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
    parser.add_argument("--gradient-checkpointing", type=int, default=0)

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
    tokenizer = AutoTokenizer.from_pretrained(args.model, trust_remote_code=True)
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

    if args.gradient_checkpointing:
        try:
            model.gradient_checkpointing_enable()
            model.enable_input_require_grads()
        except Exception as e:
            print("[WARN] gradient checkpointing setup issue:", repr(e))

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
    print_dataset_stats(train_dataset, n=32)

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
        "script": "train_lora_recovery_v2.py",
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
