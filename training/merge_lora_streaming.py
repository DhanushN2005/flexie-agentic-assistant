"""Merge a LoRA adapter into its base model one tensor at a time: ~1 GB of RAM instead of the whole model.

  .venv-train/Scripts/python -m training.merge_lora_streaming --adapter training/out/qwen17 \\
      --base <folder with model-*.safetensors> --out training/out/translator-merged

A normal merge (transformers + peft merge_and_unload) loads the full model (Qwen3-1.7B: 3.4 GB in bf16, more while
converting) into RAM. Here every base tensor is read on its own, the adapter's change is added where LoRA was trained

    W' = W + (alpha / r) * B @ A          (plain LoRA: no rsLoRA, no DoRA, no fan_in_fan_out; checked below)

and written to small output shards with a standard model.safetensors.index.json, so Ollama / llama.cpp read it
like any Hugging Face model. Peak memory is about the largest tensor (the 151k x 2048 embedding, ~0.6 GB) plus one
output shard.
"""
from __future__ import annotations

import argparse
import json
import shutil
from pathlib import Path

SHARD_BYTES = 400 * 2**20


def merge(adapter: Path, base: Path, out: Path) -> dict:
    from safetensors import safe_open
    from safetensors.torch import save_file

    cfg = json.loads((adapter / "adapter_config.json").read_text(encoding="utf-8"))
    for flag in ("use_rslora", "use_dora", "fan_in_fan_out"):
        if cfg.get(flag):
            raise SystemExit(f"adapter uses {flag}: this streaming merge only handles plain LoRA")
    if cfg.get("modules_to_save"):
        raise SystemExit("adapter has modules_to_save: not handled by this streaming merge")
    scale = float(cfg["lora_alpha"]) / float(cfg["r"])
    lora = safe_open(str(adapter / "adapter_model.safetensors"), "pt")
    lora_keys = set(lora.keys())
    out.mkdir(parents=True, exist_ok=True)

    shard: dict = {}
    shard_bytes, shard_no, weight_map, merged_count, total = 0, 0, {}, 0, 0
    names: list[str] = []

    def flush():
        nonlocal shard, shard_bytes, shard_no
        if not shard:
            return
        shard_no += 1
        name = f"model-merged-{shard_no:05d}.safetensors"
        save_file(shard, str(out / name), metadata={"format": "pt"})
        for k in shard:
            weight_map[k] = name
        names.append(name)
        shard, shard_bytes = {}, 0

    for src in sorted(base.glob("*.safetensors")):
        with safe_open(str(src), "pt") as f:
            for key in f.keys():
                t = f.get_tensor(key)
                stem = key[:-len(".weight")] if key.endswith(".weight") else None
                a_key = f"base_model.model.{stem}.lora_A.weight" if stem else None
                if a_key and a_key in lora_keys:
                    a = lora.get_tensor(a_key).float()
                    b = lora.get_tensor(f"base_model.model.{stem}.lora_B.weight").float()
                    t = (t.float() + scale * (b @ a)).to(t.dtype)
                    merged_count += 1
                shard[key] = t.contiguous()
                shard_bytes += t.numel() * t.element_size()
                total += 1
                if shard_bytes >= SHARD_BYTES:
                    flush()
    flush()
    expected = len([k for k in lora_keys if k.endswith("lora_A.weight")])
    if merged_count != expected:
        raise SystemExit(f"merged {merged_count} layers but the adapter has {expected}: key names do not match")
    (out / "model.safetensors.index.json").write_text(json.dumps({"metadata": {}, "weight_map": weight_map}, indent=1),
                                                      encoding="utf-8")
    for name in ("config.json", "generation_config.json", "merges.txt", "vocab.json", "tokenizer.json",
                 "tokenizer_config.json"):
        if (base / name).exists():
            shutil.copy2(base / name, out / name)
    for name in ("tokenizer.json", "tokenizer_config.json", "chat_template.jinja"):   # the adapter's own (as trained)
        if (adapter / name).exists():
            shutil.copy2(adapter / name, out / name)
    return {"tensors": total, "merged_layers": merged_count, "shards": len(names), "scale": scale,
            "size_gb": round(sum((out / n).stat().st_size for n in names) / 2**30, 2)}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--adapter", required=True)
    ap.add_argument("--base", required=True, help="folder holding the base model's *.safetensors and config.json")
    ap.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    print(merge(Path(a.adapter), Path(a.base), Path(a.out)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
