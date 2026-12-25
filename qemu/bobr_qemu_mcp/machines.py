import asyncio
import contextlib
import os
import secrets
import signal
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import guest
from .config import Boot
from .display import QMP


@dataclass(frozen=True)
class Settings:
    roots: tuple[Path, ...]
    runtime: Path
    qemu: str = "qemu-system-x86_64"
    max_vms: int = 2
    memory_mib: int = 8192
    vcpus: int = 4
    idle: int = 900
    retention: int = 600
    log_bytes: int = 1 << 20
    powerdown: float = 10


class Console:
    def __init__(self, limit: int):
        self.limit = limit
        self.data = bytearray()
        self.end = 0

    async def pump(self, stream: asyncio.StreamReader) -> None:
        while chunk := await stream.read(65536):
            self.data.extend(chunk)
            self.end += len(chunk)
            del self.data[: -self.limit]

    def read(self, offset: int, limit: int) -> dict[str, Any]:
        first = self.end - len(self.data)
        start = min(self.end, max(first, offset))
        chunk = self.data[start - first : start - first + limit]
        return dict(
            text=chunk.decode(errors="replace"),
            next_offset=start + len(chunk),
            truncated=offset < first,
        )


class Machine:
    def __init__(self, boot: Boot, settings: Settings):
        self.boot = boot
        self.settings = settings
        self.vm_id = secrets.token_urlsafe(16)
        self.console = Console(settings.log_bytes)
        self.state = "starting"
        self.reason: str | None = None
        self.proc: asyncio.subprocess.Process
        self.done = asyncio.Event()
        self.ready_or_done = asyncio.Event()
        self.serial = asyncio.Lock()
        self.display = asyncio.Lock()
        self.size: tuple[int, int] | None = None
        self.last = time.monotonic()
        self.stopping: asyncio.Task[None] | None = None
        self.watcher: asyncio.Task[None]

    def status(self) -> dict[str, Any]:
        return dict(
            vm_id=self.vm_id,
            state=self.state,
            reason=self.reason,
            variant=self.boot.variant,
            artifacts=self.boot.artifacts,
            returncode=self.proc.returncode,
        )

    async def start(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(dir=self.settings.runtime, prefix="vm-")
        self.directory = Path(self.tmp.name)
        self.qmp = QMP(self.directory)
        env = {"PATH": os.environ["PATH"], "HOME": str(self.directory)}
        try:
            if len(bytes(self.directory / "diag.sock")) >= 108:
                raise ValueError("use a shorter runtime directory for Unix sockets")
            with (self.directory / "home.img").open("xb") as f:
                f.truncate(1 << 30)
            mkfs = await asyncio.create_subprocess_exec(
                "mkfs.ext4", "-q", "home.img", cwd=self.directory, env=env
            )
            try:
                async with asyncio.timeout(30):
                    if await mkfs.wait():
                        raise RuntimeError("mkfs.ext4 failed")
            finally:
                if mkfs.returncode is None:
                    mkfs.kill()
                    await mkfs.wait()
            self.proc = await asyncio.create_subprocess_exec(
                *self.boot.argv(self.settings.qemu),
                cwd=self.directory,
                env=env,
                start_new_session=True,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
            )
        except BaseException:
            self.tmp.cleanup()
            raise
        self.watcher = asyncio.create_task(self.watch())

    async def probe(self) -> None:
        try:
            async with asyncio.timeout(15):
                while True:
                    try:
                        await self.qmp.execute()
                        break
                    except (FileNotFoundError, ConnectionRefusedError):
                        await asyncio.sleep(0.05)
        except (OSError, ValueError, RuntimeError) as exc:
            self.reason = f"QMP startup failed: {exc or type(exc).__name__}"
            self.proc.terminate()
            try:
                async with asyncio.timeout(2):
                    await self.proc.wait()
            except TimeoutError:
                self.proc.kill()
            return
        if self.state != "starting":
            return
        self.state = "booting"
        while self.state == "booting":
            if await guest.run(
                self.directory / "diag.sock", "printf ready", 2
            ) == guest.Result("completed", 0, "ready"):
                if self.state == "booting":
                    self.state = "ready"
                    self.ready_or_done.set()
                return
            await asyncio.sleep(1)

    async def watch(self) -> None:
        assert self.proc.stdout
        pump = asyncio.create_task(self.console.pump(self.proc.stdout))
        probe = asyncio.create_task(self.probe())
        rc = await self.proc.wait()
        probe.cancel()
        await asyncio.gather(probe, return_exceptions=True)
        await pump
        if self.state == "stopping" and (
            rc == 0 or (self.reason in ("TERM", "KILL") and rc in (-15, -9))
        ):
            self.state = "stopped"
        else:
            self.state = "failed"
            self.reason = (
                self.reason
                if self.reason and self.reason.startswith("QMP startup")
                else f"QEMU exited ({rc})"
            )
        try:
            self.qmp.close()
            self.tmp.cleanup()
        except Exception as exc:
            self.state = "failed"
            self.reason = f"{self.reason}; cleanup failed: {exc}"
        finally:
            self.last = time.monotonic()
            self.ready_or_done.set()
            self.done.set()

    async def command(self, command: str, timeout: int) -> guest.Result:
        async with self.serial:
            try:
                if self.state not in ("ready", "booting"):
                    raise RuntimeError("VM unavailable")
                return await guest.run(self.directory / "diag.sock", command, timeout)
            finally:
                if self.state == "ready":
                    self.last = time.monotonic()

    async def stop(self) -> None:
        if not self.stopping and not self.done.is_set():
            self.stopping = asyncio.create_task(self.shutdown())
        if self.stopping:
            await asyncio.shield(self.stopping)

    async def shutdown(self) -> None:
        if self.proc.returncode is None:
            self.state = "stopping"
        for action, delay in [
            ("system_powerdown", self.settings.powerdown),
            ("quit", 2),
            ("TERM", 2),
            ("KILL", 2),
        ]:
            if self.proc.returncode is not None:
                break
            self.reason = action
            with contextlib.suppress(OSError, ValueError, RuntimeError):
                if action in ("TERM", "KILL"):
                    os.killpg(
                        self.proc.pid,
                        signal.SIGTERM if action == "TERM" else signal.SIGKILL,
                    )
                else:
                    await self.qmp.execute(action)
            try:
                async with asyncio.timeout(delay):
                    await self.done.wait()
                return
            except TimeoutError:
                continue
        await self.done.wait()


class Registry:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.machines: dict[str, Machine] = {}
        self.lock = asyncio.Lock()
        self.closed = False

    async def create(self, config: Path) -> dict[str, Any]:
        async with self.lock:
            if self.closed:
                raise RuntimeError("service closing")
            s = self.settings
            boot = Boot.load(config, s.roots)
            active = [m.boot for m in self.machines.values() if not m.done.is_set()]
            if (
                len(active) >= s.max_vms
                or sum(b.smp for b in active) + boot.smp > s.vcpus
                or sum(b.memory_mib for b in active) + boot.memory_mib > s.memory_mib
            ):
                raise ValueError("VM budget exceeded")
            vm = Machine(boot, s)
            await vm.start()
            self.machines[vm.vm_id] = vm
            return vm.status()

    def get(self, vm_id: str) -> Machine:
        if vm_id not in self.machines:
            raise ValueError("unknown VM")
        vm = self.machines[vm_id]
        if not vm.done.is_set():
            vm.last = time.monotonic()
        return vm

    async def reap(self) -> None:
        while True:
            await asyncio.sleep(1)
            for key, vm in list(self.machines.items()):
                elapsed = time.monotonic() - vm.last
                if vm.done.is_set():
                    if elapsed >= self.settings.retention:
                        del self.machines[key]
                elif (
                    vm.state != "stopping"
                    and not vm.display.locked()
                    and elapsed >= self.settings.idle
                ):
                    if vm.state != "ready" or not vm.serial.locked():
                        await vm.stop()

    async def close(self) -> None:
        async with self.lock:
            self.closed = True
            await asyncio.gather(*(vm.stop() for vm in self.machines.values()))
