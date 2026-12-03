"""Fit language-attention LoRA on Qwen3-VL and export the merged checkpoint."""

import argparse
import hashlib
import json
import sys
from pathlib import Path

import accelerate
import peft
import torch
import transformers
from peft import LoraConfig, PeftModel, get_peft_model
from PIL import Image
from transformers import AutoProcessor, Qwen3VLForConditionalGeneration, Trainer, TrainingArguments, set_seed

from src.vision.adapter import PROMPT
from training.data import load_labels

BASE = "Qwen/Qwen3-VL-2B-Instruct"
REVISION = "89644892e4d85e24eaac8bacfd4f463576704203"
TARGET_MODULES = r"model[.]language_model[.]layers[.]\d+[.]self_attn[.](q_proj|k_proj|v_proj|o_proj)"


def collator(processor):
    def prepare(rows):
        row, = rows
        with Image.open(row["path"]) as source:
            image = source.convert("RGB")
        image.thumbnail((1280, 1280), Image.Resampling.LANCZOS)
        user = {"role": "user", "content": [{"type": "image"}, {"type": "text", "text": PROMPT}]}
        assistant = {"role": "assistant", "content": json.dumps(row["target"], ensure_ascii=False)}
        prefix = processor.apply_chat_template([user], tokenize=False, add_generation_prompt=True)
        full = processor.apply_chat_template([user, assistant], tokenize=False)
        batch = processor(text=[full], images=[image], return_tensors="pt", add_special_tokens=False)
        prefix_ids = processor(text=[prefix], images=[image], return_tensors="pt",
                               add_special_tokens=False)["input_ids"]
        inputs = batch["input_ids"]
        start = prefix_ids.shape[1]
        if start >= inputs.shape[1] or not torch.equal(prefix_ids, inputs[:, :start]):
            raise ValueError(f"Chat template prefix mismatch for {row['frame_id']}")
        if inputs.shape[1] > 4096:
            raise ValueError(f"Training example exceeds the 4096-token context: {row['frame_id']}")
        labels = inputs.clone()
        labels[:, :start] = -100
        batch["labels"] = labels
        return batch
    return prepare


def fit(args):
    splits = load_labels(args.manifest)
    train, validation = splits["train"], splits["validation"]
    if not train or not validation:
        raise ValueError("Train and validation require at least one annotated frame each")
    for row in train + validation:
        if row.get("training_allowed") is not True or row.get("cloud_training_allowed") is not True:
            raise ValueError(f"Cloud training permission is missing for {row['frame_id']}")
    if not torch.cuda.is_available() or not torch.cuda.is_bf16_supported():
        raise RuntimeError("The RunPod configuration requires a CUDA GPU with BF16 support")
    args.out.mkdir(parents=True)
    set_seed(args.seed)
    processor = AutoProcessor.from_pretrained(BASE, revision=REVISION)
    model = Qwen3VLForConditionalGeneration.from_pretrained(BASE, revision=REVISION, dtype=torch.bfloat16)
    model.config.use_cache = False
    model = get_peft_model(model, LoraConfig(
        task_type="CAUSAL_LM", r=16, lora_alpha=32, lora_dropout=0.05, target_modules=TARGET_MODULES,
    ))
    model.print_trainable_parameters()
    strategy = "steps" if args.smoke else "epoch"
    config = TrainingArguments(
        output_dir=str(args.out), learning_rate=2e-4, max_steps=2 if args.smoke else -1,
        num_train_epochs=args.epochs, per_device_train_batch_size=1, per_device_eval_batch_size=1,
        gradient_accumulation_steps=1 if args.smoke else 8, gradient_checkpointing=True,
        gradient_checkpointing_kwargs={"use_reentrant": False}, bf16=True, logging_steps=1,
        eval_strategy=strategy, save_strategy=strategy, eval_steps=1, save_steps=1,
        save_total_limit=2, load_best_model_at_end=True, metric_for_best_model="eval_loss",
        greater_is_better=False, remove_unused_columns=False, prediction_loss_only=True,
        label_names=["labels"], report_to="none", seed=args.seed, data_seed=args.seed,
    )
    (args.out / "run.json").write_text(json.dumps({
        "base": BASE, "base_revision": REVISION, "smoke": args.smoke, "seed": args.seed,
        "counts": {name: len(rows) for name, rows in splits.items()},
        "manifest_sha256": hashlib.sha256(args.manifest.read_bytes()).hexdigest(),
        "python": sys.version.split()[0], "torch": torch.__version__, "cuda": torch.version.cuda,
        "gpu": torch.cuda.get_device_name(), "transformers": transformers.__version__,
        "peft": peft.__version__, "accelerate": accelerate.__version__,
        "target_modules": TARGET_MODULES, "training": config.to_dict(),
    }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    trainer = Trainer(model=model, args=config, train_dataset=train, eval_dataset=validation,
                      data_collator=collator(processor))
    trainer.train()
    if trainer.state.best_model_checkpoint is None:
        raise RuntimeError("Training did not select a validation checkpoint")
    trainer.save_model(args.out / "adapter")
    processor.save_pretrained(args.out / "adapter")
    trainer.save_state()


def merge(adapter, out):
    if out.exists():
        raise FileExistsError(out)
    base = Qwen3VLForConditionalGeneration.from_pretrained(BASE, revision=REVISION, dtype=torch.bfloat16)
    merged = PeftModel.from_pretrained(base, adapter).merge_and_unload(safe_merge=True)
    merged.config.use_cache = True
    merged.save_pretrained(out, safe_serialization=True)
    AutoProcessor.from_pretrained(BASE, revision=REVISION).save_pretrained(out)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    train = commands.add_parser("fit")
    train.add_argument("manifest", type=Path)
    train.add_argument("out", type=Path)
    train.add_argument("--seed", type=int, default=42)
    train.add_argument("--epochs", type=int, default=3)
    train.add_argument("--smoke", action="store_true")
    export = commands.add_parser("merge")
    export.add_argument("adapter", type=Path)
    export.add_argument("out", type=Path)
    args = parser.parse_args()
    if args.command == "fit":
        if args.epochs < 1:
            parser.error("--epochs must be positive")
        fit(args)
    else:
        merge(args.adapter, args.out)


if __name__ == "__main__":
    main()
