"""One version under test: a snapshot of its files and a gateway running from it.

Nothing here imports the version under test. It is only started as separate processes.
"""

import asyncio
import io
import os
import secrets
import shutil
import socket
import subprocess
import tarfile
from dataclasses import dataclass, field
from pathlib import Path

import config
import httpx

# Variables of the caller's shell that the agent would read.
AGENT_PREFIXES = ("GEMINI", "GPT", "OPENAI", "EXOTEL", "DATABASE", "SMTP", "RESEND", "OUTBOUND")


@dataclass
class Arm:
    name: str
    ref: str
    root: Path  # the snapshot, laid out like the repository
    env: dict[str, str] = field(default_factory=dict)  # settings from render.yaml and overrides
    revision: str = ""

    @property
    def backend(self) -> Path:
        return self.root / "services" / "backend"


def _git(*args: str) -> bytes:
    return subprocess.run(
        ["git", "-C", str(config.ROOT), *args], check=True, capture_output=True
    ).stdout


def snapshot(name: str, spec: dict, folder: Path) -> Arm:
    """Copy a ref, or the current files, so that neither has a developer .env nor changes."""
    ref, root = spec["ref"], folder / name
    if root.exists():
        shutil.rmtree(root)
    root.mkdir(parents=True)
    if ref == "WORKTREE":
        listed = _git(
            "ls-files", "-z", "-co", "--exclude-standard", "--", "services/backend", "render.yaml"
        )
        for relative in filter(None, listed.decode().split("\0")):
            source = config.ROOT / relative
            if source.is_file() and source.name != ".env":
                (root / relative).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, root / relative)
        revision = _git("rev-parse", "--short", "HEAD").decode().strip() + " + uncommitted"
    else:
        archive = _git("archive", "--format=tar", ref, "services/backend", "render.yaml")
        with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
            tar.extractall(root, filter="data")
        revision = _git("rev-parse", "--short", ref).decode().strip()
    settings = config.render_env((root / "render.yaml").read_text(encoding="utf-8"))
    return Arm(name, ref, root, {**settings, **spec.get("env", {})}, revision)


def child_env(arm: Arm, extra: dict[str, str]) -> dict[str, str]:
    """Our environment without anything the agent reads, then the arm's settings."""
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.upper().startswith(AGENT_PREFIXES) and k.upper() not in arm.env
    }
    env.update(arm.env)
    env.update(
        {
            "PYTHONUTF8": "1",
            "PYTHONDONTWRITEBYTECODE": "1",
            "VOICE_PROVIDER": "gemini_live",
            "OUTBOUND_MODE": "off",
            "OUTBOUND_TEST_NUMBERS": "",
            "DEV_CLIENT": "false",
            "EMAIL_MODE": "off",
            "OPENAI_API_KEY": "",
        }
    )
    env.update(extra)
    return env


async def run_step(arm: Arm, args: list[str], env: dict[str, str]) -> None:
    """A migration or a seeding command in the arm's backend. Its output may hold passwords."""
    done = await asyncio.to_thread(
        subprocess.run,
        [str(config.PYTHON), *args],
        cwd=arm.backend,
        env=child_env(arm, env),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=300,
    )
    if done.returncode:
        tail = "\n".join(done.stderr.strip().splitlines()[-4:])
        raise RuntimeError(f"{' '.join(args[:4])} failed for {arm.name}:\n{config.redact(tail)}")


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class Gateway:
    user = "bench"

    def __init__(self, arm: Arm, env: dict[str, str], log: Path) -> None:
        self.arm, self.log = arm, log
        self.password = secrets.token_urlsafe(16)
        config.keep_secret(self.password)
        self.port = _free_port()
        self._env = {**env, "EXOTEL_WS_USER": self.user, "EXOTEL_WS_PASSWORD": self.password}
        self._process: subprocess.Popen | None = None
        self._output = None

    @property
    def url(self) -> str:
        return f"ws://127.0.0.1:{self.port}/ws/telephony/exotel"

    async def start(self) -> None:
        self.log.parent.mkdir(parents=True, exist_ok=True)
        self._output = self.log.open("ab")
        self._spawn()
        await self._wait_healthy()

    def _spawn(self) -> None:
        flags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
        command = [str(config.PYTHON), "-m", "uvicorn", "app.gateway:app", "--port", str(self.port)]
        self._process = subprocess.Popen(
            command,
            cwd=self.arm.backend,
            env=child_env(self.arm, self._env),
            stdout=self._output,
            stderr=subprocess.STDOUT,
            creationflags=flags,
        )

    async def _wait_healthy(self) -> None:
        async with httpx.AsyncClient(trust_env=False) as client:
            for _ in range(240):
                if self._process.poll() is not None:
                    break
                try:
                    health = await client.get(f"http://127.0.0.1:{self.port}/healthz")
                    if health.status_code == 200:
                        return
                except httpx.HTTPError:
                    pass
                await asyncio.sleep(0.25)
        self.stop()
        raise RuntimeError(f"the gateway of {self.arm.name} did not start:\n{self.tail()}")

    @property
    def alive(self) -> bool:
        return bool(self._process and self._process.poll() is None)

    def tail(self, lines: int = 8) -> str:
        if not self.log.exists():
            return ""
        text = self.log.read_text(encoding="utf-8", errors="replace")
        return config.redact("\n".join(text.splitlines()[-lines:]))

    def last_line(self, ending: str) -> str:
        """The gateway's last log line about this kind of ending, such as a refused connection."""
        lines = [line for line in self.tail(200).splitlines() if ending in line]
        return lines[-1][-300:] if lines else ""

    def stop(self) -> None:
        process, self._process = self._process, None
        if process and process.poll() is None:
            if os.name == "nt":  # the venv launcher has a child of its own
                subprocess.run(
                    ["taskkill", "/T", "/F", "/PID", str(process.pid)], capture_output=True
                )
            else:
                process.terminate()
            try:
                process.wait(10)
            except subprocess.TimeoutExpired:
                process.kill()
        if self._output:
            self._output.close()
            self._output = None
            text = self.log.read_text(encoding="utf-8", errors="replace")
            self.log.write_text(config.redact(text), encoding="utf-8")
