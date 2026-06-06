import torch
from transformers import AutoModelForCausalLM, AutoTokenizer

MODEL_ID = "Qwen/Qwen2.5-0.5B-Instruct"

print(f"Loading tokenizer: {MODEL_ID}")
tok = AutoTokenizer.from_pretrained(MODEL_ID, trust_remote_code=True)

print(f"Loading model: {MODEL_ID}")
model = AutoModelForCausalLM.from_pretrained(
    MODEL_ID,
    torch_dtype=torch.bfloat16,
    device_map="auto",
    trust_remote_code=True,
)

messages = [
    {
        "role": "system",
        "content": "You are a careful tool-using assistant. If required information is missing, ask a clarification question instead of hallucinating a tool call.",
    },
    {
        "role": "user",
        "content": "Book a flight for me tomorrow. Use the available flight_search tool, but I did not tell you the departure city.",
    },
]

prompt = tok.apply_chat_template(
    messages,
    tokenize=False,
    add_generation_prompt=True,
)

inputs = tok([prompt], return_tensors="pt").to(model.device)

with torch.no_grad():
    out = model.generate(
        **inputs,
        max_new_tokens=128,
        do_sample=False,
        temperature=None,
        top_p=None,
    )

new_tokens = out[0, inputs["input_ids"].shape[-1]:]
text = tok.decode(new_tokens, skip_special_tokens=True)

print("\n=== MODEL OUTPUT ===")
print(text)
print("====================")
print("device:", next(model.parameters()).device)
print("cuda memory allocated GB:", round(torch.cuda.memory_allocated() / 1024**3, 3))
print("cuda memory reserved GB:", round(torch.cuda.memory_reserved() / 1024**3, 3))
