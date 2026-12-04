"""Measure a Windows llama-server model on a labeled split."""

import argparse
import json
import math
import os
import platform
import secrets
import socket
import statistics
import subprocess
import time
from pathlib import Path
from functools import partial
from typing import get_args
from urllib.request import ProxyHandler, build_opener

import psutil

from src.vision.adapter import AnalysisError, ClassId, ModelResponse, analyze
from training.data import load_labels


def iou(a, b):
    overlap = max(0, min(a[2], b[2]) - max(a[0], b[0])) * max(0, min(a[3], b[3]) - max(a[1], b[1]))
    area = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1])
    return overlap / (area - overlap)


def matching(predicted, expected, threshold):
    candidates = sorted(((iou(a, b), p, e) for p, a in enumerate(predicted)
                         for e, b in enumerate(expected)), reverse=True)
    used_p, used_e, scores = set(), set(), []
    for score, p, e in candidates:
        if score < threshold:
            break
        if p not in used_p and e not in used_e:
            used_p.add(p)
            used_e.add(e)
            scores.append(score)
    return scores


def ratio(numerator, denominator):
    return round(numerator / denominator, 4) if denominator else None


def metrics(records, threshold, classes):
    records = [row for row in records if not row.get("warmup")]
    counts = {name: {"tp": 0, "fp": 0, "fn": 0, "matched_ious": [],
                     "negative_frames_with_alert": 0} for name in classes}
    clear = false_alerts = false_warnings = limited = limited_found = 0
    for row in records:
        expected = row["expected"]
        result = row["result"] or {"findings": [], "warnings": [], "frame_status": "failed"}
        is_clear = expected["frame_status"] == "no_findings"
        clear += is_clear
        false_alerts += is_clear and any(item["state"] == "detected" for item in result["findings"])
        false_warnings += is_clear and bool(result["warnings"])
        is_limited = expected["frame_status"] == "insufficient_view"
        limited += is_limited
        limited_found += is_limited and result["frame_status"] == "insufficient_view"
        for name, count in counts.items():
            predicted_boxes, true_boxes = [
                [item["bbox_xyxy"] for item in source["findings"]
                 if item["class_id"] == name and item["state"] == "detected"]
                for source in (result, expected)
            ]
            hits = matching(predicted_boxes, true_boxes, threshold)
            count["tp"] += len(hits)
            count["fp"] += len(predicted_boxes) - len(hits)
            count["fn"] += len(true_boxes) - len(hits)
            count["matched_ious"].extend(hits)
            count["negative_frames_with_alert"] += is_clear and bool(predicted_boxes)
    for count in counts.values():
        count["precision"] = ratio(count["tp"], count["tp"] + count["fp"])
        count["recall"] = ratio(count["tp"], count["tp"] + count["fn"])
        scores = count.pop("matched_ious")
        count["mean_matched_iou"] = round(statistics.mean(scores), 4) if scores else None
    times = sorted(row["secs"] for row in records if row["error"] is None)
    return {
        "classes": counts, "iou_threshold": threshold, "evaluated": len(records),
        "failed": len(records) - len(times), "clear_frames": clear,
        "clear_false_alert_frames": false_alerts, "clear_false_alert_rate": ratio(false_alerts, clear),
        "clear_false_warning_frames": false_warnings,
        "limited_frames": limited, "limited_found": limited_found,
        "p50_seconds": round(statistics.median(times), 3) if times else None,
        "p95_seconds": round(times[math.ceil(0.95 * len(times)) - 1], 3) if times else None,
        "engine_peak_rss_bytes": max((row["engine_peak_rss_bytes"] for row in records), default=0),
    }


def wait_ready(url, process, start):
    opener = build_opener(ProxyHandler({}))
    while time.monotonic() - start < 120 and process.poll() is None:
        try:
            with opener.open(url + "/health", timeout=1) as response:
                if json.load(response)["status"] == "ok":
                    return round(time.monotonic() - start, 3)
        except OSError:
            time.sleep(0.25)
    raise RuntimeError("Engine failed to start. See llama-server.log")


def run(args, rows, analyze_image, classes):
    args.out.mkdir(parents=True)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    url = f"http://127.0.0.1:{port}"
    key = secrets.token_urlsafe(24)
    engine = args.engine.resolve(strict=True)
    command = [
        str(engine), "--host", "127.0.0.1", "--port", str(port),
        "--model", str(args.model.resolve(strict=True)), "--mmproj", str(args.projector.resolve(strict=True)),
        "--ctx-size", "4096", "--parallel", "1", "--n-gpu-layers", str(args.gpu_layers),
        "--threads", str(args.threads), "--no-webui",
    ]
    env = {name: value for name, value in os.environ.items() if not name.startswith("LLAMA_ARG_")}
    os.environ.update(FOCUS_LLAMA_URL=url, FOCUS_LLAMA_TOKEN=key)
    records = []
    with (args.out / "llama-server.log").open("wb") as stream:
        start = time.monotonic()
        process = subprocess.Popen(command, env={**env, "LLAMA_API_KEY": key}, cwd=engine.parent,
                                   stdout=stream, stderr=subprocess.STDOUT)
        try:
            cold = wait_ready(url, process, start)
            sample = psutil.Process(process.pid)
            with (args.out / "frames.jsonl").open("w", encoding="utf-8") as output:
                warmup = next((row for row in rows if row["annotation"]["frame_status"] == "no_findings"), rows[0])
                for index, row in enumerate([warmup, *rows]):
                    before = time.monotonic()
                    result, error = None, None
                    try:
                        result = analyze_image(row["path"], row.get("zones", {}))
                    except AnalysisError as exc:
                        error = {"code": exc.code, "detail": str(exc)}
                    memory = sample.memory_info()
                    record = {
                        "frame_id": row["frame_id"], "resolution": row["resolution"], "warmup": index == 0,
                        "secs": round(time.monotonic() - before, 3), "expected": row["annotation"],
                        "result": result, "error": error,
                        "engine_peak_rss_bytes": getattr(memory, "peak_wset", memory.rss),
                    }
                    records.append(record)
                    output.write(json.dumps(record, ensure_ascii=False) + "\n")
                    output.flush()
        finally:
            process.terminate()
            try:
                process.wait(5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
    report = {"version": args.version, "split": args.split, "platform": platform.platform(),
              "engine": engine.name, "threads": args.threads, "gpu_layers": args.gpu_layers,
              "cold_start_s": cold, "first_frame_s": records[0]["secs"],
              **metrics(records, args.iou, classes)}
    (args.out / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n",
                                          encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("manifest", "engine", "model", "projector", "out"):
        parser.add_argument(name, type=Path)
    parser.add_argument("--version", required=True)
    parser.add_argument("--split", choices=("validation", "test"), default="test")
    parser.add_argument("--iou", type=float, default=0.5)
    parser.add_argument("--threads", type=int, default=4)
    parser.add_argument("--gpu-layers", type=int, default=0)
    parser.add_argument("--catalog-visual", action="store_true", help="Use the expanded catalog visual pilot")
    args = parser.parse_args()
    if not 0 < args.iou <= 1 or args.threads < 1 or args.gpu_layers < 0:
        parser.error("Expected positive --threads, nonnegative --gpu-layers and 0 < --iou <= 1")
    analyze_image, response_model, classes = analyze, ModelResponse, get_args(ClassId)
    if args.catalog_visual:
        from training.catalog_pilot import CATALOG_PROMPT, CatalogClassId, CatalogResponse

        analyze_image = partial(analyze, prompt=CATALOG_PROMPT, response_model=CatalogResponse)
        response_model, classes = CatalogResponse, get_args(CatalogClassId)
    rows = load_labels(args.manifest, response_model=response_model)[args.split]
    if not rows:
        parser.error("The selected split does not contain annotated frames")
    run(args, rows, analyze_image, classes)


if __name__ == "__main__":
    main()
