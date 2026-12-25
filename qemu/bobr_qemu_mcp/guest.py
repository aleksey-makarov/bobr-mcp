"""Adapted from bobr-recipes/tools/bobr-agent-exec-guest.py (26b30ac)."""

import asyncio
import base64
import secrets
from dataclasses import dataclass
from pathlib import Path


@dataclass
class Result:
    kind: str
    code: int | None
    output: str


def wrapper(nonce: str, command: str, timeout: int) -> bytes:
    # Bash 5.1+ can wait for either child directly. Killing a subshell
    # waiting on sleep instead would leave the timer running.
    b64 = base64.b64encode(command.encode()).decode()
    watchdog = (
        'sleep "$2" & W=$!; setsid bash "$1" & P=$!; '
        'wait -n -p D "$P" "$W" 2>/dev/null; S=$?; '
        'if test "$D" = "$W"; then '
        'kill -TERM -- "-$P" 2>/dev/null || true; '
        'sleep 2; kill -KILL -- "-$P" 2>/dev/null || true; '
        'wait "$P" 2>/dev/null; printf "%sTIMEOUT" "$3"; exit 124; fi; '
        'kill "$W" 2>/dev/null; wait "$W" 2>/dev/null; exit "$S"'
    )
    line = (
        f"M={nonce}; stty -echo 2>/dev/null; export PS1=''; "
        f'printf "\\n%sBEGIN\\n" "$M"; '
        'C="/tmp/bobr-agent-exec-guest-$M.command"; umask 077; '
        f"if printf '%s' '{b64}' | base64 -d > \"$C\"; then "
        f'bash -c \'{watchdog}\' bash "$C" {timeout} "$M"; S=$?; '
        'else printf "%sPREP_ERROR" "$M"; S=125; fi; rm -f "$C"; '
        'printf "\\n%sEND:%s\\n" "$M" "$S"\n'
    )
    if len(line) > 4095:
        raise ValueError("command exceeds serial line limit")
    return line.encode()


async def receive(reader: asyncio.StreamReader, nonce: str) -> Result:
    await reader.readuntil(f"{nonce}BEGIN".encode())
    newline = await reader.readuntil(b"\n")
    if newline not in (b"\n", b"\r\n"):
        raise ValueError("invalid guest header")
    end = f"{nonce}END:".encode()
    body = (await reader.readuntil(end))[: -len(end)]
    status = (await reader.readuntil(b"\n"))[:-1].removesuffix(b"\r")
    if not (len(status) <= 3 and status.isdigit() and int(status) <= 255):
        raise ValueError("invalid guest exit status")
    # Remove just the framing newline, not whitespace from command output.
    body = body.removesuffix(newline)
    if body.endswith(f"{nonce}PREP_ERROR".encode()):
        return Result("preparation_error", None, "could not write guest command")
    marker = f"{nonce}TIMEOUT".encode()
    kind = "timeout" if body.endswith(marker) else "completed"
    return Result(
        kind, int(status), body.removesuffix(marker).decode("utf-8", "replace")
    )


async def run(path: Path, command: str, timeout: int) -> Result:
    nonce = secrets.token_hex(8)
    line = wrapper(nonce, command, timeout)
    try:
        async with asyncio.timeout(timeout + 7):
            reader, writer = await asyncio.open_unix_connection(path, limit=4 << 20)
            try:
                writer.write(b"\x03")
                await asyncio.sleep(0.1)
                writer.write(line)
                await writer.drain()
                return await receive(reader, nonce)
            finally:
                writer.close()
    except (OSError, EOFError, ValueError, asyncio.LimitOverrunError) as exc:
        return Result("transport_error", None, str(exc) or "no complete response")
