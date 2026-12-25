import asyncio
import base64
import json
import socket
from contextlib import asynccontextmanager
from io import BytesIO

import httpx
import pytest
import uvicorn
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from mcp.types import ImageContent
from PIL import Image

from bobr_qemu_mcp.server import application

AUTH = {"Authorization": "Bearer test-only"}


@pytest.fixture
async def endpoint(settings):
    with socket.socket() as sock:
        host = "127.0.0.1"
        sock.bind((host, 0))
        port = sock.getsockname()[1]
        app = application(settings, b"test-only", host, port)
        server = uvicorn.Server(uvicorn.Config(app, log_level="error", ws="none"))
        serving = asyncio.create_task(server.serve(sockets=[sock]))
        try:
            async with asyncio.timeout(5):
                while not server.started:
                    await asyncio.sleep(0.01)
            yield f"http://{host}:{port}/mcp"
        finally:
            server.should_exit = True
            await serving
            assert not list(settings.runtime.iterdir())


@asynccontextmanager
async def client(endpoint):
    async with (
        httpx.AsyncClient(headers=AUTH, trust_env=False) as http,
        streamable_http_client(endpoint, http_client=http) as (read, write, _),
        ClientSession(read, write) as session,
    ):
        await session.initialize()
        yield session


async def call(session, name, **args):
    result = await session.call_tool("vm_" + name, args)
    assert not result.isError, result.content
    return result.structuredContent


async def test_auth(endpoint, settings):
    with pytest.raises(ValueError):
        application(settings, b"token", "0.0.0.0", 8765)
    async with httpx.AsyncClient(trust_env=False) as http:
        for headers, status in [
            ({}, 401),
            ({"Authorization": "Bearer bad"}, 401),
            ({**AUTH, "Origin": "http://bad"}, 403),
            ({**AUTH, "Host": "bad"}, 421),
        ]:
            assert (
                await http.post(endpoint, headers=headers, json={})
            ).status_code == status


async def test_clients(endpoint, config, settings):
    async with client(endpoint) as a, client(endpoint) as b:
        assert len((await a.list_tools()).tools) == 12
        vm = (await call(a, "create", config=str(config)))["vm_id"]
        args = {"vm_id": vm}
        assert (await call(b, "wait_ready", **args, timeout=5))["state"] == "ready"
        assert "boot log" in (await call(a, "console", **args))["text"]
        for command, kind, code in [
            ("exit 4", "completed", 4),
            ("exit 124", "completed", 124),
            ("timeout", "timeout", 124),
            ("disconnect", "transport_error", None),
        ]:
            res = await call(b, "exec", **args, command=command)
            assert (res["kind"], res["code"]) == (kind, code)
        frame = await a.call_tool("vm_screenshot", args)
        assert not frame.isError, frame.content
        assert isinstance(frame.content[1], ImageContent)
        assert not list(settings.runtime.glob("*/screen.png"))
    async with client(endpoint) as c:
        assert (await call(c, "list"))["machines"][0]["vm_id"] == vm
        assert (await call(c, "exec", **args, command="test"))["output"] == "test"
        obj = json.loads(config.read_text())
        obj["variant"] = "gnome"
        config.write_text(json.dumps(obj))
        gui = {"vm_id": (await call(c, "create", config=str(config)))["vm_id"]}
        assert (await call(c, "wait_ready", **gui, timeout=5))["state"] == "ready"
        assert len(list(settings.runtime.glob("*/home.img"))) == 2
        assert (await call(c, "stop", **args))["reason"] == "system_powerdown"
        assert (await call(c, "stop", **args))["state"] == "stopped"
        assert (await c.call_tool("vm_pointer", dict(gui, x=1, y=1))).isError
        frame = await c.call_tool("vm_screenshot", gui)
        assert not frame.isError, frame.content
        img = Image.open(BytesIO(base64.b64decode(frame.content[1].data)))
        assert img.size == (2, 2) and img.getpixel((1, 1)) == (255, 0, 0)
        await call(c, "pointer", **gui, x=1, y=1, action="click")
        await call(c, "key", **gui, keys=["ctrl", "a"])
        await call(c, "type", **gui, text="A?")
        await call(c, "scroll", **gui, direction="down")
        directory = next(settings.runtime.iterdir())
        records = [
            json.loads(line)
            for line in (directory / "requests").read_text().splitlines()
        ]
        events = records[1]["arguments"]["events"]
        assert [e["data"]["value"] for e in events] == [32767, 32767]
        assert records[-1]["arguments"]["events"][0]["data"] == {
            "button": "wheel-down",
            "down": False,
        }
        (directory / "resized").touch()
        assert (await c.call_tool("vm_pointer", dict(gui, x=1, y=1))).isError
        # Leave this guest running to exercise ASGI lifespan cleanup.


async def test_wait_timeout(endpoint, config):
    (config.parent / "kernel").write_text("unready")
    async with client(endpoint) as session:
        vm = await call(session, "create", config=str(config))
        result = await call(session, "wait_ready", vm_id=vm["vm_id"], timeout=1)
        assert result["state"] == "booting" and result["reason"] == "readiness timeout"
