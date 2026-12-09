"""Pi RPC 子进程封装：spawn / 按 id 关联响应 / 常驻 LF 读循环 / 优雅退出。

对应规范 §3.2 的 8 条协议约束：
P1 只按 \\n 切帧（asyncio StreamReader.readline 以 b"\\n" 为界，不会切 U+2028）
P2 按 id 关联响应，不按顺序
P3 prompt 的 success 只代表已接受
P7 必须持续读 stdout，否则子进程会被背压卡死
P8 先关 stdin 再 SIGTERM，最后才 SIGKILL
"""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import Any


class PiProcessError(RuntimeError):
    """子进程不可用 / 协议解析失败 / 意外退出。"""


class PiTimeoutError(PiProcessError):
    """命令或事件等待超时。"""


class PiProcess:
    """一个 pi --mode rpc 子进程。每会话一个实例。"""

    def __init__(
        self,
        argv: list[str],
        cwd: str | Path,
        env: dict[str, str] | None = None,
        log_path: str | Path | None = None,
    ) -> None:
        self.argv = list(argv)
        self.cwd = str(cwd)
        self.env = env
        self.log_path = Path(log_path) if log_path else None
        self.proc: asyncio.subprocess.Process | None = None
        self._events: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self._pending: dict[str, asyncio.Future[dict[str, Any]]] = {}
        self._tasks: list[asyncio.Task[Any]] = []
        self._stderr_lines: list[str] = []
        self._log_fh = None
        self._eof = False
        self._closed = False

    # ---------------------------------------------------------------- 生命周期
    @property
    def pid(self) -> int | None:
        return self.proc.pid if self.proc else None

    @property
    def alive(self) -> bool:
        return self.proc is not None and self.proc.returncode is None and not self._eof

    @property
    def stderr_tail(self) -> str:
        return "".join(self._stderr_lines)[-500:]

    async def start(self) -> None:
        if self.proc is not None:
            raise PiProcessError("进程已启动")
        if self.log_path is not None:
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            self._log_fh = open(self.log_path, "ab", buffering=0)
        try:
            self.proc = await asyncio.create_subprocess_exec(
                *self.argv,
                cwd=self.cwd,
                env=self.env,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                limit=8 * 1024 * 1024,  # 单条 JSONL 可能很大（工具输出）
            )
        except (OSError, FileNotFoundError) as exc:
            raise PiProcessError(f"无法启动 pi 子进程 {self.argv[0]}: {exc}") from exc
        self._tasks = [
            asyncio.create_task(self._read_stdout(), name="pi-stdout"),
            asyncio.create_task(self._read_stderr(), name="pi-stderr"),
        ]
        # 启动即确认子进程没立刻挂掉
        await asyncio.sleep(0)
        if self.proc.returncode is not None:
            raise PiProcessError(
                f"pi 子进程启动后立即退出(code={self.proc.returncode})：{self.stderr_tail}"
            )

    async def stop(self, grace: float = 5.0) -> None:
        """关 stdin 请求有序退出 → SIGTERM → SIGKILL（规范 P8）。"""
        if self._closed:
            return
        self._closed = True
        proc = self.proc
        if proc is not None and proc.returncode is None:
            try:
                if proc.stdin is not None:
                    proc.stdin.close()
            except Exception:  # noqa: BLE001 - 关闭失败不影响后续兜底
                pass
            try:
                await asyncio.wait_for(proc.wait(), grace)
            except (asyncio.TimeoutError, Exception):  # noqa: BLE001
                try:
                    proc.terminate()
                except ProcessLookupError:
                    pass
                try:
                    await asyncio.wait_for(proc.wait(), 3.0)
                except (asyncio.TimeoutError, Exception):  # noqa: BLE001
                    try:
                        proc.kill()
                    except ProcessLookupError:
                        pass
        for task in self._tasks:
            task.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks = []
        for fut in self._pending.values():
            if not fut.done():
                fut.set_exception(PiProcessError("子进程已关闭"))
        self._pending.clear()
        if self._log_fh is not None:
            try:
                self._log_fh.close()
            except Exception:  # noqa: BLE001
                pass
            self._log_fh = None

    # ------------------------------------------------------------------ 命令
    async def send(self, command: dict[str, Any], timeout: float = 30.0) -> dict[str, Any]:
        """发一条命令并等待同 id 的 response（P2）。"""
        if not self.alive:
            raise PiProcessError(f"子进程不可用（stderr: {self.stderr_tail}）")
        assert self.proc is not None and self.proc.stdin is not None
        rid = command.get("id")
        fut: asyncio.Future[dict[str, Any]] | None = None
        if rid:
            fut = asyncio.get_running_loop().create_future()
            self._pending[rid] = fut
        payload = json.dumps(command, ensure_ascii=False) + "\n"
        try:
            self.proc.stdin.write(payload.encode("utf-8"))
            await self.proc.stdin.drain()
        except (BrokenPipeError, ConnectionResetError, RuntimeError) as exc:
            if fut is not None:
                self._pending.pop(rid, None)
            raise PiProcessError(f"写入 stdin 失败：{exc}") from exc
        if fut is None:
            return {}
        try:
            return await asyncio.wait_for(fut, timeout)
        except asyncio.TimeoutError as exc:
            self._pending.pop(rid, None)
            raise PiTimeoutError(f"命令 {command.get('type')} 等待响应超时({timeout}s)") from exc
        finally:
            self._pending.pop(rid, None)

    async def next_event(self, timeout: float | None = None) -> dict[str, Any]:
        """取一条会话事件（非 response 记录）。"""
        try:
            if timeout is None:
                rec = await self._events.get()
            else:
                rec = await asyncio.wait_for(self._events.get(), timeout)
        except asyncio.TimeoutError as exc:
            raise PiTimeoutError("等待事件超时") from exc
        if rec.get("type") == "__eof__":
            raise PiProcessError(f"pi 子进程已退出（stderr: {self.stderr_tail}）")
        return rec

    # -------------------------------------------------------------- 内部实现
    def _log(self, line: bytes) -> None:
        if self._log_fh is not None:
            try:
                self._log_fh.write(line if line.endswith(b"\n") else line + b"\n")
            except Exception:  # noqa: BLE001
                pass

    async def _read_stdout(self) -> None:
        assert self.proc is not None and self.proc.stdout is not None
        stdout = self.proc.stdout
        try:
            while True:
                try:
                    raw = await stdout.readline()
                except (asyncio.IncompleteReadError, ValueError) as exc:
                    # ValueError = 单行超出 limit
                    self._stderr_lines.append(f"\n[stdout] 读行失败: {exc}\n")
                    break
                if not raw:
                    break
                self._log(raw)
                text = raw.decode("utf-8", "replace").strip()
                if not text:
                    continue
                try:
                    rec = json.loads(text)
                except json.JSONDecodeError:
                    self._stderr_lines.append(f"\n[stdout] 非法 JSON: {text[:200]}\n")
                    continue
                if not isinstance(rec, dict):
                    continue
                if rec.get("type") == "response":
                    rid = rec.get("id")
                    fut = self._pending.pop(rid, None) if rid else None
                    if fut is not None and not fut.done():
                        fut.set_result(rec)
                        continue
                await self._events.put(rec)
        finally:
            self._eof = True
            await self._events.put({"type": "__eof__"})

    async def _read_stderr(self) -> None:
        assert self.proc is not None and self.proc.stderr is not None
        stderr = self.proc.stderr
        while True:
            raw = await stderr.readline()
            if not raw:
                break
            self._stderr_lines.append(raw.decode("utf-8", "replace"))
            # 只保留尾部，避免长跑会话内存增长
            if len(self._stderr_lines) > 200:
                del self._stderr_lines[:100]


def build_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    """子进程环境：继承当前进程环境，加上 PI_* 相关变量。"""
    env = dict(os.environ)
    if extra:
        env.update(extra)
    return env
