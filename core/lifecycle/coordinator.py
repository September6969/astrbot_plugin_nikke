# SPDX-License-Identifier: GPL-3.0-or-later
"""统一拥有后台工作和有界关闭轮次，不让等待者控制资源的寿命。"""

from __future__ import annotations

import asyncio
import inspect
import logging
import math
import time
from collections.abc import Awaitable, Callable, Coroutine
from contextvars import copy_context
from enum import Enum, auto
from typing import Any, ParamSpec, TypeVar, cast

from .cleanup import CleanupRegistry

logger = logging.getLogger(__name__)
_P = ParamSpec("_P")
_T = TypeVar("_T")


class _Phase(Enum):
    NEW = auto()
    STARTING = auto()
    RUNNING = auto()
    STOPPED = auto()
    STOP_ACCEPTING_NEW_WORK = auto()
    CLOSING_TASKS = auto()
    CLEANING_RESOURCES = auto()
    DEGRADED = auto()
    CLOSED = auto()
    FAILED = auto()
    FAILED_CLOSED = auto()


_CLOSED_PHASES = {_Phase.CLOSED, _Phase.FAILED_CLOSED}
_CLOSING_PHASES = _CLOSED_PHASES | {
    _Phase.STOP_ACCEPTING_NEW_WORK,
    _Phase.CLOSING_TASKS,
    _Phase.CLEANING_RESOURCES,
    _Phase.DEGRADED,
    _Phase.FAILED,
}


class RuntimeCoordinator:
    """插件实例级任务工厂与生命周期协调器。"""

    def __init__(
        self,
        *,
        task_factory: Callable[[Awaitable[Any]], asyncio.Task[Any]] | None = None,
        task_error_handler: Callable[[str, BaseException], None] | None = None,
        close_budget_seconds: float = 10.0,
        task_timeout_seconds: float = 2.0,
        cleanup_timeout_seconds: float = 2.0,
    ) -> None:
        for value in (close_budget_seconds, task_timeout_seconds, cleanup_timeout_seconds):
            if not math.isfinite(value) or value <= 0:
                raise ValueError("关闭预算必须是有限正数")
        self.close_budget_seconds = close_budget_seconds
        self.task_timeout_seconds = task_timeout_seconds
        self.cleanup_timeout_seconds = cleanup_timeout_seconds
        self._task_factory = task_factory or self._default_task_factory
        self._task_error_handler = task_error_handler or self._log_task_error
        self._tasks: set[asyncio.Task[Any]] = set()
        self._cancel_requested: set[asyncio.Task[Any]] = set()
        self._blocking_work: dict[asyncio.Future[Any], str] = {}
        self._cleanup = CleanupRegistry(self._default_task_factory)
        self._phase = _Phase.NEW
        self._startup_failed = False
        self._start_task: asyncio.Task[Any] | None = None
        self._shutdown_task: asyncio.Task[None] | None = None

    @property
    def survivors(self) -> tuple[str, ...]:
        """仍在运行的任务和清理者不能被超时冒充为已经终止。"""
        work = (f"task:{id(task)}" for task in self._tasks if not task.done())
        workers = (f"blocking:{name}" for future, name in self._blocking_work.items() if not future.done())
        return tuple(sorted((*work, *workers, *self._cleanup.survivors)))

    @property
    def closing(self) -> bool:
        return self._phase in _CLOSING_PHASES

    @property
    def closed(self) -> bool:
        return self._phase in _CLOSED_PHASES

    @property
    def state(self) -> str:
        # 初始化即使失败，清理也可以全部完成；兼容旧公开状态。
        return "FAILED" if self._phase is _Phase.FAILED_CLOSED else self._phase.name

    @property
    def active_task_count(self) -> int:
        return sum(not task.done() for task in self._tasks)

    @property
    def _completed_cleanup(self) -> set[str]:
        return self._cleanup.completed

    def register_cleanup(self, name: str, callback: Callable[[], Any]) -> None:
        """按资源创建/依赖顺序登记清理；close 以逆序执行。"""
        if self._phase is not _Phase.NEW:
            raise RuntimeError("运行时启动后不能再登记清理资源")
        self._cleanup.register(name, callback)

    def create_task(self, awaitable: Awaitable[Any]) -> asyncio.Task[Any] | None:
        """创建并登记所有插件级后台任务。"""
        if not inspect.isawaitable(awaitable):
            raise TypeError("RuntimeCoordinator 只接受 awaitable")
        if self.closing:
            self._close_awaitable(awaitable)
            return None
        try:
            task = self._task_factory(awaitable)
        except BaseException:
            self._close_awaitable(awaitable)
            raise
        self._tasks.add(task)
        task.add_done_callback(self._on_task_done)
        return task

    async def run_blocking(
        self, name: str, callback: Callable[_P, _T], /, *args: _P.args, **kwargs: _P.kwargs,
    ) -> _T:
        """为同步工作保留真实执行结果，取消等待者不等于终止线程。"""
        if self.closing:
            raise RuntimeError("运行时已关闭新工作入口")
        context = copy_context()

        def invoke() -> _T:
            # 已提交但还在执行器队列中的工作，不在停机后开始读写。
            if self.closing:
                raise RuntimeError("运行时已关闭新工作入口")
            return context.run(callback, *args, **kwargs)

        future = asyncio.get_running_loop().run_in_executor(None, invoke)
        self._blocking_work[future] = name
        future.add_done_callback(self._on_blocking_done)
        return await asyncio.shield(future)

    def _on_blocking_done(self, future: asyncio.Future[Any]) -> None:
        self._blocking_work.pop(future, None)
        # 等待者可能已经取消；读出迟到异常，避免遗留未观察的 Future。
        if not future.cancelled():
            future.exception()

    def start(
        self,
        initialize: Callable[[], Awaitable[Any]],
        scheduler: Callable[[], Awaitable[Any]],
    ) -> asyncio.Task[Any]:
        """只启动一次初始化和 scheduler；重复调用返回同一个任务。"""
        if self._start_task is not None:
            return self._start_task
        if self.closing:
            raise RuntimeError("已关闭的运行时不能重新启动")
        if self._phase is _Phase.STARTING:
            raise RuntimeError("运行时正在创建启动任务")
        self._phase = _Phase.STARTING
        try:
            task = self.create_task(self._run_startup(initialize, scheduler))
        except BaseException:
            if self._phase is _Phase.STARTING:
                self._phase = _Phase.NEW
            raise
        if task is None:
            raise RuntimeError("运行时启动任务未能登记")
        self._start_task = task
        return task

    async def _run_startup(
        self,
        initialize: Callable[[], Awaitable[Any]],
        scheduler: Callable[[], Awaitable[Any]],
    ) -> None:
        try:
            await initialize()
            if self.closing:
                return
            self._phase = _Phase.RUNNING
            await scheduler()
        except asyncio.CancelledError:
            raise
        except Exception:
            self._startup_failed = True
            if self.closed:
                self._phase = _Phase.FAILED_CLOSED
            elif not self._shutdown_in_progress():
                try:
                    # 启动失败主动回收时，关闭轮次不能反过来等待启动任务退出。
                    await self._join_shutdown(exempt=asyncio.current_task())
                except Exception as cleanup_error:
                    self._task_error_handler("startup cleanup", cleanup_error)
            # 外部关闭正在取消启动时，直接交回原始失败，避免启动和关闭互等。
            raise
        else:
            if not self.closing:
                self._phase = _Phase.STOPPED

    def _shutdown_in_progress(self) -> bool:
        return self._shutdown_task is not None and not self._shutdown_task.done()

    async def close(self) -> None:
        """并发调用共享有总预算的关闭轮次；等待者被取消也不会中断回收。"""
        if self.closed:
            return
        caller = asyncio.current_task()
        if caller is not None and (
            caller in self._tasks
            or self._cleanup.owns_attempt(caller)
            or caller is self._shutdown_task
        ):
            raise RuntimeError("运行时自身任务不能等待正在回收它的关闭轮次")
        await self._join_shutdown(exempt=None)

    async def _join_shutdown(self, *, exempt: asyncio.Task[Any] | None) -> None:
        if self.closed:
            return
        task = self._shutdown_task
        if task is None or task.done():
            self._phase = _Phase.STOP_ACCEPTING_NEW_WORK
            deadline = time.monotonic() + self.close_budget_seconds
            active = self._request_task_cancellation(exempt=exempt)
            task = self._default_task_factory(self._shutdown(deadline, active=active))
            self._shutdown_task = task
            task.add_done_callback(self._observe_shutdown)
        await asyncio.shield(task)

    async def _shutdown(self, deadline: float, *, active: set[asyncio.Task[Any]]) -> None:
        try:
            self._phase = _Phase.CLOSING_TASKS
            failures = await self._wait_for_tasks(active, deadline)
            self._phase = _Phase.CLEANING_RESOURCES
            failures.extend(await self._cleanup.finish(deadline=deadline, action_timeout=self.cleanup_timeout_seconds))
            if failures:
                raise failures[0]
        except BaseException:
            self._phase = _Phase.FAILED if self._startup_failed else _Phase.DEGRADED
            raise
        else:
            self._phase = _Phase.FAILED_CLOSED if self._startup_failed else _Phase.CLOSED

    def _request_task_cancellation(self, *, exempt: asyncio.Task[Any] | None) -> set[asyncio.Task[Any]]:
        active = {task for task in self._tasks if task is not exempt and not task.done()}
        for task in active.difference(self._cancel_requested):
            self._cancel_requested.add(task)
            # 让已排队但尚未进入的任务停在门外；不打断已经在释放的任务。
            if not task.cancelling():
                task.cancel()
        return active

    async def _wait_for_tasks(self, active: set[asyncio.Task[Any]], deadline: float) -> list[Exception]:
        workers = {future for future in self._blocking_work if not future.done()}
        owned: set[asyncio.Future[Any]] = {*active, *workers}
        if not owned:
            return []
        budget = min(self.task_timeout_seconds, max(0.0, (deadline - time.monotonic()) / 2))
        _, pending = await asyncio.wait(owned, timeout=budget)
        failures: list[Exception] = []
        if active.intersection(pending):
            failures.append(TimeoutError("后台任务取消后仍未退出"))
        if workers.intersection(pending):
            failures.append(TimeoutError("后台阻塞工作仍未退出"))
        return failures

    @staticmethod
    def _observe_shutdown(task: asyncio.Task[None]) -> None:
        if not task.cancelled():
            task.exception()

    def _on_task_done(self, task: asyncio.Task[Any]) -> None:
        self._tasks.discard(task)
        self._cancel_requested.discard(task)
        if task.cancelled():
            if task is self._start_task and not self.closing:
                self._phase = _Phase.STOPPED
            return
        error = task.exception()
        if error is not None:
            self._task_error_handler("background task", error)

    @staticmethod
    def _default_task_factory(awaitable: Awaitable[Any]) -> asyncio.Task[Any]:
        return asyncio.create_task(cast(Coroutine[Any, Any, Any], awaitable))

    @staticmethod
    def _close_awaitable(awaitable: Awaitable[Any]) -> None:
        close = getattr(awaitable, "close", None)
        if callable(close):
            close()

    @staticmethod
    def _log_task_error(name: str, error: BaseException) -> None:
        logger.warning("后台任务 %s 失败：%s", name, type(error).__name__)
