import argparse
import importlib
import json
import os
import secrets
import socket
import subprocess
import sys
import threading
import time
from contextlib import contextmanager, redirect_stdout
from pathlib import Path
from urllib.request import ProxyHandler, Request, build_opener

import uvicorn

from src.backend.api import create_app
from src.backend.runtime import ENGINE_STARTUP_TIMEOUT, child_command, hidden_process_flags, profile_lock
from src.backend.model_update import install_model


def application_root():
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[2]


def default_profile(mock):
    if sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("LOCALAPPDATA", Path.home() / ".local" / "share"))
    return base / "Focus" / ("Demo" if mock else "Data")


def default_payload():
    bundled = Path(getattr(sys, "_MEIPASS", application_root())) / "payload"
    return bundled if bundled.is_dir() else application_root() / "payload"


def vision_worker(target, image):
    module, sep, function = target.partition(":")
    if not sep or not module or not function:
        return 3
    try:
        analyze = getattr(importlib.import_module(module), function)
    except (ImportError, AttributeError):
        return 3
    result_stream = sys.stdout
    from src.vision.adapter import AnalysisError

    try:
        with redirect_stdout(sys.stderr):
            result = analyze(Path(image), json.load(sys.stdin.buffer))
    except AnalysisError as exc:
        print(json.dumps({"code": exc.code, "detail": str(exc)}, ensure_ascii=True),
              file=result_stream, flush=True)
        return 4
    if hasattr(result, "model_dump"):
        result = result.model_dump(mode="json")
    print(json.dumps(result, ensure_ascii=True), file=result_stream, flush=True)
    return 0


def desktop_worker():
    try:
        desktop = importlib.import_module("src.desktop.__main__")
    except ModuleNotFoundError as exc:
        if exc.name not in {"src.desktop", "src.desktop.__main__"}:
            raise
        try:
            desktop = importlib.import_module("src.vision.preview")
        except ModuleNotFoundError as preview_error:
            if preview_error.name not in {"src.vision.preview", "PySide6"}:
                raise
            print("Desktop modules are unavailable. Run with --backend-only.", file=sys.stderr)
            return 2
    return desktop.main() or 0


@contextmanager
def server_thread(server, listener):
    thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, name="focus-api")
    thread.start()
    try:
        deadline = time.monotonic() + 12
        while thread.is_alive() and not server.started and time.monotonic() < deadline:
            time.sleep(0.05)
        if not server.started:
            raise RuntimeError("Local API failed to start. Check the startup log and profile lock.")
        yield
    finally:
        server.should_exit = True
        thread.join()


def smoke_check(url, token):
    request = Request(url + "/health", headers={"Authorization": "Bearer " + token})
    opener = build_opener(ProxyHandler({}))
    deadline = time.monotonic() + ENGINE_STARTUP_TIMEOUT + 5
    while True:
        with opener.open(request, timeout=5) as response:
            health = json.load(response)
        if health["status"] != "starting" or time.monotonic() >= deadline:
            print(json.dumps(health, ensure_ascii=True))
            return int(health["status"] != "ready")
        time.sleep(0.2)


def main():
    parser = argparse.ArgumentParser(prog="Focus", description="Focus local backend and workstation launcher")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--mock", action="store_true", help="Test mode using bundled fixtures")
    mode.add_argument("--real", action="store_true", help="Use the local model in a preview build")
    mode.add_argument("--lora", action="store_true", help="Run the bundled Qwen model with the bundled LoRA")
    parser.add_argument("--backend-only", action="store_true", help="Run API in the foreground")
    parser.add_argument("--smoke", action="store_true", help="Query health and close all local processes")
    parser.add_argument("--port", type=int, default=0, help="Loopback port. 0 selects a free port.")
    parser.add_argument("--data-dir", type=Path)
    parser.add_argument("--payload", type=Path)
    parser.add_argument("--ffmpeg", type=Path, help="Use a local FFmpeg executable for development")
    parser.add_argument("--detailed-vision", action="store_true", help="Use higher resolution for small visual details")
    model = parser.add_mutually_exclusive_group()
    model.add_argument("--install-model", type=Path, metavar="PACKAGE_DIR")
    model.add_argument("--use-bundled-model", action="store_true")
    parser.add_argument("--vision-worker", nargs=2, help=argparse.SUPPRESS)
    parser.add_argument("--desktop-worker", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--map-runtime-check", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.vision_worker:
        return vision_worker(*args.vision_worker)
    if args.desktop_worker:
        return desktop_worker()
    if args.map_runtime_check:
        from src.desktop.__main__ import main as desktop_main

        return desktop_main(map_runtime_check=True)
    if args.backend_only and args.smoke:
        parser.error("--backend-only and --smoke are mutually exclusive")
    payload = (args.payload or default_payload()).resolve()
    mock = args.mock or (not (args.real or args.lora) and (payload / "mock-preview").is_file())
    local_build = (payload / "focus-release").is_file() or (payload / "mentor-local").is_file()
    use_lora = args.lora or (not args.real and (payload / "lora-default").is_file())
    if local_build and mock:
        parser.error("This local build uses the installed model. Test fixtures are not included.")
    profile = default_profile(mock)
    if local_build:
        profile = profile.parent / ("Focus100" if (payload / "focus-release").is_file() else "Mentors602") / ("LoRA" if use_lora else "Qwen")
    data_dir = (args.data_dir or profile).resolve()
    if args.install_model or args.use_bundled_model:
        if mock:
            parser.error("Model installation requires the regular profile, not --mock.")
        if args.lora:
            parser.error("--lora cannot be combined with model installation or reset.")
        try:
            with profile_lock(data_dir):
                if args.install_model:
                    print(f"Installed model: {install_model(data_dir, args.install_model)}")
                else:
                    (data_dir / "models" / "active.json").unlink(missing_ok=True)
                    print("Bundled model selected.")
        except (OSError, ValueError, TypeError, KeyError) as error:
            print(f"Model update failed: {error}", file=sys.stderr)
            return 2
        return 0
    token = secrets.token_urlsafe(32)
    ffmpeg = args.ffmpeg.resolve(strict=True) if args.ffmpeg else None
    app = create_app(data_dir, payload, token, mock=mock, ffmpeg=ffmpeg, direct_mail=True,
                     detailed_vision=args.detailed_vision, seed_demo=not (args.backend_only or args.smoke),
                     require_confirmation=True, use_lora=use_lora, auto_known_routes=local_build and not mock)
    server = uvicorn.Server(uvicorn.Config(
        app, host="127.0.0.1", port=args.port, access_log=False, timeout_graceful_shutdown=5,
    ))
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        if os.name == "nt":
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        listener.bind(("127.0.0.1", args.port))
        url = f"http://127.0.0.1:{listener.getsockname()[1]}/api/v1"
        if args.backend_only:
            print(f"{'MOCK FIXTURES' if mock else 'REAL MODE'}\nFOCUS_API_URL={url}\n"
                  f"FOCUS_API_TOKEN={token}", flush=True)
            server.run(sockets=[listener])
            return 0 if server.started else 1
        with server_thread(server, listener):
            if args.smoke:
                return smoke_check(url, token)
            asset_root = Path(getattr(sys, "_MEIPASS", application_root())) / "assets"
            environment = {**os.environ, "FOCUS_API_URL": url, "FOCUS_API_TOKEN": token,
                           "FOCUS_ASSETS_DIR": str(asset_root), "FOCUS_PROFILE_DIR": str(data_dir)}
            if mock:
                environment["FOCUS_DEMO_DIR"] = str(payload / "demo")
            # Only launch the supplied desktop entry point, and close the API when it exits.
            with subprocess.Popen(child_command("--desktop-worker"), env=environment,
                                  creationflags=hidden_process_flags()) as desktop:
                try:
                    return desktop.wait()
                except KeyboardInterrupt:
                    desktop.terminate()
                    return 130
