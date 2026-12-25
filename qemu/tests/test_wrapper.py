"""Run the actual guest shell wrapper, not the fake serial server."""

import asyncio
import os
import secrets
import shutil
import subprocess

import pytest

from bobr_qemu_mcp import guest


async def run_shell(tmp_path, command, *, setup="", timeout=6):
    nonce = secrets.token_hex(8)
    # Keep guest scratch files in the test directory.
    line = guest.wrapper(nonce, command, timeout).replace(b'"/tmp/', b'"./')
    proc = subprocess.run(
        ["bash", "-c", setup + "\n" + line.decode()],
        cwd=tmp_path,
        capture_output=True,
        check=True,
        timeout=timeout + 5,
    )
    assert not list(tmp_path.glob("bobr-agent-exec-guest-*"))
    reader = asyncio.StreamReader()
    reader.feed_data(proc.stdout)
    reader.feed_eof()
    return await guest.receive(reader, nonce)


@pytest.mark.parametrize("partial", ["", "touch executed; exit 23"])
async def test_failed_decode(tmp_path, partial):
    result = await run_shell(
        tmp_path, "exit 42", setup=f"base64() {{ printf '%s' '{partial}'; return 1; }}"
    )
    assert not (tmp_path / "executed").exists()
    assert result.kind == "preparation_error" and result.code is None


@pytest.mark.parametrize("code", [124, 255])
async def test_timer_reaped(tmp_path, code):
    # Publish the PID before exec so the command can synchronize with the
    # timer. Redirect its streams so even a leaked sleep can't delay EOF.
    shim = tmp_path / "sleep"
    shim.write_text(
        f"#!{shutil.which('bash')}\n"
        'echo "$$" > timer\n'
        f'exec {shutil.which("sleep")} "$@" >/dev/null 2>&1\n'
    )
    shim.chmod(0o755)
    setup = 'export PATH="$PWD:$PATH"'
    result = await run_shell(
        tmp_path, f"while ! test -s timer; do :; done; exit {code}", setup=setup
    )
    assert result == guest.Result("completed", code, "")
    pid = int((tmp_path / "timer").read_text())
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)


async def test_short_write(tmp_path):
    result = await run_shell(
        tmp_path, "touch executed; exit 42\n#" + "x" * 1500, setup="ulimit -f 1"
    )
    assert not (tmp_path / "executed").exists()
    assert result.kind == "preparation_error" and result.code is None


async def test_normal_exit(tmp_path):
    result = await run_shell(tmp_path, "printf hello; exit 125")
    assert result == guest.Result("completed", 125, "hello")


async def test_watchdog_timeout(tmp_path):
    result = await run_shell(tmp_path, "trap '' TERM; exec sleep 10", timeout=1)
    assert result.kind == "timeout" and result.code == 124
