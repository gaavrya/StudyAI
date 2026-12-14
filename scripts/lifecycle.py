"""Управление фоновым запуском StudyAI."""

import argparse
import fcntl
import json
import logging
import os
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit

RUN_DIR = Path("data/run")
CONTROL = RUN_DIR / "control.sock"
APP_URL = "http://127.0.0.1:8000"
OLLAMA_CLI = Path("data/ollama/cli/ollama")
OLLAMA_RESOURCES = Path("/Applications/Ollama.app/Contents/Resources")
STATUS = b"S"
STOP = b"Q"
OK = b"1"


def spawn(name, script, **env):
    with (RUN_DIR / f"{name}.log").open("ab") as log:
        child = subprocess.Popen(
            [script], stdin=subprocess.DEVNULL, stdout=log,
            stderr=subprocess.STDOUT, start_new_session=True,
            env={**os.environ, **env},
        )
    return child


def save_pid(name, pid):
    (RUN_DIR / f"{name}.pid").write_text(f"{pid}\n")
    logging.info("%s запущен, PID %s", name, pid)


def shutdown(name, child, timeout):
    if child.poll() is None:
        child.terminate()
        try:
            child.wait(timeout)
        except subprocess.TimeoutExpired:
            logging.warning("%s не завершился по SIGTERM. Останавливаю его группу.", name)
            # Popen создал отдельную сессию. PID лидера ещё не освобождён.
            try:
                os.killpg(child.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            child.wait()
    logging.info("%s завершён с кодом %s", name, child.returncode)
    (RUN_DIR / f"{name}.pid").unlink(missing_ok=True)


def wait_ready(child, probe, timeout):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline and child.poll() is None:
        if probe() and child.poll() is None:
            return True
        time.sleep(0.2)
    return False


def ollama_models(client, base):
    import httpx

    try:
        response = client.get(base + "/api/tags")
        response.raise_for_status()
        return {model["name"] for model in response.json()["models"]}
    except (httpx.HTTPError, httpx.InvalidURL, KeyError, TypeError, ValueError):
        return None


def check_model(client, settings, start_ollama):
    import httpx

    if settings["provider"] == "cloud":
        try:
            result = client.post(APP_URL + "/api/settings/test-connection", timeout=12)
            result.raise_for_status()
            return f'{settings["cloud_model"]} — {result.json()["detail"]}.'
        except httpx.HTTPError:
            return "Не удалось проверить облачную модель. Проверьте подключение в настройках."

    from backend.config import Config

    base = Config().ollama_url.rstrip("/")
    model = settings["ollama_model"]
    models = ollama_models(client, base)
    path = os.pathsep.join((os.environ.get("PATH", os.defpath), str(OLLAMA_RESOURCES)))
    cli = str(OLLAMA_CLI) if os.access(OLLAMA_CLI, os.X_OK) else shutil.which("ollama", path=path)
    if models is None:
        try:
            endpoint = urlsplit(base)
        except ValueError:
            return "Проверьте адрес Ollama в OLLAMA_URL."
        local_http = (
            endpoint.scheme == "http"
            and endpoint.hostname in {"127.0.0.1", "localhost", "::1"}
            and endpoint.username is None
            and not (endpoint.path or endpoint.query or endpoint.fragment)
        )
        if not local_http:
            return "Ollama по адресу из OLLAMA_URL недоступен."
        if cli is None:
            return "Ollama не найден. Установите его или выберите облачный провайдер."
        ollama = start_ollama(OLLAMA_HOST=base, PATH=path)
        if not wait_ready(ollama, lambda: ollama_models(client, base) is not None, 15):
            shutdown("ollama", ollama, 5)
            return "Ollama не запустился. Подробности в data/run/ollama.log."
        models = ollama_models(client, base)
    if models is None:
        return "Ollama перестал отвечать. Проверьте подключение в настройках."
    if model not in models:
        command = " ".join(shlex.quote(part) for part in (cli or "ollama", "pull", model))
        return f"Модель {model} отсутствует. Для загрузки выполните OLLAMA_HOST={shlex.quote(base)} {command}"
    return f"Модель {model} доступна в Ollama."


def supervise():
    import httpx

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    backend = ollama = reply = None
    stopping = False

    def request_stop(*_):
        nonlocal stopping
        stopping = True

    def start_ollama(**env):
        nonlocal ollama
        ollama = spawn("ollama", "./scripts/ollama.sh", **env)
        save_pid("ollama", ollama.pid)
        return ollama

    signal.signal(signal.SIGTERM, request_stop)
    with socket.socket(socket.AF_UNIX) as server:
        server.bind(str(CONTROL))
        server.listen()
        server.settimeout(0.5)
        try:
            save_pid("manager", os.getpid())
            backend = spawn(
                "fastapi", "./scripts/run.sh", PYTHONUNBUFFERED="1",
                UVICORN_TIMEOUT_GRACEFUL_SHUTDOWN="15",
            )
            save_pid("fastapi", backend.pid)
            with httpx.Client(timeout=2, trust_env=False) as client:
                def health():
                    try:
                        return client.get(APP_URL + "/api/health").json() == {"status": "ok"}
                    except (httpx.HTTPError, ValueError):
                        return False

                if not wait_ready(backend, health, 30):
                    raise RuntimeError("FastAPI не запустился. Подробности в data/run/fastapi.log.")
                settings = client.get(APP_URL + "/api/settings")
                settings.raise_for_status()
                message = check_model(client, settings.json(), start_ollama)
            logging.info("%s", message)
            try:
                print(json.dumps(message), flush=True)
            except BrokenPipeError:
                pass
            while not stopping and backend.poll() is None:
                if ollama is not None and ollama.poll() is not None:
                    shutdown("ollama", ollama, 5)
                    ollama = None
                try:
                    conn, _ = server.accept()
                except TimeoutError:
                    continue
                try:
                    conn.settimeout(1)
                    if conn.recv(1) == STOP:
                        reply = conn
                        break
                    conn.sendall(OK)
                except OSError:
                    pass
                conn.close()
        finally:
            if backend is not None:
                shutdown("fastapi", backend, 20)
            if ollama is not None:
                shutdown("ollama", ollama, 8)
            (RUN_DIR / "manager.pid").unlink(missing_ok=True)
            CONTROL.unlink()
            if reply is not None:
                with reply:
                    try:
                        reply.sendall(OK)
                    except OSError:
                        pass


def request(command, timeout):
    with socket.socket(socket.AF_UNIX) as conn:
        conn.settimeout(timeout)
        try:
            conn.connect(str(CONTROL))
        except (FileNotFoundError, ConnectionRefusedError):
            return None
        conn.sendall(command)
        return conn.recv(1)


def clear_stale_state():
    if CONTROL.is_socket():
        CONTROL.unlink()
    for name in ("manager", "fastapi", "ollama"):
        (RUN_DIR / f"{name}.pid").unlink(missing_ok=True)


def start(no_browser):
    if request(STATUS, 3) == OK:
        print(f"StudyAI уже запущен — {APP_URL}")
    else:
        with socket.socket() as listener:
            if listener.connect_ex(("127.0.0.1", 8000)) == 0:
                raise RuntimeError("Порт 8000 уже занят. StudyAI через start.sh не запущен.")
        clear_stale_state()
        with (RUN_DIR / "manager.log").open("ab") as log:
            manager = subprocess.Popen(
                [sys.executable, "-m", "scripts.lifecycle", "_serve"],
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=log,
                start_new_session=True, text=True,
            )
        with manager.stdout:
            result = manager.stdout.readline()
        if not result:
            manager.wait()
            raise RuntimeError("StudyAI не запустился. Проверьте журналы в data/run/.")
        print(json.loads(result))
        print(f"StudyAI запущен — {APP_URL}")
    if not no_browser and subprocess.run(["/usr/bin/open", APP_URL], check=False).returncode:
        print(f"Откройте {APP_URL} в браузере вручную.", file=sys.stderr)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=("start", "stop", "_serve"))
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()
    if args.command == "_serve":
        supervise()
        return 0
    RUN_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (RUN_DIR / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if args.command == "start":
            start(args.no_browser)
        else:
            result = request(STOP, 35)
            if result == OK:
                print("StudyAI остановлен.")
            elif result is None:
                clear_stale_state()
                print("StudyAI не запущен через start.sh.")
            else:
                raise RuntimeError("Остановка не подтверждена. Проверьте data/run/manager.log.")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, RuntimeError) as exc:
        print(str(exc), file=sys.stderr)
        sys.exit(1)
