"""Owned native test bridge and bounded metadata-only file selection."""
import asyncio
import json
import os
from pathlib import Path
import tempfile
import uuid

from backend.task_computer import failed

class NativeTaskBridge:
    def __init__(self, executable, shortcut="returnKey"):
        self.executable = Path(executable).resolve()
        self.shortcut = shortcut
        self.process = None
        self.reader = None
        self.errors = None
        self.pending = {}
        self.writer_lock = asyncio.Lock()
        self.closed = False
        self.ipc = None
        self.request_fd = None
        self.response_transport = None
        self.bootstrap = []

    async def start(self, on_control=None):
        if self.process is not None:
            raise RuntimeError("实控测试桥接已经启动。")
        if not (self.executable / "Contents/Info.plist").is_file():
            raise RuntimeError("请先运行 experiments.task_agent.build_helper 构建独立测试程序。")
        self.on_control = on_control
        self.ipc = Path(tempfile.mkdtemp(prefix="palm-task-ipc-"))
        root = self.ipc
        request, response = root / "request", root / "response"
        try:
            for path in (request, response):
                os.mkfifo(path, 0o600)
                # Keep both FIFOs alive until LaunchServices has opened the app's
                # ends. These temporary descriptors must close after handshake.
                self.bootstrap.append(os.open(path, os.O_RDWR | os.O_NONBLOCK))
            self.request_fd = os.open(request, os.O_WRONLY | os.O_NONBLOCK)
            response_file = os.fdopen(os.open(response, os.O_RDONLY | os.O_NONBLOCK), "rb", buffering=0)
            loop = asyncio.get_running_loop()
            self.response_reader = asyncio.StreamReader(limit=2 * 1024 * 1024)
            self.response_transport, _ = await loop.connect_read_pipe(
                lambda: asyncio.StreamReaderProtocol(self.response_reader), response_file)
            # A direct child inherits the developer tool's TCC responsibility.
            # LaunchServices gives this bundle its own macOS permission entry.
            self.process = await asyncio.create_subprocess_exec(
                "/usr/bin/open", "-n", "-W", "-g", "--stdin", str(request),
                "--stdout", str(response), "--stderr", "/dev/null", str(self.executable),
                stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.PIPE)
            self.reader = asyncio.create_task(self.read())
            self.errors = asyncio.create_task(self.drain_errors())
            result = await self.call({"op": "configure", "weChatSendShortcut": self.shortcut})
            if not result["ok"]:
                raise RuntimeError("实控测试桥接未能启动。")
        except BaseException:
            await self.close()
            raise
        finally:
            self.close_bootstrap()

    def close_bootstrap(self):
        while self.bootstrap:
            os.close(self.bootstrap.pop())

    async def write(self, data):
        loop = asyncio.get_running_loop()
        view = memoryview(data)
        while view:
            if self.request_fd is None:
                raise BrokenPipeError("test bridge is closed")
            descriptor = self.request_fd
            try:
                view = view[os.write(descriptor, view):]
            except BlockingIOError:
                ready = loop.create_future()
                def writable():
                    if not ready.done():
                        ready.set_result(None)
                loop.add_writer(descriptor, writable)
                try:
                    await ready
                finally:
                    loop.remove_writer(descriptor)

    async def drain_errors(self):
        while await self.process.stderr.read(4096):
            pass

    async def read(self):
        try:
            while True:
                line = await self.response_reader.readline()
                if not line:
                    break
                response = json.loads(line)
                future = self.pending.get(response.get("id"))
                result = response.get("result")
                if future is not None and not future.done():
                    if not isinstance(result, dict) or type(result.get("ok")) is not bool:
                        result = failed("实控桥接回执格式错误，已停止。")
                    future.set_result(result)
        except (ValueError, TypeError, AttributeError, OSError):
            pass
        finally:
            for future in self.pending.values():
                if not future.done():
                    future.set_result(failed("实控测试桥接已断开，操作结果未知；不会自动重试。"))

    async def call(self, action, timeout=10):
        if self.closed or self.process is None or self.process.returncode is not None:
            return failed("实控测试桥接没有运行。")
        identity = uuid.uuid4().hex
        future = asyncio.get_running_loop().create_future()
        self.pending[identity] = future
        try:
            async with self.writer_lock:
                data = json.dumps({"id": identity, "action": action}, ensure_ascii=False, allow_nan=False).encode() + b"\n"
                if len(data) > 1024 * 1024:
                    return failed("本次操作参数过大。")
                await asyncio.wait_for(self.write(data), timeout)
            return await asyncio.wait_for(future, timeout)
        except asyncio.TimeoutError:
            return failed("Mac 回执超时，操作可能已经发生；请查看电脑，不会自动重试。")
        except (BrokenPipeError, ConnectionError, OSError):
            return failed("实控测试连接已断开，请查看电脑后重试。")
        finally:
            self.pending.pop(identity, None)

    def emit(self, event):
        if event.get("event") == "release-input" and not self.closed:
            asyncio.create_task(self.call({"op": "input.release"}))

    async def close(self):
        if self.closed:
            return
        self.close_bootstrap()
        if self.process:
            if self.process.returncode is None:
                await self.call({"op": "input.release"}, timeout=1)
        if self.request_fd is not None:
            os.close(self.request_fd)
            self.request_fd = None
        if self.process:
            if self.process.returncode is None:
                try:
                    await asyncio.wait_for(self.process.wait(), 4)
                except asyncio.TimeoutError:
                    # Killing `open` would not prove that its app had exited.
                    # Retain IPC ownership instead of orphaning a live helper.
                    raise RuntimeError("测试程序尚未退出；已关闭输入并保留本次连接资源。")
        self.closed = True
        if self.response_transport:
            self.response_transport.close()
        for task in (self.reader, self.errors):
            if task and not task.done():
                task.cancel()
        await asyncio.gather(*(task for task in (self.reader, self.errors) if task), return_exceptions=True)
        if self.ipc:
            for name in ("request", "response"):
                (self.ipc / name).unlink(missing_ok=True)
            self.ipc.rmdir()
