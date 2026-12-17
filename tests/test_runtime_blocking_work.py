# SPDX-License-Identifier: GPL-3.0-or-later
"""真实默认执行器中受控阻塞工作，和 AstrBot 预热入口的关闭合同。"""

from __future__ import annotations

import asyncio
import threading
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from astrbot_plugin_nikke.adapters.astrbot.runtime import AstrBotRuntimeAdapter
from astrbot_plugin_nikke.core.lifecycle.coordinator import RuntimeCoordinator


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["extension_pack", "l2d_index", "l2d_file_tree"])
async def test_close_tracks_real_startup_worker_until_its_write_has_finished(tmp_path, stage):
    coordinator = RuntimeCoordinator(close_budget_seconds=0.2, task_timeout_seconds=0.03)
    loop = asyncio.get_running_loop()
    start = asyncio.Event()
    finished = asyncio.Event()
    release = threading.Event()
    marker = tmp_path / "worker-finished"
    calls = []

    def blocked(*_args, **_kwargs):
        calls.append(stage)
        loop.call_soon_threadsafe(start.set)
        try:
            if release.wait(2):
                marker.write_text(stage, encoding="utf-8")
        finally:
            loop.call_soon_threadsafe(finished.set)

    db = SimpleNamespace(
        get_l2d_index=blocked if stage == "l2d_index" else Mock(return_value={}),
        get_l2d_file_tree=blocked if stage == "l2d_file_tree" else Mock(return_value={}),
        note_official_directory=Mock(),
    )
    runtime = object.__new__(AstrBotRuntimeAdapter)
    runtime._pack_extension = blocked if stage == "extension_pack" else Mock()
    runtime._coordinator = coordinator
    runtime._on_directory_loaded = Mock()
    runtime._web_host = "127.0.0.1"
    runtime._web_port = 0
    runtime.scheduler = SimpleNamespace(run=AsyncMock())
    runtime._services = SimpleNamespace(
        asset_manager=SimpleNamespace(nikke_db=db),
        tower_application=SimpleNamespace(preload=AsyncMock()),
        web=SimpleNamespace(start=AsyncMock()),
        client=SimpleNamespace(get_directory=AsyncMock(return_value=[{"name": "synthetic"}])),
        character_application=SimpleNamespace(preload_stat_resources=AsyncMock()),
    )
    startup = runtime.start()
    try:
        await asyncio.wait_for(start.wait(), timeout=1)
        with pytest.raises(TimeoutError, match="阻塞工作"):
            await asyncio.wait_for(runtime.close(), timeout=0.7)
        assert coordinator.state == "DEGRADED"
        assert f"blocking:{stage}" in coordinator.survivors
        assert not coordinator.closed
        assert not marker.exists()

        release.set()
        await asyncio.wait_for(runtime.close(), timeout=0.7)
    finally:
        release.set()
        await asyncio.wait_for(finished.wait(), timeout=1)
        await asyncio.gather(startup, return_exceptions=True)
        if not coordinator.closed:
            await runtime.close()

    assert calls == [stage]
    assert marker.read_text(encoding="utf-8") == stage
    assert coordinator.closed and not coordinator.survivors
    assert not coordinator.active_task_count


@pytest.mark.asyncio
async def test_owned_worker_preserves_context_and_queued_work_does_not_start_after_close():
    coordinator = RuntimeCoordinator(close_budget_seconds=0.5, task_timeout_seconds=0.2)
    loop = asyncio.get_running_loop()
    release = threading.Event()
    start = asyncio.Event()
    called = []
    context = ContextVar("blocking-worker", default="无")
    context.set("原异步上下文")
    executor = ThreadPoolExecutor(max_workers=1)
    loop.set_default_executor(executor)

    def held(value, *, suffix):
        loop.call_soon_threadsafe(start.set)
        release.wait(2)
        called.append(f"{context.get()}:{value}{suffix}")

    def queued():
        called.append("不应在停机后启动")

    running = coordinator.create_task(coordinator.run_blocking("active", held, "参数", suffix="。"))
    assert running is not None
    pending = None
    try:
        await asyncio.wait_for(start.wait(), timeout=1)
        pending = coordinator.create_task(coordinator.run_blocking("queued", queued))
        assert pending is not None
        await asyncio.sleep(0)
        waiter = asyncio.create_task(coordinator.close())
        await asyncio.sleep(0)
        assert coordinator.closing
        release.set()
        await asyncio.wait_for(waiter, timeout=0.8)

        assert called == ["原异步上下文:参数。"]
        assert coordinator.closed and not coordinator.survivors
        with pytest.raises(RuntimeError, match="运行时已关闭"):
            await coordinator.run_blocking("forbidden", queued)
    finally:
        release.set()
        if pending is not None:
            await asyncio.gather(pending, return_exceptions=True)
        await asyncio.gather(running, return_exceptions=True)
        if not coordinator.closed:
            await coordinator.close()
        executor.shutdown()
