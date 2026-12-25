import argparse
import asyncio
import base64
import ipaddress
import os
import secrets
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from dataclasses import asdict
from pathlib import Path
from typing import Annotated, Any, Literal

import uvicorn
from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ImageContent, TextContent
from pydantic import Field
from starlette.applications import Starlette
from starlette.datastructures import Headers
from starlette.responses import Response
from starlette.types import ASGIApp, Receive, Scope, Send

from .display import chord
from .machines import Registry, Settings

Timeout = Annotated[int, Field(ge=1, le=3600)]


def application(settings: Settings, token: bytes, host: str, port: int) -> ASGIApp:
    if (
        not ipaddress.ip_address(host).is_loopback
        or not token
        or not 1 <= port <= 65535
    ):
        raise ValueError("expected loopback IP, valid port and nonempty bearer token")
    address = f"[{host}]:{port}" if ":" in host else f"{host}:{port}"
    server = FastMCP(
        "bobr-qemu-mcp",
        host=host,
        port=port,
        stateless_http=True,
        json_response=True,
        transport_security=TransportSecuritySettings(
            allowed_hosts=[address], allowed_origins=["http://" + address]
        ),
    )
    registry = Registry(settings)

    @server.tool()
    async def vm_create(config: str) -> dict[str, Any]:
        """Start the image described by an absolute path to qemu.json."""
        if not Path(config).is_absolute():
            raise ValueError("expected absolute config path")
        return await asyncio.shield(registry.create(Path(config)))

    @server.tool()
    def vm_list() -> dict[str, Any]:
        """List VMs including recently stopped machines for all trusted clients."""
        return {"machines": [vm.status() for vm in registry.machines.values()]}

    @server.tool()
    def vm_status(vm_id: str) -> dict[str, Any]:
        """Report state, exit reason and resolved artifacts."""
        return registry.get(vm_id).status()

    @server.tool()
    async def vm_wait_ready(vm_id: str, timeout: Timeout = 60) -> dict[str, Any]:
        """Wait for guest Bash, not desktop readiness. Timeout does not stop the VM."""
        vm = registry.get(vm_id)
        try:
            async with asyncio.timeout(timeout):
                await vm.ready_or_done.wait()
        except TimeoutError:
            return dict(vm.status(), reason="readiness timeout")
        return vm.status()

    @server.tool()
    def vm_console(
        vm_id: str,
        offset: Annotated[int, Field(ge=0)] = 0,
        limit: Annotated[int, Field(ge=1, le=65536)] = 16384,
    ) -> dict[str, Any]:
        """Read boot log by byte offset. Truncated means earlier bytes were evicted."""
        return registry.get(vm_id).console.read(offset, limit)

    @server.tool()
    async def vm_exec(
        vm_id: str, command: str, timeout: Timeout = 30
    ) -> dict[str, Any]:
        """Run Bash as guest root once. A transport_error leaves the outcome unknown."""
        vm = registry.get(vm_id)
        if vm.state != "ready":
            raise ValueError("guest is not ready")
        return asdict(await asyncio.shield(vm.command(command, timeout)))

    @server.tool()
    async def vm_screenshot(vm_id: str) -> list[TextContent | ImageContent]:
        """Capture a PNG and record pixel dimensions for vm_pointer."""
        vm = registry.get(vm_id)
        async with vm.display:
            data, vm.size = await vm.qmp.screenshot(vm.boot.variant != "plain")
            width, height = vm.size
            return [
                TextContent(type="text", text=f"width={width} height={height}"),
                ImageContent(
                    type="image",
                    mimeType="image/png",
                    data=base64.b64encode(data).decode(),
                ),
            ]

    @server.tool()
    async def vm_key(vm_id: str, keys: list[str]) -> None:
        """Press a chord using QEMU qcodes such as ['ctrl','a']."""
        vm = registry.get(vm_id)
        async with vm.display:
            await vm.qmp.key(keys)

    @server.tool()
    async def vm_type(vm_id: str, text: Annotated[str, Field(max_length=1024)]) -> None:
        """Type printable ASCII using the US keyboard layout."""
        vm = registry.get(vm_id)
        async with vm.display:
            for keys in map_chords(text):
                await vm.qmp.key(keys)

    @server.tool()
    async def vm_pointer(
        vm_id: str,
        x: int,
        y: int,
        button: Literal["left", "middle", "right"] = "left",
        action: Literal["move", "click", "press", "release"] = "move",
    ) -> None:
        """Use pixel coordinates from the last screenshot (origin at top left)."""
        vm = registry.get(vm_id)
        async with vm.display:
            if (
                not vm.size
                or (await vm.qmp.screenshot(vm.boot.variant != "plain"))[1] != vm.size
            ):
                vm.size = None
                raise ValueError("take a new screenshot first")
            await vm.qmp.pointer(vm.size, x, y, button, action)

    @server.tool()
    async def vm_scroll(
        vm_id: str,
        direction: Literal["up", "down"],
        amount: Annotated[int, Field(ge=1, le=100)] = 1,
    ) -> None:
        """Scroll at the current pointer position."""
        vm = registry.get(vm_id)
        async with vm.display:
            for _ in range(amount):
                for down in (True, False):
                    await vm.qmp.button("wheel-" + direction, down)

    @server.tool()
    async def vm_stop(vm_id: str) -> dict[str, Any]:
        """Request powerdown and escalate if necessary. Safe to repeat."""
        vm = registry.get(vm_id)
        await vm.stop()
        return vm.status()

    app = server.streamable_http_app()
    sdk_lifespan = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(app: Starlette) -> AsyncIterator[None]:
        async with sdk_lifespan(app):
            reaper = asyncio.create_task(registry.reap())
            try:
                yield
            finally:
                reaper.cancel()
                with suppress(asyncio.CancelledError):
                    await reaper
                await registry.close()

    app.router.lifespan_context = lifespan

    async def authenticated(scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            headers = Headers(scope=scope)
            auth = headers.getlist("authorization")
            if len(auth) != 1 or not secrets.compare_digest(
                auth[0].encode("latin1"), b"Bearer " + token
            ):
                await Response(status_code=401)(scope, receive, send)
                return
            if len(headers.getlist("origin")) > 1 or headers.get("origin") == "":
                await Response(status_code=403)(scope, receive, send)
                return
        await app(scope, receive, send)

    return authenticated


def map_chords(text: str) -> list[list[str]]:
    return [chord(c) for c in text]


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--store", type=Path, required=True, action="append")
    parser.add_argument("--runtime", type=Path, required=True)
    parser.add_argument("--token-file", type=Path, required=True)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--qemu", default="qemu-system-x86_64")
    for option in ("max_vms", "memory_mib", "vcpus", "idle", "retention", "log_bytes"):
        parser.add_argument(
            "--" + option.replace("_", "-"), type=int, default=getattr(Settings, option)
        )
    args = parser.parse_args()
    roots = tuple(p.resolve(strict=True) for p in args.store)
    runtime = args.runtime.resolve()
    runtime.mkdir(mode=0o700, parents=True, exist_ok=True)
    if runtime.stat().st_uid != os.getuid() or runtime.stat().st_mode & 0o077:
        parser.error("runtime directory must be private")
    settings = Settings(
        roots,
        runtime,
        args.qemu,
        args.max_vms,
        args.memory_mib,
        args.vcpus,
        args.idle,
        args.retention,
        args.log_bytes,
    )
    if (
        min(
            settings.max_vms,
            settings.memory_mib,
            settings.vcpus,
            settings.idle,
            settings.retention,
            settings.log_bytes,
        )
        < 1
    ):
        parser.error("limits must be positive")
    token = args.token_file.read_bytes().strip()
    app = application(settings, token, args.host, args.port)
    uvicorn.run(
        app,
        host=args.host,
        port=args.port,
        proxy_headers=False,
        access_log=False,
        timeout_graceful_shutdown=5,
    )
