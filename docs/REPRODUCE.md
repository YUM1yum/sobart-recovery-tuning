# Reproduction Guide

This document describes how to reproduce the SoBaRT pilot experiments from scratch.

Do not run these commands while preparing the GitHub release folder. These commands are for future reproduction after cloning the repository.

## 1. Environment

```bash
conda create -n sobart python=3.10 -y
conda activate sobart
pip install -r requirements.txt

2. Download BFCL
python scripts/download_bfcl.py

3. Build clean BFCL records with gold answers
python scripts/build_clean_bfcl_v2.py \
  --root data/raw/bfcl_hf \
  --out data/clean_gold \
  --limit-total 0 \
  --seed 42 \
  --require-gold 1

4. Generate noisy recovery data
python scripts/build_noisy_pilot.py \
  --clean-dir data/clean_gold \
  --out data/noisy_pilot \
  --seed 42 \
  --max-clean-per-split 0

5. Base rollout and boundary scoring
Run base inference on train/dev/test noisy splits, then score predictions.

6. Build fixed-budget train sets
python scripts/build_train_sets.py \
  --scored-train outputs/base_rollouts/qwen25_05b_train_scored.jsonl \
  --clean-train data/clean_gold/bfcl_clean_train.jsonl \
  --out-dir data/train_sets \
  --budget 500 \
  --seed 42 \
  --clean-ratio 0.20 \
  --unrec-ratio 0.10

7. LoRA training
Use scripts/train_lora_recovery_v2.py.

8. Evaluation
Use:

scripts/run_recovery_inference_peft.py
scripts/score_recovery_predictions_v2.py
scripts/make_pilot_table.py
scripts/bootstrap_eval_compare.py
scripts/error_overlap_analysis.py
