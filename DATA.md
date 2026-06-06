# Data

This repository does not redistribute BFCL raw data or generated derived JSONL files.

Generated paths are intentionally ignored by Git:

- `data/raw/bfcl_hf/`
- `data/clean_gold/`
- `data/noisy_pilot/`
- `data/train_sets/`

To regenerate them, follow `docs/REPRODUCE.md`.

The current pilot uses four deterministic corruption templates:

- `remove_required_parameter_value` -> `CLARIFY_USER`
- `remove_gold_tool_from_schema` -> `ABSTAIN_OR_ESCALATE`
- `gold_tool_name_typo` -> `ADAPT_TOOL_CALL`
- `malformed_json_observation` -> `RETRY_EXECUTION`
