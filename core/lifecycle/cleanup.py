# SPDX-License-Identifier: GPL-3.0-or-later
"""登记资源和清理尝试，把等待超时与资源实际退出分开。"""

from __future__ import annotations

import asyncio
import concurrent.futures
import inspect
import threading
import time
from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from typing import Any


@dataclass(slots=True)
class _Resource:
    name: str
    callback: Callable[[], Any]
    attempt: asyncio.Task[None] | None = None
    thread_result: concurrent.futures.Future[Any] | None = None
    completed: bool = False


class CleanupRegistry:
    """资源按登记逆序清理；已成功的不会重做，未退出的只等待同一次尝试。"""

    def __init__(self, spawn: Callable[[Coroutine[Any, Any, None]], asyncio.Task[None]]) -> None:
        self._spawn = spawn
        self._resources: dict[str, _Resource] = {}

    @property
    def completed(self) -> set[str]:
        return {resource.name for resource in self._resources.values() if resource.completed}

    @property
    def survivors(self) -> tuple[str, ...]:
        result: list[str] = []
        for resource in self._resources.values():
            if resource.attempt is not None and not resource.attempt.done():
                result.append(f"cleanup:{resource.name}")
            if resource.thread_result is not None and not resource.thread_result.done():
                result.append(f"thread:{resource.name}")
        return tuple(result)

    def register(self, name: str, callback: Callable[[], Any]) -> None:
        if not isinstance(name, str) or not name.strip():
            raise ValueError("清理资源必须有名称")
        if name in self._resources:
            raise ValueError(f"重复登记运行时资源：{name}")
        self._resources[name] = _Resource(name, callback)

    def owns_attempt(self, task: asyncio.Task[Any] | None) -> bool:
        return task is not None and any(task is value.attempt for value in self._resources.values())

    async def finish(self, *, deadline: float, action_timeout: float) -> list[Exception]:
        remaining = [resource for resource in reversed(self._resources.values()) if not resource.completed]
        failures: list[Exception] = []
        for i, resource in enumerate(remaining):
            try:
                available = deadline - time.monotonic()
                if available <= 0:
                    raise TimeoutError("总关闭预算耗尽")
                task = self._attempt(resource)
                # 给后续资源留下时间；超时只停止等待，不取消仍握有资源的清理。
                budget = min(action_timeout, available / (len(remaining) - i))
                done, _ = await asyncio.wait({task}, timeout=budget)
                if not done:
                    raise TimeoutError(f"清理资源超时：{resource.name}")
                if task.cancelled():
                    raise RuntimeError(f"资源自行取消清理：{resource.name}")
                task.result()
            except Exception as exc:
                failures.append(exc)
            else:
                resource.completed = True
        return failures

    def _attempt(self, resource: _Resource) -> asyncio.Task[None]:
        task = resource.attempt
        if task is None or task.cancelled() or (task.done() and task.exception() is not None):
            task = self._spawn(self._invoke(resource))
            resource.attempt = task
            # 清理可能在关闭调用者离开后失败，读取异常但不丢掉失败的尝试。
            task.add_done_callback(self._observe_attempt)
        return task

    async def _invoke(self, resource: _Resource) -> None:
        # 即使用 eager task factory，也须先登记尝试，再执行可重入的回调。
        await asyncio.sleep(0)
        if inspect.iscoroutinefunction(resource.callback):
            result = resource.callback()
        else:
            future = resource.thread_result
            if future is None:
                future = self._start_thread(resource)
            try:
                result = await asyncio.shield(asyncio.wrap_future(future))
            except asyncio.CancelledError:
                # 若仅外层任务被取消，仍保留线程结果供下一轮接续，不开启第二个线程。
                if future.cancelled() or (future.done() and future.exception() is not None):
                    resource.thread_result = None
                raise
            except Exception:
                resource.thread_result = None
                raise
            else:
                resource.thread_result = None
        if inspect.isawaitable(result):
            await result

    @staticmethod
    def _start_thread(resource: _Resource) -> concurrent.futures.Future[Any]:
        future: concurrent.futures.Future[Any] = concurrent.futures.Future()

        def invoke() -> None:
            try:
                future.set_result(resource.callback())
            except BaseException as exc:
                future.set_exception(exc)

        thread = threading.Thread(target=invoke, name=f"nikke-cleanup-{resource.name}", daemon=True)
        thread.start()
        # 启动失败的线程从未接管清理，不能记为尚在运行。
        resource.thread_result = future
        return future

    @staticmethod
    def _observe_attempt(task: asyncio.Task[None]) -> None:
        if not task.cancelled():
            task.exception()
