"""受约束的 JSONL 父子进程桥接；stdout 专用于机器事件。"""
import asyncio
import json
import sys
import threading
import uuid


class NativeBridge:
    def __init__(self, writer=None):
        self.writer = writer or sys.stdout
        self.pending = {}
        self.on_control = None
        self.closed = False

    def emit(self, event):
        self.writer.write(json.dumps(event, ensure_ascii=False, allow_nan=False, separators=(",", ":")) + "\n")
        self.writer.flush()

    async def start(self, on_control):
        self.on_control = on_control
        loop = asyncio.get_running_loop()
        def reader():
            while not self.closed:
                line = sys.stdin.readline(1024 * 1024 + 1)
                if not line:
                    loop.call_soon_threadsafe(lambda: asyncio.create_task(self.receive({"type": "shutdown"})))
                    break
                if len(line) > 1024 * 1024:
                    loop.call_soon_threadsafe(self.emit, {"event": "error", "message": "父进程消息过大，桥接已停止"})
                    break
                try:
                    value = json.loads(line)
                except (ValueError, TypeError):
                    loop.call_soon_threadsafe(self.emit, {"event": "error", "message": "父进程发来了无效 JSON"})
                    continue
                loop.call_soon_threadsafe(lambda v=value: asyncio.create_task(self.receive(v)))
        self.thread = threading.Thread(target=reader, name="native-jsonl", daemon=True)
        self.thread.start()

    async def receive(self, value):
        if not isinstance(value, dict):
            return
        if value.get("type") == "native.result":
            future = self.pending.get(value.get("id"))
            result = value.get("result")
            if future is not None and not future.done():
                if isinstance(result, dict) and isinstance(result.get("ok"), bool):
                    future.set_result(result)
                else:
                    future.set_result({"ok": False, "message": "原生程序返回了无效结果", "data": {}, "verification": "unverified"})
        elif self.on_control is not None:
            await self.on_control(value)

    async def call(self, action, timeout=10):
        if self.closed:
            return {"ok": False, "message": "原生控制桥接已关闭", "data": {}, "verification": "unverified"}
        request_id = uuid.uuid4().hex
        future = asyncio.get_running_loop().create_future()
        self.pending[request_id] = future
        try:
            self.emit({"event": "native", "id": request_id, "action": action})
            return await asyncio.wait_for(future, timeout)
        except asyncio.TimeoutError:
            return {"ok": False, "message": "Mac 未及时回执；动作可能已经发生，请先检查电脑，不会自动重试", "data": {}, "verification": "unverified"}
        finally:
            self.pending.pop(request_id, None)

    async def close(self):
        self.closed = True
        for future in self.pending.values():
            if not future.done():
                future.cancel()


class DryRunBridge:
    """不访问桌面或系统设置的可验证假适配器。"""
    def __init__(self, writer=None):
        self.writer = writer
        self.calls = []
        self.events = []
        self.clipboard = ""
        self.volume = 0.5
        self.apps = [{"id": "com.apple.finder", "name": "访达", "running": True, "active": True}, {"id": "com.apple.Safari", "name": "Safari浏览器", "running": False, "active": False}]

    def emit(self, event):
        self.events.append(event)
        if self.writer is not None:
            self.writer.write(json.dumps(event, ensure_ascii=False) + "\n")
            self.writer.flush()

    async def start(self, on_control):
        self.on_control = on_control

    async def close(self):
        pass

    async def call(self, action, timeout=10):
        self.calls.append(dict(action))
        op = action.get("op")
        data = {}
        if op == "status":
            data = {"permissions": {"accessibility": True}, "dryRun": True}
        elif op == "apps.list":
            data = {"apps": self.apps}
        elif op == "apps.icons":
            data = {"icons": [{"id": app_id, "icon": None} for app_id in action["appIDs"]]}
        elif op == "apps.front":
            data = {"app": self.apps[0]}
        elif op == "clipboard.get":
            data = {"text": self.clipboard}
        elif op == "clipboard.set":
            self.clipboard = action["text"]
        elif op == "volume.get":
            data = {"value": self.volume, "muted": False}
        elif op == "volume.set":
            self.volume = action.get("value", self.volume)
        return {"ok": True, "message": "演练完成，未控制真实电脑", "data": data, "verification": "unverified"}
