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
from src.backend.runtime import child_command, hidden_process_flags


def application_root():
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[2]


def default_profile(mock):
    base = Path(os.environ.get("LOCALAPPDATA", Path.home() / ".local" / "share"))
    return base / "Focus" / ("Demo" if mock else "Data")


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


def main():
    parser = argparse.ArgumentParser(prog="Focus", description="Focus local backend and workstation launcher")
    parser.add_argument("--mock", action="store_true", help="Explicit test mode using bundled fixtures")
    parser.add_argument("--backend-only", action="store_true", help="Run API in the foreground")
    parser.add_argument("--smoke", action="store_true", help="Query health and close all local processes")
    parser.add_argument("--port", type=int, default=0, help="Loopback port. 0 selects a free port.")
    parser.add_argument("--data-dir", type=Path)
    parser.add_argument("--payload", type=Path)
    parser.add_argument("--ffmpeg", type=Path, help="Use a local FFmpeg executable for development")
    parser.add_argument("--vision-worker", nargs=2, help=argparse.SUPPRESS)
    parser.add_argument("--desktop-worker", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.vision_worker:
        return vision_worker(*args.vision_worker)
    if args.desktop_worker:
        return desktop_worker()
    if args.backend_only and args.smoke:
        parser.error("--backend-only and --smoke are mutually exclusive")
    data_dir = (args.data_dir or default_profile(args.mock)).resolve()
    payload = (args.payload or application_root() / "payload").resolve()
    token = secrets.token_urlsafe(32)
    ffmpeg = args.ffmpeg.resolve(strict=True) if args.ffmpeg else None
    app = create_app(data_dir, payload, token, mock=args.mock, ffmpeg=ffmpeg)
    server = uvicorn.Server(uvicorn.Config(
        app, host="127.0.0.1", port=args.port, access_log=False, timeout_graceful_shutdown=5,
    ))
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        if os.name == "nt":
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        listener.bind(("127.0.0.1", args.port))
        url = f"http://127.0.0.1:{listener.getsockname()[1]}/api/v1"
        if args.backend_only:
            print(f"{'MOCK FIXTURES' if args.mock else 'REAL MODE'}\nFOCUS_API_URL={url}\n"
                  f"FOCUS_API_TOKEN={token}", flush=True)
            server.run(sockets=[listener])
            return 0 if server.started else 1
        with server_thread(server, listener):
            if args.smoke:
                request = Request(url + "/health", headers={"Authorization": "Bearer " + token})
                with build_opener(ProxyHandler({})).open(request, timeout=5) as response:
                    health = json.load(response)
                print(json.dumps(health, ensure_ascii=True))
                return int(health["status"] == "unavailable")
            asset_root = Path(getattr(sys, "_MEIPASS", application_root())) / "assets"
            environment = {**os.environ, "FOCUS_API_URL": url, "FOCUS_API_TOKEN": token,
                           "FOCUS_ASSETS_DIR": str(asset_root)}
            # Only launch the supplied desktop entry point, and close the API when it exits.
            with subprocess.Popen(child_command("--desktop-worker"), env=environment,
                                  creationflags=hidden_process_flags()) as desktop:
                try:
                    return desktop.wait()
                except KeyboardInterrupt:
                    desktop.terminate()
                    return 130
