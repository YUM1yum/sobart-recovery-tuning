from pathlib import Path
from huggingface_hub import snapshot_download

ROOT = Path(__file__).resolve().parents[1]
out_dir = ROOT / "data" / "raw" / "bfcl_hf"
out_dir.mkdir(parents=True, exist_ok=True)

print(f"Downloading BFCL dataset to: {out_dir}")

snapshot_download(
    repo_id="gorilla-llm/Berkeley-Function-Calling-Leaderboard",
    repo_type="dataset",
    local_dir=str(out_dir),
)

print("Done.")
print("First files:")
for i, p in enumerate(out_dir.rglob("*")):
    if p.is_file():
        print(" -", p.relative_to(ROOT))
        if i >= 30:
            break
