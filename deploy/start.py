"""Runs the product in one container: prepares the database, then keeps five processes running.

If any of them stops, all are stopped and the exit code is not zero, so the host restarts the
container. SIGTERM and SIGINT stop all of them and exit with zero.
"""

import os
import pwd
import re
import signal
import subprocess
import sys
import time
from urllib.parse import urlsplit

from sqlalchemy.engine import make_url

BACKEND = "/app/backend"
WEB = "/app/web"
DEPLOY = "/app/deploy"
PYTHON = sys.executable
USER = "app"
INTERNAL_PORTS = {3100, 8090, 8100}
# The gateway gets this long to close its calls and save them. The host kills after 30 s.
GATEWAY_GRACE_S = 25
KILL_AFTER_S = 27

stopping = False


class ConfigError(Exception):
    """A message that is safe to print: it never holds a value that could be secret."""


def say(message: str) -> None:
    print(f"start: {message}", flush=True)


def public_addresses(public_url: str) -> tuple[str, str]:
    """(web origin, websocket base) for PUBLIC_URL."""
    problem = ConfigError("PUBLIC_URL must be an address such as https://crm.example.com")
    try:
        parts = urlsplit(public_url)
        host, port = parts.hostname, parts.port
    except ValueError:
        raise problem from None
    local = host in ("localhost", "127.0.0.1")
    if parts.scheme != "https" and not (parts.scheme == "http" and local):
        raise problem
    if not host or "@" in parts.netloc or parts.path not in ("", "/"):
        raise problem
    if parts.query or parts.fragment:
        raise problem
    netloc = f"[{host}]" if ":" in host else host
    if port and port != {"https": 443, "http": 80}[parts.scheme]:
        netloc += f":{port}"
    socket_scheme = "wss" if parts.scheme == "https" else "ws"
    return f"{parts.scheme}://{netloc}", f"{socket_scheme}://{netloc}"


def database_urls(owner: str, app: str, app_password: str) -> tuple[str, str]:
    """(owner, app) in the form the backend takes.

    The owner's may be exactly as Neon gives it. Without one for the app, it is the same database
    as app_user with APP_DB_PASSWORD.
    """

    def clean(name: str, value: str):
        try:
            url = make_url(value)
        except Exception:
            raise ConfigError(f"{name} is not a database address.") from None
        if url.drivername not in ("postgres", "postgresql", "postgresql+asyncpg"):
            raise ConfigError(f"{name} must start with postgresql://")
        query = dict(url.query)
        query.pop("channel_binding", None)
        if mode := query.pop("sslmode", None):
            query["ssl"] = mode
        host = url.host or ""
        if host.endswith(".neon.tech"):
            # The direct address: the pooled one breaks prepared statements and migrations.
            first, _, rest = host.partition(".")
            host = f"{first.removesuffix('-pooler')}.{rest}"
        return url.set(drivername="postgresql+asyncpg", host=host, query=query)

    owner_url = clean("DATABASE_OWNER_URL", owner)
    if app:
        app_url = clean("DATABASE_URL", app)
    elif app_password:
        app_url = owner_url.set(username="app_user", password=app_password)
    else:
        raise ConfigError("Set APP_DB_PASSWORD, or DATABASE_URL.")
    return tuple(url.render_as_string(hide_password=False) for url in (owner_url, app_url))


def environment() -> dict[str, str]:
    env = dict(os.environ)

    def default(name: str, value: str) -> str:
        env[name] = env.get(name, "").strip() or value
        return env[name]

    port = default("PORT", "10000")
    if not port.isdigit() or not 0 < int(port) < 65536 or int(port) in INTERNAL_PORTS:
        raise ConfigError("PORT must be a port number other than 3100, 8090 and 8100.")
    if default("OUTBOUND_MODE", "off") not in ("off", "dev", "test", "live"):
        raise ConfigError("OUTBOUND_MODE must be off, dev, test or live.")
    if not os.path.isabs(default("DATA_DIR", "/data")):
        raise ConfigError("DATA_DIR must be an absolute path, on the disk.")
    owner = env.get("DATABASE_OWNER_URL", "").strip()
    if not owner:
        raise ConfigError("DATABASE_OWNER_URL is not set.")
    env["DATABASE_OWNER_URL"], env["DATABASE_URL"] = database_urls(
        owner, env.get("DATABASE_URL", "").strip(), env.pop("APP_DB_PASSWORD", "").strip()
    )

    origin, socket = public_addresses(env.get("PUBLIC_URL", "").strip())
    default("WEB_ORIGINS", origin)
    default("BROWSER_CALL_URL", f"{socket}/ws/browser")
    default("EXOTEL_STREAM_URL", f"{socket}/ws/telephony/exotel")

    header = env.get("CLIENT_IP_HEADER", "").strip()
    if header and not re.fullmatch(r"[A-Za-z0-9-]+", header):
        raise ConfigError("CLIENT_IP_HEADER must be a header name, or empty.")
    source = f"http.request.header.{header}" if header else "http.request.remote.host"
    env["VISITOR_SOURCE"] = "{" + source + "}"

    env["DEV_CLIENT"] = "false"
    env["HOME"] = env["XDG_CONFIG_HOME"] = env["XDG_DATA_HOME"] = "/tmp"
    return env


def run_as() -> dict:
    """Popen arguments that drop from root to the app user. Empty if we are not root."""
    if os.geteuid() != 0:
        return {}
    user = pwd.getpwnam(USER)
    return {"user": user.pw_uid, "group": user.pw_gid, "extra_groups": []}


def take_data_dir(path: str) -> None:
    """Hosts mount disks owned by root, so hand ours to the app user, then prove it can write."""
    try:
        os.makedirs(path, exist_ok=True)
        if os.geteuid() == 0:
            user = pwd.getpwnam(USER)
            for folder, folders, files in os.walk(path):
                for entry in [folder, *(os.path.join(folder, n) for n in folders + files)]:
                    if os.lstat(entry).st_uid != user.pw_uid:
                        os.lchown(entry, user.pw_uid, user.pw_gid)
    except OSError as error:
        say(f"could not prepare DATA_DIR ({type(error).__name__})")
    probe = "import sys, tempfile; tempfile.TemporaryFile(dir=sys.argv[1]).close()"
    result = subprocess.run([PYTHON, "-c", probe, path], capture_output=True, **run_as())
    if result.returncode != 0:
        raise ConfigError(f"DATA_DIR ({path}) is not writable. Mount the disk there.")


def services() -> list[tuple[str, list[str], str, int]]:
    """(name, command, folder, signal that stops it)."""

    def uvicorn(app: str, listen: str, *extra: str) -> list[str]:
        # One process each. No access log: paths carry search terms, which can be phone numbers.
        return [
            *(PYTHON, "-m", "uvicorn", app, "--host", "127.0.0.1", "--port", listen),
            *("--workers", "1", "--no-access-log"),
            *("--proxy-headers", "--forwarded-allow-ips", "127.0.0.1"),
            *extra,
        ]

    gateway = uvicorn(
        "app.gateway:app", "8090", "--timeout-graceful-shutdown", str(GATEWAY_GRACE_S)
    )
    api = uvicorn("app.api.main:app", "8100", "--timeout-graceful-shutdown", "10")
    next_start = ["node", "node_modules/next/dist/bin/next", "start"]
    caddy = ["caddy", "run", "--config", f"{DEPLOY}/Caddyfile", "--adapter", "caddyfile"]
    return [
        ("gateway", gateway, BACKEND, signal.SIGTERM),
        ("api", api, BACKEND, signal.SIGTERM),
        # SIGINT, so that it hands back the job it holds.
        ("worker", [PYTHON, "-m", "app.worker"], BACKEND, signal.SIGINT),
        ("web", [*next_start, "-H", "127.0.0.1", "-p", "3100"], WEB, signal.SIGTERM),
        ("caddy", caddy, DEPLOY, signal.SIGTERM),
    ]


def reap() -> list[tuple[int, int]]:
    """Every child that has ended, adopted ones included: we are process 1."""
    ended = []
    while True:
        try:
            pid, status = os.waitpid(-1, os.WNOHANG)
        except ChildProcessError:
            return ended
        if pid == 0:
            return ended
        ended.append((pid, os.waitstatus_to_exitcode(status)))


def send(pid: int, number: int) -> None:
    try:
        os.kill(pid, number)
    except ProcessLookupError:
        pass


def stop(running: dict[int, tuple[str, int]]) -> bool:
    """Stops all of them. False if one had to be killed."""
    for pid, (_, number) in running.items():
        send(pid, number)
    deadline = time.monotonic() + KILL_AFTER_S
    while running and time.monotonic() < deadline:
        for pid, _ in reap():
            running.pop(pid, None)
        time.sleep(0.1)
    for pid, (name, _) in running.items():
        say(f"the {name} did not stop in time and was killed")
        send(pid, signal.SIGKILL)
    return not running


def on_signal(*_: object) -> None:
    global stopping
    stopping = True


def main() -> int:
    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)
    os.umask(0o027)
    try:
        env = environment()
        take_data_dir(env["DATA_DIR"])
    except ConfigError as error:
        say(str(error))
        return 1

    drop = run_as()
    say("preparing the database")
    prepare = subprocess.Popen([PYTHON, f"{DEPLOY}/prepare_db.py"], cwd=BACKEND, env=env, **drop)
    while prepare.poll() is None:
        if stopping:
            prepare.kill()
            prepare.wait()
            return 0
        time.sleep(0.1)
    if prepare.returncode != 0:
        say("the database is not ready; nothing was started")
        return 1
    del env["DATABASE_OWNER_URL"]

    running: dict[int, tuple[str, int]] = {}
    failed = False
    # Held on to: Python reaps a dropped Popen itself, and we would never learn that it ended.
    processes: list[subprocess.Popen] = []
    try:
        for name, command, folder, number in services():
            processes.append(subprocess.Popen(command, cwd=folder, env=env, **drop))
            running[processes[-1].pid] = (name, number)
        say(f"started, listening on port {env['PORT']}, callbacks {env['OUTBOUND_MODE']}")
        while not stopping and not failed:
            for pid, code in reap():
                if pid in running:
                    name, _ = running.pop(pid)
                    # A stop request also reaches here if the whole process group was signalled.
                    if not stopping:
                        say(f"the {name} stopped (exit {code}); stopping everything")
                        failed = True
            time.sleep(0.2)
    except OSError as error:
        say(f"a process could not be started ({type(error).__name__})")
        failed = True
    say("stopping")
    clean = stop(running)
    say("stopped")
    return 1 if failed or not clean else 0


if __name__ == "__main__":
    sys.exit(main())
