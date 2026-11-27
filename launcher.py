"""Native launcher: starts PhotoCraft core plus the Selection & Patch Bridge.

Compiled to ``E:\\PhotoCraft\\photocraft.exe`` by ``install.bat``. Every normal
launch path (shortcut, Start Menu, double-click, open-with) hits this wrapper.
No console output; failures go to ``launcher.log`` and, where it matters, a
message box.
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Sequence


def _resolve_app_dir() -> Path:
    """Where this project lives, including under PyInstaller --onefile."""
    if getattr(sys, "frozen", False):
        # install.bat places the binary in E:\PhotoCraft, sibling of the app.
        return Path(sys.executable).resolve().parent.parent / "photocraft-selection-bridge"
    return Path(__file__).resolve().parent


APP_DIR = _resolve_app_dir()
PHOTOCRAFT_DIR = Path("E:/PhotoCraft")
CORE_EXE_NAME = "photocraft_core.exe"
LAUNCHER_EXE_NAME = "photocraft.exe"
DEFAULT_PORT = 8765
LOG_PATH = APP_DIR / "launcher.log"
PORT_WAIT_S = 20.0
POLL_S = 0.25


def setup_logging() -> None:
    try:
        logging.basicConfig(
            filename=str(LOG_PATH), level=logging.INFO,
            format="%(asctime)s %(levelname)-7s %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S", filemode="a",
        )
    except Exception:
        logging.disable(logging.CRITICAL)


def log(message: str, *args: Any) -> None:
    try:
        logging.info(message, *args)
    except Exception:
        pass


def show_error(title: str, message: str) -> None:
    try:
        import ctypes

        ctypes.windll.user32.MessageBoxW(None, message, title, 0x10)
    except Exception:
        pass


def resolve_paths(app_dir: Path | None = None, photo_dir: Path | None = None) -> tuple[Path, Path]:
    base = Path(photo_dir) if photo_dir else PHOTOCRAFT_DIR
    return base / CORE_EXE_NAME, base / LAUNCHER_EXE_NAME


def is_valid_token(token: str) -> bool:
    if not token or len(token) != 64:
        return False
    try:
        int(token, 16)
    except ValueError:
        return False
    return True


def new_token() -> str:
    import secrets

    return secrets.token_hex(32)


def load_or_create_token(config_path: Path) -> str:
    data: dict[str, Any] = {}
    if config_path.exists():
        try:
            loaded = json.loads(config_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                data = loaded
        except (OSError, ValueError):
            log("config.json unreadable; regenerating token")
    token = str(data.get("control_token") or "").strip()
    if is_valid_token(token):
        return token
    token = new_token()
    data["control_token"] = token
    data.setdefault("photocraft_host", "127.0.0.1")
    data.setdefault("photocraft_port", DEFAULT_PORT)
    try:
        config_path.parent.mkdir(parents=True, exist_ok=True)
        config_path.write_text(json.dumps(data, indent=2), encoding="utf-8")
        log("Generated new control token in %s", config_path)
    except OSError as exc:
        log("Could not persist token: %s", exc)
    return token


def ensure_patch_dir(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    return path


def build_core_command(
    core_exe: Path,
    token: str,
    patch_dir: Path,
    port: int = DEFAULT_PORT,
    forwarded: Sequence[str] = (),
) -> list[str]:
    command = [
        str(core_exe), "--control", str(port),
        "--control-token", token,
        "--automation-read-root", str(patch_dir),
        "--automation-write-root", str(patch_dir),
    ]
    command.extend(str(a) for a in forwarded)
    return command


def build_ui_command(pythonw: Path, ui_script: Path, core_pid: int, port: int = DEFAULT_PORT) -> list[str]:
    return [str(pythonw), str(ui_script), "--core-pid", str(core_pid), "--port", str(port)]


def wait_for_port(host: str, port: int, timeout: float = PORT_WAIT_S) -> bool:
    import socket

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with socket.create_connection((host, port), timeout=1.0):
                return True
        except OSError:
            time.sleep(POLL_S)
    return False


def pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if sys.platform == "win32":
        import ctypes

        handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, int(pid))
        if not handle:
            return False
        try:
            code = ctypes.c_ulong(0)
            if not ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return False
            return code.value == 259
        finally:
            ctypes.windll.kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def terminate(process: subprocess.Popen | None, timeout: float = 5.0) -> None:
    if process is None or process.poll() is not None:
        return
    try:
        process.terminate()
        process.wait(timeout=timeout)
        return
    except Exception:
        pass
    try:
        process.kill()
    except Exception:
        pass


def find_running_core() -> int | None:
    try:
        result = subprocess.run(
            ["tasklist", "/FI", f"IMAGENAME eq {CORE_EXE_NAME}", "/FO", "CSV", "/NH"],
            capture_output=True, text=True, timeout=10,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except Exception:
        return None
    for line in result.stdout.splitlines():
        parts = [p.strip('"') for p in line.split('","')]
        if len(parts) >= 2 and parts[0].strip('"').lower() == CORE_EXE_NAME.lower():
            try:
                return int(parts[1].strip('"'))
            except ValueError:
                continue
    return None


def _rpc(host: str, port: int, token: str, method: str, params: dict[str, Any] | None = None) -> Any:
    import socket

    with socket.create_connection((host, port), timeout=10.0) as sock:
        stream = sock.makefile("rwb")

        def send(request_id: int, name: str, args: dict[str, Any] | None) -> dict[str, Any]:
            payload = {"id": request_id, "method": name, "params": args or {}}
            stream.write((json.dumps(payload) + "\n").encode("utf-8"))
            stream.flush()
            line = stream.readline()
            if not line:
                raise OSError("server closed the connection")
            return json.loads(line.decode("utf-8"))

        send(1, "auth", {"token": token})
        reply = send(2, method, params)
    if not reply.get("ok"):
        raise OSError(str(reply.get("error") or "request rejected"))
    return reply.get("result")


def open_in_running_instance(files: Sequence[str], port: int = DEFAULT_PORT) -> int:
    token = load_or_create_token(APP_DIR / "config.json")
    opened: list[str] = []
    for path in files:
        last_error = "no method accepted"
        for method in ("app.open", "doc.open"):
            try:
                _rpc("127.0.0.1", port, token, method, {"path": str(path)})
                opened.append(str(path))
                last_error = ""
                break
            except OSError as exc:
                last_error = str(exc)
                if "unknown method" not in last_error:
                    break
        if last_error:
            log("Could not open %s: %s", path, last_error)
    return 0 if opened else 6


def main(argv: Sequence[str] | None = None) -> int:
    setup_logging()
    args = list(sys.argv[1:] if argv is None else argv)
    log("Launcher started; forwarded args: %s", args)

    core_exe, _launcher_exe = resolve_paths()
    if not core_exe.is_file():
        message = (
            f"PhotoCraft core not found:\n{core_exe}\n\n"
            "Run install.bat first, or restore photocraft_core.exe to photocraft.exe."
        )
        log(message)
        show_error("PhotoCraft Selection & Patch Bridge", message)
        return 2

    config_path = APP_DIR / "config.json"
    token = load_or_create_token(config_path)
    patch_dir = ensure_patch_dir(APP_DIR / ".tmp")

    running = find_running_core()
    if running is not None:
        log("Core already running, pid=%s", running)
        if args:
            return open_in_running_instance(args)
        return 0

    pythonw = APP_DIR / ".venv" / "Scripts" / "pythonw.exe"
    ui_script = APP_DIR / "ui.py"
    if not pythonw.is_file() or not ui_script.is_file():
        missing = pythonw if not pythonw.is_file() else ui_script
        message = (
            "PhotoCraft Selection & Patch Bridge is not installed correctly.\n\n"
            f"Missing: {missing}\n\nRun install.bat in {APP_DIR}."
        )
        log(message)
        show_error("PhotoCraft Selection & Patch Bridge", message)
        return 3

    command = build_core_command(core_exe, token, patch_dir, DEFAULT_PORT, args)
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
    try:
        core = subprocess.Popen(command, cwd=str(core_exe.parent), creationflags=creationflags)
    except OSError as exc:
        message = f"Could not start PhotoCraft:\n{exc}"
        log(message)
        show_error("PhotoCraft Selection & Patch Bridge", message)
        return 4

    ui: subprocess.Popen | None = None
    try:
        ready = wait_for_port("127.0.0.1", DEFAULT_PORT)
        log("Control port ready: %s", ready)
        ui_command = build_ui_command(pythonw, ui_script, core.pid, DEFAULT_PORT)
        try:
            ui = subprocess.Popen(
                ui_command, cwd=str(APP_DIR), creationflags=creationflags,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
        except OSError as exc:
            log("Toolbar failed to start: %s", exc)
            show_error(
                "PhotoCraft Selection & Patch Bridge",
                f"PhotoCraft started, but the toolbar could not launch:\n{exc}",
            )
        core.wait()
        log("Core exited with code %s", core.returncode)
    finally:
        terminate(ui)
        log("Launcher exiting")
    return 0


if __name__ == "__main__":
    sys.exit(main())
