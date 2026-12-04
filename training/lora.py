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

from src.vision.adapter import CONTAINER_PROMPT, PROMPT, ContainerResponse, ModelResponse
from training.data import load_labels

BASE = "Qwen/Qwen3-VL-2B-Instruct"
REVISION = "89644892e4d85e24eaac8bacfd4f463576704203"
TARGET_MODULES = r"model[.]language_model[.]layers[.]{}[.]self_attn[.](q_proj|k_proj|v_proj|o_proj)"


def collator(processor, image_edge=1280, prompt=PROMPT):
    def prepare(rows):
        row, = rows
        with Image.open(row["path"]) as source:
            image = source.convert("RGB")
        image.thumbnail((image_edge, image_edge), Image.Resampling.LANCZOS)
        user = {"role": "user", "content": [{"type": "image"}, {"type": "text", "text": prompt}]}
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
    use_cpu = args.device == "cpu"
    if args.catalog_visual:
        from training.catalog_pilot import CATALOG_PROMPT, CatalogResponse

        prompt, response_model = CATALOG_PROMPT, CatalogResponse
    elif args.container_focus:
        prompt, response_model = CONTAINER_PROMPT, ContainerResponse
    else:
        prompt, response_model = PROMPT, ModelResponse
    if args.compact and not args.container_focus:
        prompt += "\nKeep every evidence and warning to one short sentence in Russian."
    splits = load_labels(args.manifest, for_cloud=not use_cpu, response_model=response_model)
    train, validation = splits["train"], splits["validation"]
    if not train or not validation:
        raise ValueError("Train and validation require at least one annotated frame each")
    if any(row.get("training_allowed") is not True for row in train + validation):
        raise ValueError("Train and validation require permission for training")
    if not use_cpu and (not torch.cuda.is_available() or not torch.cuda.is_bf16_supported()):
        raise RuntimeError("The RunPod configuration requires a CUDA GPU with BF16 support")
    if use_cpu:
        torch.set_num_threads(6)
    args.out.mkdir(parents=True)
    set_seed(args.seed)
    source = args.base_dir or BASE
    processor = AutoProcessor.from_pretrained(source, revision=REVISION)
    model = Qwen3VLForConditionalGeneration.from_pretrained(
        source, revision=REVISION, dtype=torch.float32 if use_cpu else torch.bfloat16,
    )
    model.config.use_cache = False
    layers = model.config.text_config.num_hidden_layers
    layer_pattern = f"(?:{layers - 2}|{layers - 1})" if use_cpu else r"\d+"
    target_modules = TARGET_MODULES.format(layer_pattern)
    rank = 8 if use_cpu else 16
    if args.init_adapter:
        model = PeftModel.from_pretrained(model, args.init_adapter, is_trainable=True)
        rank = model.peft_config["default"].r
        target_modules = model.peft_config["default"].target_modules
        if isinstance(target_modules, set):
            target_modules = sorted(target_modules)
    else:
        model = get_peft_model(model, LoraConfig(
            task_type="CAUSAL_LM", r=rank, lora_alpha=rank * 2, lora_dropout=0.05, target_modules=target_modules,
        ))
    model.peft_config["default"].base_model_name_or_path = BASE
    model.peft_config["default"].revision = REVISION
    model.print_trainable_parameters()
    strategy = "steps" if args.smoke else "epoch"
    config = TrainingArguments(
        output_dir=str(args.out), learning_rate=args.learning_rate, max_steps=args.steps if args.smoke else -1,
        num_train_epochs=args.epochs, per_device_train_batch_size=1, per_device_eval_batch_size=1,
        gradient_accumulation_steps=1 if args.smoke else 8, gradient_checkpointing=not use_cpu,
        gradient_checkpointing_kwargs={"use_reentrant": False}, bf16=not use_cpu, logging_steps=1,
        use_cpu=use_cpu, eval_strategy=strategy, save_strategy=strategy,
        eval_steps=max(1, args.steps // 2), save_steps=max(1, args.steps // 2),
        save_total_limit=2, load_best_model_at_end=True, metric_for_best_model="eval_loss",
        greater_is_better=False, remove_unused_columns=False, prediction_loss_only=True,
        label_names=["labels"], report_to="none", seed=args.seed, data_seed=args.seed,
    )
    (args.out / "run.json").write_text(json.dumps({
        "base": BASE, "base_revision": REVISION, "smoke": args.smoke, "seed": args.seed,
        "counts": {name: len(rows) for name, rows in splits.items()},
        "manifest_sha256": hashlib.sha256(args.manifest.read_bytes()).hexdigest(),
        "response_schema": response_model.__name__,
        "prompt_sha256": hashlib.sha256(prompt.encode()).hexdigest(),
        "python": sys.version.split()[0], "torch": torch.__version__, "cuda": torch.version.cuda,
        "device": "cpu" if use_cpu else torch.cuda.get_device_name(), "transformers": transformers.__version__,
        "peft": peft.__version__, "accelerate": accelerate.__version__,
        "target_modules": target_modules, "rank": rank, "training": config.to_dict(),
        "continued_adapter": bool(args.init_adapter), "image_edge": args.image_edge,
    }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    trainer = Trainer(model=model, args=config, train_dataset=train, eval_dataset=validation,
                      data_collator=collator(processor, args.image_edge, prompt))
    trainer.train()
    if trainer.state.best_model_checkpoint is None:
        raise RuntimeError("Training did not select a validation checkpoint")
    trainer.save_model(args.out / "adapter")
    processor.save_pretrained(args.out / "adapter")
    trainer.save_state()


def merge(adapter, out, base_dir):
    if out.exists():
        raise FileExistsError(out)
    source = base_dir or BASE
    processor = AutoProcessor.from_pretrained(source, revision=REVISION)
    base = Qwen3VLForConditionalGeneration.from_pretrained(source, revision=REVISION, dtype=torch.float32)
    merged = PeftModel.from_pretrained(base, adapter).merge_and_unload(safe_merge=True)
    merged.config.use_cache = True
    merged.to(torch.bfloat16).save_pretrained(out, safe_serialization=True)
    processor.save_pretrained(out)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    train = commands.add_parser("fit")
    train.add_argument("manifest", type=Path)
    train.add_argument("out", type=Path)
    train.add_argument("--seed", type=int, default=42)
    train.add_argument("--epochs", type=int, default=3)
    train.add_argument("--smoke", action="store_true")
    train.add_argument("--steps", type=int, default=2, help="Optimizer updates in smoke mode")
    train.add_argument("--device", choices=("cuda", "cpu"), default="cuda")
    train.add_argument("--base-dir", type=Path, help="Local copy of the pinned base revision")
    train.add_argument("--init-adapter", type=Path, help="Continue an existing PEFT adapter")
    train.add_argument("--image-edge", type=int, choices=(384, 512, 768, 1280), default=1280)
    train.add_argument("--learning-rate", type=float, default=2e-4)
    train.add_argument("--compact", action="store_true", help="Use the concise-evidence prompt")
    profile = train.add_mutually_exclusive_group()
    profile.add_argument("--container-focus", action="store_true", help="Use the runtime's container-only prompt")
    profile.add_argument("--catalog-visual", action="store_true", help="Use the expanded catalog visual pilot")
    export = commands.add_parser("merge")
    export.add_argument("adapter", type=Path)
    export.add_argument("out", type=Path)
    export.add_argument("--base-dir", type=Path, help="Local copy of the pinned base revision")
    args = parser.parse_args()
    if args.command == "fit":
        if args.epochs < 1 or args.steps < 1:
            parser.error("--epochs and --steps must be positive")
        if args.device == "cpu" and not args.smoke:
            parser.error("Use --smoke for the two-layer CPU pilot")
        fit(args)
    else:
        merge(args.adapter, args.out, args.base_dir)


if __name__ == "__main__":
    main()
