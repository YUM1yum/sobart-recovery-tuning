import argparse
import json
from pathlib import Path


KEYS = [
    "model",
    "max_length",
    "epochs",
    "max_steps",
    "per_device_train_batch_size",
    "gradient_accumulation_steps",
    "learning_rate",
    "lora_r",
    "lora_alpha",
    "lora_dropout",
    "target_modules",
    "seed",
]


def load_meta(path):
    p = Path(path) / "training_meta.json"
    if not p.exists():
        raise FileNotFoundError(p)
    return json.loads(p.read_text(encoding="utf-8"))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--dirs", nargs="+", required=True)
    args = parser.parse_args()

    metas = {}
    for d in args.dirs:
        metas[d] = load_meta(d)

    print("[DIRS]")
    for d in metas:
        print(" ", d)

    print("\n[COMPARISON]")
    ref_name = list(metas.keys())[0]
    ref = metas[ref_name]

    all_ok = True

    for key in KEYS:
        print(f"\n{key}:")
        ref_val = ref.get(key)
        for name, meta in metas.items():
            val = meta.get(key)
            ok = val == ref_val
            if not ok:
                all_ok = False
            print(f"  {name}: {val} {'OK' if ok else 'DIFF'}")

    print("\n[RESULT]")
    print("all_same:", all_ok)


if __name__ == "__main__":
    main()
