import asyncio
from dataclasses import replace

import pytest

from bobr_qemu_mcp.machines import Registry


@pytest.mark.parametrize("mode", ["crash", "broken", "hang", "bad_exit", "normal"])
async def test_exit(config, settings, mode):
    (config.parent / "kernel").write_text(mode)
    registry = Registry(replace(settings, log_bytes=5))
    async with asyncio.timeout(12):
        vm = registry.get((await registry.create(config))["vm_id"])
        await vm.ready_or_done.wait()
        if mode in ("broken", "crash"):
            assert vm.state == "failed"
            if mode == "crash":
                assert vm.proc.returncode == 42
            else:
                assert "QMP startup" in vm.reason
        else:
            assert vm.state == "ready"
            assert vm.console.read(0, 2) == {
                "text": " lo"[:2],
                "truncated": True,
                "next_offset": 6,
            }
            assert vm.console.read(6, 5)["text"] == "og\n"
            await asyncio.gather(vm.stop(), vm.stop())
            if mode == "bad_exit":
                assert vm.state == "failed" and vm.proc.returncode == 17
            elif mode == "hang":
                assert vm.reason == "KILL" and vm.proc.returncode == -9
            else:
                assert vm.reason == "system_powerdown" and vm.state == "stopped"
        assert not vm.directory.exists()
        await registry.close()


async def test_partial_start(config, settings):
    registry = Registry(replace(settings, qemu="/nonexistent/qemu"))
    with pytest.raises(FileNotFoundError):
        await registry.create(config)
    assert not list(settings.runtime.iterdir())
    assert not registry.machines


@pytest.mark.parametrize("limit", [{"max_vms": 1}, {"vcpus": 3}, {"memory_mib": 3000}])
async def test_budget(config, settings, limit):
    registry = Registry(replace(settings, **limit))
    try:
        results = await asyncio.gather(
            registry.create(config), registry.create(config), return_exceptions=True
        )
        assert sum(isinstance(r, ValueError) for r in results) == 1
        assert len(registry.machines) == 1
    finally:
        await registry.close()


async def test_reaper(config, settings):
    registry = Registry(replace(settings, idle=1, retention=1))
    task = asyncio.create_task(registry.reap())
    try:
        async with asyncio.timeout(9):
            vm = registry.get((await registry.create(config))["vm_id"])
            await vm.ready_or_done.wait()
            assert (await vm.command("slow", 5)).output == "slow"
            await vm.done.wait()
            assert vm.state == "stopped"
            while registry.machines:
                await asyncio.sleep(0.1)
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await registry.close()


async def test_cleanup_failure_releases_budget(config, settings, monkeypatch):
    registry = Registry(replace(settings, max_vms=1))
    vm = registry.get((await registry.create(config))["vm_id"])
    await asyncio.wait_for(vm.ready_or_done.wait(), 5)
    assert vm.state == "ready"

    def fail():
        raise OSError("cleanup denied")

    with monkeypatch.context() as patch:
        patch.setattr(vm.tmp, "cleanup", fail)
        await asyncio.wait_for(vm.stop(), 3)
    assert vm.proc.returncode == 0
    assert vm.done.is_set() and vm.state == "failed"
    assert "cleanup denied" in vm.reason
    vm.tmp.cleanup()
    await registry.create(config)
    await asyncio.wait_for(registry.close(), 5)
