# SPDX-License-Identifier: GPL-3.0-or-later
"""用本地可控任务验证关闭轮次和资源退出的所有权。"""

from __future__ import annotations

import asyncio
import threading

import pytest

from astrbot_plugin_nikke.core.lifecycle.coordinator import RuntimeCoordinator


@pytest.mark.asyncio
async def test_concurrent_close_waiters_share_the_first_failure():
    runtime = RuntimeCoordinator(close_budget_seconds=0.25)
    running = asyncio.Event()
    release = asyncio.Event()
    calls = []

    async def cleanup():
        calls.append("cleanup")
        running.set()
        await release.wait()
        if len(calls) == 1:
            raise RuntimeError("第一次明确失败")

    runtime.register_cleanup("resource", cleanup)
    a = asyncio.create_task(runtime.close())
    await running.wait()
    b = asyncio.create_task(runtime.close())
    await asyncio.sleep(0)
    release.set()
    errors = await asyncio.gather(a, b, return_exceptions=True)
    assert [str(error) for error in errors] == ["第一次明确失败"] * 2
    assert calls == ["cleanup"]
    assert not runtime.closed

    await runtime.close()
    assert calls == ["cleanup"] * 2
    assert runtime.closed


@pytest.mark.asyncio
async def test_retry_waits_for_managed_finalizer_without_second_cancel():
    runtime = RuntimeCoordinator(close_budget_seconds=0.2, task_timeout_seconds=0.02)
    running = asyncio.Event()
    releasing = asyncio.Event()
    release = asyncio.Event()
    done = []

    async def worker():
        try:
            running.set()
            await asyncio.Event().wait()
        finally:
            releasing.set()
            await release.wait()
            done.append("释放完毕")

    task = runtime.create_task(worker())
    assert task is not None
    await running.wait()
    try:
        with pytest.raises(TimeoutError):
            await runtime.close()
        await releasing.wait()
        with pytest.raises(TimeoutError):
            await runtime.close()
        assert not task.done()
        assert not runtime.closed
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)
        await runtime.close()
    assert done == ["释放完毕"]
    assert not runtime.survivors


@pytest.mark.asyncio
async def test_timeout_observes_original_async_cleanup_until_it_finishes():
    runtime = RuntimeCoordinator(close_budget_seconds=0.2, cleanup_timeout_seconds=0.03)
    release = asyncio.Event()
    calls = []

    async def cleanup():
        calls.append("开始")
        await release.wait()
        calls.append("完成")

    runtime.register_cleanup("async_resource", cleanup)
    try:
        with pytest.raises(TimeoutError):
            await runtime.close()
        await asyncio.sleep(0)
        assert runtime.survivors == ("cleanup:async_resource",)
        assert not runtime.closed
    finally:
        release.set()
        await runtime.close()
    assert calls == ["开始", "完成"]
    assert runtime.closed


@pytest.mark.asyncio
async def test_failed_initialization_unwind_does_not_wait_for_external_close():
    runtime = RuntimeCoordinator(close_budget_seconds=0.2, task_timeout_seconds=0.02)
    running = asyncio.Event()
    cleaned = []

    async def startup():
        try:
            running.set()
            await asyncio.Event().wait()
        finally:
            raise RuntimeError("初始化中断后的真实错误")

    async def cleanup():
        cleaned.append("关闭")

    runtime.register_cleanup("resource", cleanup)
    task = runtime.start(startup, lambda: asyncio.sleep(0))
    await running.wait()
    try:
        await runtime.close()
    finally:
        with pytest.raises(RuntimeError, match="初始化中断后的真实错误"):
            await task
    assert cleaned == ["关闭"]
    assert runtime.closed
    assert runtime.state == "FAILED"


@pytest.mark.asyncio
async def test_thread_spawn_error_does_not_leave_phantom_survivor(monkeypatch):
    runtime = RuntimeCoordinator()
    cleaned = []
    original = threading.Thread.start

    def unavailable(thread):
        if thread.name == "nikke-cleanup-resource":
            raise RuntimeError("测试线程无法启动")
        return original(thread)

    runtime.register_cleanup("resource", lambda: cleaned.append("关闭"))
    with monkeypatch.context() as patch:
        patch.setattr(threading.Thread, "start", unavailable)
        with pytest.raises(RuntimeError, match="测试线程无法启动"):
            await runtime.close()
        assert not runtime.survivors
        assert not runtime.closed

    await runtime.close()
    assert cleaned == ["关闭"]


@pytest.mark.asyncio
async def test_cancelled_waiter_does_not_leave_the_remaining_resources_open():
    runtime = RuntimeCoordinator(close_budget_seconds=1)
    first_entered = asyncio.Event()
    finish_first = asyncio.Event()
    final_closed = asyncio.Event()

    async def first():
        first_entered.set()
        await finish_first.wait()

    async def final():
        final_closed.set()

    runtime.register_cleanup("final", final)
    runtime.register_cleanup("first", first)
    close = asyncio.create_task(runtime.close())
    await first_entered.wait()
    close.cancel()
    with pytest.raises(asyncio.CancelledError):
        await close

    try:
        finish_first.set()
        # 不发起第二次 close，已经开始的关闭轮次应自行完成。
        await asyncio.wait_for(final_closed.wait(), timeout=0.25)
    finally:
        await runtime.close()

    assert runtime.closed
    assert not runtime.survivors


@pytest.mark.asyncio
async def test_close_fences_new_work_before_first_wait():
    runtime = RuntimeCoordinator()
    release = asyncio.Event()

    async def cleanup():
        await release.wait()

    runtime.register_cleanup("open", cleanup)
    closing = asyncio.create_task(runtime.close())
    await asyncio.sleep(0)
    coro = asyncio.sleep(0)
    task = runtime.create_task(coro)
    try:
        assert task is None
        assert coro.cr_frame is None
    finally:
        release.set()
        await closing
        if task is not None:
            await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("eager_factory", [False, True])
async def test_cleanup_cannot_join_the_same_round_that_waits_for_it(eager_factory):
    runtime = RuntimeCoordinator(close_budget_seconds=0.25, cleanup_timeout_seconds=0.05)
    closed_independent = []

    async def reentrant():
        await runtime.close()

    runtime.register_cleanup("independent", lambda: closed_independent.append("关闭"))
    runtime.register_cleanup("reentrant", reentrant)
    loop = asyncio.get_running_loop()
    original_factory = loop.get_task_factory()
    if eager_factory:
        loop.set_task_factory(asyncio.eager_task_factory)
    try:
        with pytest.raises(RuntimeError, match="不能等待正在回收它的关闭轮次"):
            await runtime.close()
    finally:
        loop.set_task_factory(original_factory)

    assert closed_independent == ["关闭"]
    assert not runtime.survivors
    assert not runtime.closed


@pytest.mark.asyncio
async def test_tracked_task_cannot_mark_its_coordinator_closed_while_still_running():
    runtime = RuntimeCoordinator()
    yielded = asyncio.Event()
    result = []

    async def active():
        try:
            await runtime.close()
        except RuntimeError as error:
            result.append(str(error))
        yielded.set()
        await asyncio.Event().wait()

    task = runtime.create_task(active())
    assert task is not None
    await yielded.wait()
    try:
        assert not runtime.closed
        assert len(result) == 1
        assert "自身任务" in result[0]
    finally:
        if not runtime.closed:
            await runtime.close()
        else:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_start_and_other_queued_work_do_not_enter_after_immediate_close():
    runtime = RuntimeCoordinator()
    events = []

    async def enter(name):
        events.append(name)

    running = runtime.start(lambda: enter("初始化"), lambda: enter("调度"))
    work = runtime.create_task(enter("后台工作"))
    assert work is not None
    await runtime.close()

    assert events == []
    assert running.cancelled() and work.cancelled()
    assert not runtime.survivors
    assert runtime.closed
