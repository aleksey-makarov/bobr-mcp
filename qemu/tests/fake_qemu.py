#!/usr/bin/env python3
"""Small QEMU stand-in. The kernel fixture selects the failure mode."""

import asyncio
import base64
import json
import re
import signal
import struct
import sys
from pathlib import Path

mode = Path(sys.argv[sys.argv.index("-kernel") + 1]).read_text()
if mode == "crash":
    sys.exit(42)
if mode == "hang":
    signal.signal(signal.SIGTERM, signal.SIG_IGN)

done = asyncio.Event()
PNG = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="


async def qmp(reader, writer):
    writer.write(b'{"QMP":{}}\n')
    async for line in reader:
        msg = json.loads(line)
        with Path("requests").open("ab") as out:
            out.write(line)
        name = msg["execute"]
        if mode == "broken":
            writer.write(b'{"error":{"desc":"failed"}}\n')
            return
        if name == "screendump":
            Path(msg["arguments"]["filename"]).write_bytes(base64.b64decode(PNG))
        writer.write(b'{"event":"TEST"}\n{"return":{}}\n')
        if name == "system_powerdown" and mode == "bad_exit":
            import os

            os._exit(17)
        if name in ("system_powerdown", "quit") and mode != "hang":
            done.set()


async def serial(reader, writer):
    line = await reader.readline()
    nonce = re.search(rb"M=(\w+);", line)[1]
    command = base64.b64decode(re.search(rb"printf '%s' '([^']*)'", line)[1])
    if mode == "unready" or command == b"disconnect":
        writer.close()
        return
    if command == b"slow":
        await asyncio.sleep(1.5)
    body = b"ready" if command == b"printf ready" else command
    code = b"0"
    if command.startswith(b"exit "):
        code = command.split()[1]
    elif command == b"timeout":
        body = nonce + b"TIMEOUT"
        code = b"124"
    writer.write(nonce + b"BEGIN\n" + body + b"\n" + nonce + b"END:" + code[:1])
    await asyncio.sleep(0.01)
    writer.write(code[1:] + b"\r\n")
    writer.close()


async def vnc(reader, writer):
    read = reader.readexactly
    writer.write(b"RFB 003.008\n")
    assert await read(12) == b"RFB 003.008\n"
    writer.write(b"\1\1")
    assert await read(1) == b"\1"
    writer.write(bytes(4))
    await read(1)
    width = 3 if Path("resized").exists() else 2
    writer.write(struct.pack(">HH16xI", width, 2, 0))
    request = await read(38)
    assert request[20] == 2 and request[28:30] == b"\3\0"
    writer.write(struct.pack(">BBH", 0, 0, 2))
    for y in range(2):
        writer.write(struct.pack(">HHHHi", 0, y, width, 1, 0) + b"\0\0\xff\0" * width)
    writer.close()


async def main():
    print("boot log", flush=True)
    servers = [
        await asyncio.start_unix_server(cb, path=path + ".sock")
        for cb, path in [(serial, "diag"), (vnc, "vnc"), (qmp, "qmp")]
    ]
    await done.wait()
    for server in servers:
        server.close()


asyncio.run(main())
