# SPDX-License-Identifier: GPL-3.0-or-later
"""单人突袭伤害估算：调用 NikkeHub 明确采用的 MIT 开源引擎。

上游：https://github.com/Jgaram/nikke-calc
固定基线：``67835ca3033a95482749ea2db35a8ee2a0856a92``（2026-11-02，MIT）。
NikkeHub 在 https://nikkehub.com/zh-tw/about 说明其单人突袭估伤使用该引擎的修正版。

本模块**不内置引擎代码或游戏数据**：运营者需把该 commit 的本地检出放到
``data/nikke/nikke-calc``（或配置 ``solo_raid_engine_path``），并提供角色名称映射
``data/nikke/solo-raid-engine-names.json``。缺失时明确返回“无法估伤”，绝不使用猜测公式。

进程树生命周期保障范围：
- Linux / POSIX：以 ``start_new_session=True`` 创建独立进程组 ``pgid=proc.pid``；无论直接父进程是否
  先退出（即使 ``returncode`` 已非 ``None``），回收阶段一律先对整组发送 ``SIGTERM``，轮询确认
  进程组清空并在超时后升级 ``SIGKILL``（注意：若子进程自行再次 ``setsid()`` 脱离进程组，POSIX
  无 root 权限或非 subreaper 下无法继续追踪该孙进程）。
- Windows：为每次调用创建带 ``JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`` 的 Win32 Job Object 并将
  直接子进程加入其中（除非子进程以 ``CREATE_BREAKAWAY_FROM_JOB`` 逃逸），清理阶段调用
  ``TerminateJobObject``、查询 ``JobObjectBasicProcessIdList`` 确认无残留 PID 后关闭句柄，并
  在 Job 不可用时回退 ``taskkill /F /T``。
"""

from __future__ import annotations

import asyncio
import contextlib
import ctypes
import json
import os
import signal
import subprocess
import sys
import time
import weakref
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

# 保留原有 engine 导入路径，协议与数据归属于各自模块。
from .assessment import GitEvidence, assemble_estimate, batch_timeout_result
from .contracts import (
    COMMIT_SHA,
    ENGINE_PAGE_URL,
    ENGINE_REPO,
    ENGINE_SOURCE_URL,
    LICENSE,
    PINNED_COMMIT,
    VERSION_TRUST_GIT_PINNED,
    VERSION_TRUST_MISMATCH_OR_DIRTY,
    VERSION_TRUST_SELF_REPORTED,
    VERSION_TRUST_UNVERIFIED,
    EngineEstimate,
    EngineTeamEstimate,
)
from .protocol import (
    ELEMENT_CODES as ELEMENT_CODES,
    EngineNameMappingError,
    build_request,
    decode_team_output,
    load_name_mapping,
    load_name_mapping_with_meta,
)

MAX_OUTPUT_BYTES = 256 * 1024
DEFAULT_BATCH_TIMEOUT = 180.0
DEFAULT_CLEANUP_TIMEOUT = 3.0
DEFAULT_PIPE_DRAIN_TIMEOUT = 0.25

_ENV_ALLOWLIST = (
    "PATH",
    "SYSTEMROOT",
    "WINDIR",
    "COMSPEC",
    "PATHEXT",
    "TEMP",
    "TMP",
    "TMPDIR",
    "HOME",
    "USERPROFILE",
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
    "SSL_CERT_FILE",
    "SSL_CERT_DIR",
)


class _OutputLimitExceeded(RuntimeError):
    """外部引擎流输出超过允许上限。"""


@dataclass(slots=True, eq=False)
class _ManagedProcess:
    proc: asyncio.subprocess.Process
    pid: int
    pgid: int
    job_handle: int | None = None
    cleaned: bool = False
    cleanup_failed: bool = False
    cleanup_error: str = ""
    cleanup_task: asyncio.Task[str] | None = None
    held_semaphore: asyncio.Semaphore | None = None


def _minimal_env() -> dict[str, str]:
    """只向外部引擎传递最小运行环境变量，剥离插件密钥与凭据。"""
    env = {
        key: value
        for key in _ENV_ALLOWLIST
        if (value := os.environ.get(key)) is not None
    }
    env.update(
        {
            "PYTHONUTF8": "1",
            "PYTHONIOENCODING": "utf-8",
            "PYTHONNOUSERSITE": "1",
        }
    )
    return env


def _win32_create_job_and_assign(pid: int) -> int | None:
    """Windows 下创建 KILL_ON_JOB_CLOSE Job Object 并绑定进程。"""
    if os.name != "nt" or pid <= 0:
        return None
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    class _IO_COUNTERS(ctypes.Structure):
        _fields_ = [(name, ctypes.c_uint64) for name in (
            "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
            "ReadTransferCount", "WriteTransferCount", "OtherTransferCount",
        )]

    class _JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_int64),
            ("PerJobUserTimeLimit", ctypes.c_int64),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]

    class _JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", _JOBOBJECT_BASIC_LIMIT_INFORMATION),
            ("IoInfo", _IO_COUNTERS),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    job = kernel32.CreateJobObjectW(None, None)
    if not job:
        return None
    info = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
    info.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if not kernel32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)):
        kernel32.CloseHandle(job)
        return None
    proc_handle = kernel32.OpenProcess(0x0100 | 0x0001 | 0x1000, False, pid)
    if not proc_handle:
        kernel32.CloseHandle(job)
        return None
    try:
        if not kernel32.AssignProcessToJobObject(job, proc_handle):
            kernel32.CloseHandle(job)
            return None
    finally:
        kernel32.CloseHandle(proc_handle)
    return int(job)


def _win32_job_pids(job_handle: int) -> list[int]:
    """查询 Windows Job Object 中仍在活跃的真实 PID 列表。"""
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    class _JOBOBJECT_BASIC_PROCESS_ID_LIST(ctypes.Structure):
        _fields_ = [
            ("NumberOfAssignedProcesses", wintypes.DWORD),
            ("NumberOfProcessIdsInList", wintypes.DWORD),
            ("ProcessIdList", ctypes.c_size_t * 256),
        ]

    buf = _JOBOBJECT_BASIC_PROCESS_ID_LIST()
    ret_len = wintypes.DWORD(0)
    ok = kernel32.QueryInformationJobObject(
        wintypes.HANDLE(job_handle),
        3,  # JobObjectBasicProcessIdList
        ctypes.byref(buf),
        ctypes.sizeof(buf),
        ctypes.byref(ret_len),
    )
    if not ok:
        return []
    count = min(int(buf.NumberOfProcessIdsInList), 256)
    return [int(buf.ProcessIdList[i]) for i in range(count) if int(buf.ProcessIdList[i]) > 0]


def _win32_pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    handle = kernel32.OpenProcess(0x1000, False, pid)
    if not handle:
        return False
    try:
        code = ctypes.c_uint32(0)
        if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
            return False
        return int(code.value) == 259  # STILL_ACTIVE
    finally:
        kernel32.CloseHandle(handle)


def _posix_pgid_has_live_processes(pgid: int) -> tuple[bool, bool, str]:
    """探测 POSIX 进程组是否仍有非僵尸/非死亡态进程；返回 (alive, permission_ok, err)。"""
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return False, True, ""
    except PermissionError as exc:
        return True, False, f"无权探测进程组 {pgid}（{type(exc).__name__}）"
    except OSError as exc:
        return True, False, f"进程组状态确认失败（{type(exc).__name__}）"

    proc_root = Path("/proc")
    if not proc_root.is_dir():
        return True, True, ""
    target = str(pgid)
    found_any_non_zombie = False
    try:
        for entry in proc_root.iterdir():
            if not entry.name.isdigit():
                continue
            try:
                raw = (entry / "stat").read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            rparen = raw.rfind(")")
            if rparen < 0:
                continue
            parts = raw[rparen + 2 :].split()
            if len(parts) < 3:
                continue
            state, pgrp = parts[0], parts[2]
            if pgrp == target and state not in {"Z", "X", "x"}:
                found_any_non_zombie = True
                break
    except OSError:
        return True, True, ""
    return found_any_non_zombie, True, ""


def _kill_managed_tree_sync(
    pid: int,
    pgid: int,
    job_handle: int | None,
    timeout: float,
) -> tuple[bool, str]:
    """独立于直接子进程 returncode 终止并验证整棵进程树已退出。"""
    deadline = time.monotonic() + max(0.2, timeout)
    if os.name == "nt":
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        err_msg = ""
        if job_handle is not None:
            try:
                if not kernel32.TerminateJobObject(wintypes.HANDLE(job_handle), 1):
                    err_msg = f"TerminateJobObject 失败（winerr={ctypes.get_last_error()}）"
                while time.monotonic() < deadline:
                    pids = _win32_job_pids(job_handle)
                    if not pids:
                        break
                    time.sleep(0.03)
                remaining = _win32_job_pids(job_handle)
                if remaining:
                    err_msg = f"进程树终止超时，仍有存活 PID: {remaining}"
            finally:
                kernel32.CloseHandle(wintypes.HANDLE(job_handle))
            if err_msg:
                return False, err_msg
            return True, ""

        try:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(pid)],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                env=_minimal_env(),
                timeout=max(0.5, timeout),
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            return False, f"taskkill 执行失败（{type(exc).__name__}）"
        while time.monotonic() < deadline and _win32_pid_alive(pid):
            time.sleep(0.03)
        if _win32_pid_alive(pid):
            return False, f"PID {pid} 在 taskkill 后仍存活"
        return True, ""

    # POSIX: 使用独立进程组 pgid 清理整棵进程树（先 SIGTERM，超时后 SIGKILL，并过滤容器中 PID 1 未回收的 Z 态僵尸）。
    target_pgid = pgid if pgid > 0 else pid
    if target_pgid <= 0:
        return True, ""
    alive, perm_ok, err = _posix_pgid_has_live_processes(target_pgid)
    if not perm_ok:
        return False, err
    if not alive:
        return True, ""

    sigterm_deadline = min(deadline, time.monotonic() + min(0.4, max(0.1, timeout * 0.25)))
    try:
        os.killpg(target_pgid, signal.SIGTERM)
    except ProcessLookupError:
        return True, ""
    except OSError as exc:
        return False, f"SIGTERM 发送失败（{type(exc).__name__}）"

    while time.monotonic() < sigterm_deadline:
        alive, perm_ok, err = _posix_pgid_has_live_processes(target_pgid)
        if not perm_ok:
            break
        if not alive:
            return True, ""
        time.sleep(0.025)

    try:
        os.killpg(target_pgid, signal.SIGKILL)
    except ProcessLookupError:
        return True, ""
    except OSError as exc:
        return False, f"SIGKILL 发送失败（{type(exc).__name__}）"

    while time.monotonic() < deadline:
        alive, perm_ok, err = _posix_pgid_has_live_processes(target_pgid)
        if not perm_ok:
            return False, err
        if not alive:
            return True, ""
        time.sleep(0.025)
    return False, f"进程组 {target_pgid} 在 {timeout:.2f}s 内未全部退出"


async def _wait_direct_exit(proc: asyncio.subprocess.Process) -> int:
    """在 Python 3.12 POSIX 派生进程继承管道时，不因未关闭的管道阻塞直属子进程退出判定。"""
    wait_task = asyncio.ensure_future(proc.wait())
    try:
        while not wait_task.done():
            if proc.returncode is not None:
                wait_task.cancel()
                await asyncio.gather(wait_task, return_exceptions=True)
                return int(proc.returncode)
            await asyncio.sleep(0.02)
        return int(await wait_task)
    except asyncio.CancelledError:
        if not wait_task.done():
            wait_task.cancel()
            await asyncio.gather(wait_task, return_exceptions=True)
        raise


async def _run_uninterruptible(coro_factory: Callable[[], Any]) -> Any:
    """屏蔽连续外部 CancelledError 直到清理动作完全结束，并在结束后再重新抛出取消异常。"""
    task = asyncio.ensure_future(coro_factory())
    cancelled = False
    while not task.done():
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            cancelled = True
    try:
        result = task.result()
    finally:
        if cancelled:
            raise asyncio.CancelledError
    return result


async def _read_stream_bounded(
    stream: asyncio.StreamReader | None,
    limit: int,
    stream_name: str,
    buffer: bytearray | None = None,
) -> bytes:
    """运行期间流式读取并强制限制字节上限，超限立刻中止读取；已读字节写入 buffer。"""
    if stream is None:
        return b""
    buf = buffer if buffer is not None else bytearray()
    total = 0
    while True:
        chunk = await stream.read(min(65536, limit + 1))
        if not chunk:
            break
        total += len(chunk)
        if total > limit:
            raise _OutputLimitExceeded(f"{stream_name} 超过 {limit} 字节上限")
        buf.extend(chunk)
    return bytes(buf)


def _inspect_git_repo(engine_path: Path) -> tuple[bool, str, bool | None, str]:
    """当目录为独立 Git 检出时，核验真实 commit 与干净状态。"""
    if not (engine_path / ".git").exists():
        return False, "", None, ""
    env = _minimal_env()
    try:
        head = subprocess.run(
            ["git", "-C", str(engine_path), "rev-parse", "HEAD"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            timeout=5.0,
            check=False,
        )
        status = subprocess.run(
            ["git", "-C", str(engine_path), "status", "--porcelain"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            timeout=5.0,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return True, "", None, f"无法核验 nikke-calc Git 版本（{type(exc).__name__}）"
    if head.returncode != 0 or status.returncode != 0:
        return True, "", None, "无法核验 nikke-calc Git 仓库状态"
    commit = head.stdout.strip().casefold()
    if not COMMIT_SHA.fullmatch(commit):
        return True, "", None, "nikke-calc Git HEAD 不是合法 40 位 SHA"
    dirty = bool(status.stdout.strip())
    return True, commit, dirty, ""


class SoloRaidDamageEngine:
    """以原生异步子进程调用外部引擎，并严格绑定信号量与进程树回收生命周期。"""

    def __init__(
        self,
        engine_path: str | Path,
        mapping: Mapping[str, str],
        *,
        python: str | None = None,
        timeout: float = 90.0,
        batch_timeout: float | None = None,
        cleanup_timeout: float = DEFAULT_CLEANUP_TIMEOUT,
        pipe_drain_timeout: float = DEFAULT_PIPE_DRAIN_TIMEOUT,
        concurrency: int = 2,
        mapping_error: str = "",
        mapping_commit: str = "",
        work_dir: str | Path | None = None,
        allow_unverified: bool = False,
        require_git: bool = False,
        _tree_killer: Callable[[int, int, int | None, float], tuple[bool, str]] | None = None,
    ) -> None:
        self.engine_path = Path(engine_path)
        self.mapping = dict(mapping)
        self.python = python or sys.executable
        self.timeout = float(timeout)
        self.batch_timeout = (
            float(batch_timeout)
            if batch_timeout is not None
            else min(DEFAULT_BATCH_TIMEOUT, max(self.timeout, self.timeout * 2.0))
        )
        self.cleanup_timeout = max(0.2, float(cleanup_timeout))
        self.pipe_drain_timeout = max(0.05, float(pipe_drain_timeout))
        self.concurrency = max(1, min(int(concurrency), 5))
        self.mapping_error = mapping_error
        self.mapping_commit = str(mapping_commit or "").strip().casefold()
        self.work_dir = Path(work_dir) if work_dir else self.engine_path.parent / ".nikke-calc-runs"
        self.allow_unverified = bool(allow_unverified)
        self.require_git = bool(require_git)
        self._tree_killer = _tree_killer or _kill_managed_tree_sync
        self._semaphores: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Semaphore] = (
            weakref.WeakKeyDictionary()
        )
        self._active_handles: set[_ManagedProcess] = set()
        self._leaked_handles: set[_ManagedProcess] = set()
        self._cleanup_failures: list[str] = []
        self._spawning = 0
        self._spawning_idle: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Event] = (
            weakref.WeakKeyDictionary()
        )
        self._closed = False

    def _semaphore(self) -> asyncio.Semaphore:
        loop = asyncio.get_running_loop()
        sem = self._semaphores.get(loop)
        if sem is None:
            sem = asyncio.Semaphore(self.concurrency)
            self._semaphores[loop] = sem
        return sem

    def _spawn_idle_event(self) -> asyncio.Event:
        loop = asyncio.get_running_loop()
        ev = self._spawning_idle.get(loop)
        if ev is None:
            ev = asyncio.Event()
            if self._spawning == 0:
                ev.set()
            self._spawning_idle[loop] = ev
        return ev

    @property
    def active_process_count(self) -> int:
        return sum(1 for item in self._active_handles if not item.cleaned)

    @property
    def leaked_process_count(self) -> int:
        return sum(1 for item in self._leaked_handles if not item.cleaned)

    @property
    def cleanup_failures(self) -> tuple[str, ...]:
        return tuple(self._cleanup_failures)

    async def _do_cleanup_managed(self, managed: _ManagedProcess) -> str:
        """执行一次真实进程树强杀与父进程回收；失败时保留句柄与并发槽占用以便后续追踪重杀。"""
        err_msg = ""
        try:
            ok, err = await asyncio.to_thread(
                self._tree_killer,
                managed.pid,
                managed.pgid,
                managed.job_handle,
                self.cleanup_timeout,
            )
            managed.job_handle = None
            if not ok:
                err_msg = err or f"PID {managed.pid} 进程树清理未确认成功"
            if managed.proc.returncode is None:
                with contextlib.suppress(ProcessLookupError, OSError):
                    managed.proc.kill()
            try:
                await asyncio.wait_for(_wait_direct_exit(managed.proc), timeout=1.0)
            except (asyncio.TimeoutError, OSError) as exc:
                extra = f"父进程回收失败（{type(exc).__name__}）"
                err_msg = f"{err_msg}; {extra}".strip("; ")
            transport = getattr(managed.proc, "_transport", None)
            if transport is not None:
                with contextlib.suppress(Exception):
                    transport.close()
        finally:
            managed.cleanup_task = None
            if not err_msg:
                managed.cleaned = True
                managed.cleanup_failed = False
                managed.cleanup_error = ""
                self._active_handles.discard(managed)
                self._leaked_handles.discard(managed)
                if managed.held_semaphore is not None:
                    managed.held_semaphore.release()
                    managed.held_semaphore = None
            else:
                managed.cleaned = False
                managed.cleanup_failed = True
                managed.cleanup_error = err_msg
                self._leaked_handles.add(managed)
                self._cleanup_failures.append(err_msg)
        return managed.cleanup_error

    async def _cleanup_managed(self, managed: _ManagedProcess) -> str:
        """真正并发幂等地回收进程树：aclose() 与 finally 并发进入时共享同一清理任务。"""
        if managed.cleaned:
            return managed.cleanup_error
        task = managed.cleanup_task
        if task is None:
            task = asyncio.ensure_future(self._do_cleanup_managed(managed))
            managed.cleanup_task = task
        cancelled = False
        while not task.done():
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                cancelled = True
        try:
            result = task.result()
        finally:
            if cancelled:
                raise asyncio.CancelledError
        return result

    async def aclose(self) -> None:
        """插件关闭或清理阶段先阻断新创建、等待在途 spawn 注册完成，再强杀全部活动进程树。"""
        self._closed = True
        if self._spawning > 0:
            ev = self._spawn_idle_event()
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(ev.wait(), timeout=self.cleanup_timeout)
        handles = list(self._active_handles)
        if handles:
            await asyncio.gather(
                *(self._cleanup_managed(item) for item in handles),
                return_exceptions=True,
            )

    @property
    def available(self) -> bool:
        return self.engine_path.is_dir() and (self.engine_path / "runner" / "sim.py").is_file() and bool(self.mapping)

    def reason(self) -> str:
        if self._closed:
            return "外部 nikke-calc 引擎已关闭"
        if not self.engine_path.is_dir():
            return f"未找到本地 nikke-calc 引擎目录：{self.engine_path}"
        if not (self.engine_path / "runner" / "sim.py").is_file():
            return "本地引擎缺少 runner/sim.py"
        if not self.mapping:
            return self.mapping_error or "缺少角色名称映射（data/nikke/solo-raid-engine-names.json）"
        return "引擎可用"

    def _request(self, team: Any, boss_element: str) -> dict[str, Any]:
        return build_request(team, boss_element, self.mapping)

    async def _run_team_subprocess(
        self,
        team: Any,
        boss_element: str,
        *,
        _semaphore: asyncio.Semaphore | None = None,
        _slot_claim: list[bool] | None = None,
    ) -> EngineTeamEstimate:
        """运行单队子进程；信号量在其外层持有直到整棵进程树与读取任务完全回收。"""
        index = int(getattr(team, "index", 0) or 0)
        if self._closed:
            return EngineTeamEstimate(index, None, "引擎已关闭")
        if len(getattr(team, "members", ())) != 5:
            return EngineTeamEstimate(index, None, "队伍不足五人，未调用引擎")
        if not getattr(team, "chain_ok", False):
            return EngineTeamEstimate(index, None, "爆裂链不完整，未调用引擎")
        try:
            request = self._request(team, boss_element)
        except EngineNameMappingError as exc:
            return EngineTeamEstimate(index, None, str(exc))

        env = _minimal_env()
        popen_kwargs: dict[str, Any] = {}
        if os.name == "nt":
            popen_kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
        else:
            popen_kwargs["start_new_session"] = True

        managed: _ManagedProcess | None = None
        stdout_task: asyncio.Task[bytes] | None = None
        stderr_task: asyncio.Task[bytes] | None = None
        wait_task: asyncio.Task[int] | None = None
        collector_task: asyncio.Task[Any] | None = None
        cleanup_err = ""
        early_error: str | None = None
        stdout_bytes = b""
        stderr_bytes = b""
        returncode = -1
        try:
            self._spawning += 1
            self._spawn_idle_event().clear()
            try:
                if self._closed:
                    early_error = "引擎已关闭"
                    return EngineTeamEstimate(index, None, early_error)
                proc = await asyncio.create_subprocess_exec(
                    self.python,
                    "-m",
                    "runner.sim",
                    "--request",
                    json.dumps(request, ensure_ascii=False),
                    "--json",
                    cwd=str(self.engine_path),
                    env=env,
                    stdin=asyncio.subprocess.DEVNULL,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    **popen_kwargs,
                )
                job = _win32_create_job_and_assign(proc.pid) if os.name == "nt" else None
                managed = _ManagedProcess(proc=proc, pid=proc.pid, pgid=proc.pid, job_handle=job)
                self._active_handles.add(managed)
            finally:
                self._spawning -= 1
                if self._spawning == 0:
                    self._spawn_idle_event().set()

            if self._closed:
                early_error = "引擎已关闭"
            else:
                stdout_buf = bytearray()
                stderr_buf = bytearray()
                stdout_task = asyncio.ensure_future(
                    _read_stream_bounded(proc.stdout, MAX_OUTPUT_BYTES, "stdout", stdout_buf)
                )
                stderr_task = asyncio.ensure_future(
                    _read_stream_bounded(proc.stderr, MAX_OUTPUT_BYTES, "stderr", stderr_buf)
                )
                wait_task = asyncio.ensure_future(_wait_direct_exit(proc))

                # 同时监听直接父进程退出与受限流读取，防止继承管道的后代进程阻塞等待。
                async def _collect_with_descendant_guard() -> tuple[bytes, bytes, int, bool]:
                    readers_done_before_kill = True
                    returncode_inner = await wait_task
                    pending_readers = [t for t in (stdout_task, stderr_task) if not t.done()]
                    if pending_readers:
                        _, still_open = await asyncio.wait(
                            pending_readers, timeout=self.pipe_drain_timeout
                        )
                        if still_open:
                            readers_done_before_kill = False
                            # 存在继承了 stdout/stderr 的残留派生进程：立即强杀进程树，再短等管道 EOF。
                            await _run_uninterruptible(lambda: self._cleanup_managed(managed))
                            _, still_stuck = await asyncio.wait(still_open, timeout=0.2)
                            for t in still_stuck:
                                t.cancel()
                            if still_stuck:
                                await asyncio.gather(*still_stuck, return_exceptions=True)
                    for t in (stdout_task, stderr_task):
                        if not t.done():
                            t.cancel()
                            await asyncio.gather(t, return_exceptions=True)
                    out_bytes = bytes(stdout_buf) if stdout_task.cancelled() else stdout_task.result()
                    err_bytes = bytes(stderr_buf) if stderr_task.cancelled() else stderr_task.result()
                    return out_bytes, err_bytes, returncode_inner, readers_done_before_kill

                # 若任一 reader 先于 proc.wait() 抛出异常（如输出超限），立刻感知而不是等到超时。
                async def _drive() -> tuple[bytes, bytes, int, bool]:
                    nonlocal collector_task
                    collector_task = asyncio.ensure_future(_collect_with_descendant_guard())
                    try:
                        done, _ = await asyncio.wait(
                            [collector_task, stdout_task, stderr_task],
                            return_when=asyncio.FIRST_EXCEPTION,
                        )
                        for t in done:
                            if t is not collector_task and not t.cancelled() and t.exception() is not None:
                                collector_task.cancel()
                                await asyncio.gather(collector_task, return_exceptions=True)
                                raise t.exception()  # type: ignore[misc]
                        return await collector_task
                    finally:
                        if collector_task is not None and not collector_task.done():
                            collector_task.cancel()
                            await asyncio.gather(collector_task, return_exceptions=True)

                stdout_bytes, stderr_bytes, returncode, _ = await asyncio.wait_for(
                    _drive(), timeout=self.timeout
                )
        except _OutputLimitExceeded:
            early_error = "引擎输出超过大小上限"
        except asyncio.TimeoutError:
            early_error = "引擎计算超时"
        except OSError as exc:
            early_error = f"引擎无法启动（{type(exc).__name__}）"
        finally:
            async def _final_reap() -> str:
                pending_inner = [
                    t
                    for t in (collector_task, wait_task, stdout_task, stderr_task)
                    if t is not None and not t.done()
                ]
                for t in pending_inner:
                    t.cancel()
                err = ""
                if managed is not None:
                    err = await self._cleanup_managed(managed)
                    if not managed.cleaned and _semaphore is not None and _slot_claim is not None:
                        # 清理失败时保留并发槽位占用，直到后续重试（如 aclose()）真正清理成功后释放。
                        managed.held_semaphore = _semaphore
                        _slot_claim[0] = True
                if pending_inner:
                    await asyncio.gather(*pending_inner, return_exceptions=True)
                return err

            cleanup_err = await _run_uninterruptible(_final_reap)

        if early_error is not None:
            msg = early_error if not cleanup_err else f"{early_error}；进程树清理异常：{cleanup_err}"
            return EngineTeamEstimate(index, None, msg, cleanup_error=cleanup_err)

        return decode_team_output(index, stdout_bytes, stderr_bytes, returncode, cleanup_err)

    async def _estimate_batch(self, teams: Sequence[Any], boss_element: str) -> tuple[EngineTeamEstimate, ...]:
        semaphore = self._semaphore()

        async def limited(team: Any) -> EngineTeamEstimate:
            # 信号量必须持续到进程树彻底清理确认成功后才释放；清理失败时由残留句柄持有槽位。
            await semaphore.acquire()
            slot_claim = [False]
            try:
                return await self._run_team_subprocess(
                    team, boss_element, _semaphore=semaphore, _slot_claim=slot_claim,
                )
            finally:
                if not slot_claim[0]:
                    semaphore.release()

        if not teams:
            return ()
        async with asyncio.timeout(self.batch_timeout), asyncio.TaskGroup() as group:
            tasks = [group.create_task(limited(team)) for team in teams]
        return tuple(task.result() for task in tasks)

    async def estimate(self, teams: Sequence[Any], *, boss_element: str = "") -> EngineEstimate:
        """逐队估算；任一步失败都明确记录，不把未知或自报版本当成可信固定基线。"""
        if self._closed:
            return EngineEstimate(False, reason="外部 nikke-calc 引擎已关闭")
        if not self.available:
            return EngineEstimate(False, reason=self.reason())

        git_state = await asyncio.to_thread(_inspect_git_repo, self.engine_path)
        git = GitEvidence(*git_state)
        denied = git.preflight(
            require_git=self.require_git, allow_unverified=self.allow_unverified, mapping_commit=self.mapping_commit,
        )
        if denied is not None:
            return denied
        try:
            results = await self._estimate_batch(teams, boss_element)
        except TimeoutError:
            failures = tuple(message for message in self._cleanup_failures if message)
            return batch_timeout_result(git, failures)
        return assemble_estimate(git, results, mapping_commit=self.mapping_commit)


__all__ = [
    "DEFAULT_CLEANUP_TIMEOUT",
    "ENGINE_PAGE_URL",
    "ENGINE_REPO",
    "ENGINE_SOURCE_URL",
    "EngineEstimate",
    "EngineNameMappingError",
    "EngineTeamEstimate",
    "LICENSE",
    "MAX_OUTPUT_BYTES",
    "PINNED_COMMIT",
    "SoloRaidDamageEngine",
    "VERSION_TRUST_GIT_PINNED",
    "VERSION_TRUST_MISMATCH_OR_DIRTY",
    "VERSION_TRUST_SELF_REPORTED",
    "VERSION_TRUST_UNVERIFIED",
    "load_name_mapping",
    "load_name_mapping_with_meta",
]
