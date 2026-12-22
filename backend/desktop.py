"""Authenticated phone task -> local, consent-gated OpenSkydive bridge."""
import asyncio
import json
import uuid
from pathlib import Path

PROGRESS = {
    "pending": "请在 Mac 核对任务并允许，60 秒后自动拒绝",
    "thinking": "正在分析当前屏幕",
    "acting": "正在执行键鼠操作",
    "running": "OpenSkydive 正在操作 Mac",
    "question": "任务需要补充信息，请在 Mac 回答",
    "stopping": "正在停止电脑任务",
}
RESULT = {
    "done": "OpenSkydive 报告已完成，请在 Mac 核对结果",
    "declined": "Mac 已拒绝或确认超时，未执行任务",
    "stopped": "电脑任务已停止，之前的操作不会撤销",
    "busy": "Mac 正在处理其他任务，请稍后再试",
    "permissions": "请检查 ZhangKongDesktop 的辅助功能、屏幕录制和输入监控，然后重启组件",
    "model_offline": "本机视觉服务未就绪，请启动掌控的电脑任务服务",
    "unsafe": "电脑任务仅允许本机视觉模型和本机桌面",
    "offline": "请在 Mac 菜单栏点掌控 → 启动电脑任务，再重新提交",
    "incompatible": "请退出旧版 PalmSkydive，启动本版本的电脑任务服务",
    "error": "OpenSkydive 未能完成任务，请在 Mac 查看详情",
    "ended": "任务已结束，操作结果需要在 Mac 核对",
    "unknown": "无法确认任务状态，请立即在 Mac 查看并停止任务",
    "invalid": "请输入 1 到 2000 个字符的电脑任务",
}


def outcome(status):
    return {"ok": status == "done", "message": RESULT[status],
            "data": {"kind": "desktop", "status": status}, "verification": "unverified"}


class DesktopTask:
    timeout = 180
    phone_timeout = 8
    interval = 0.45

    def __init__(self, device, path=None):
        self.path = path or Path.home() / ".palm-skydive/control.sock"
        self.identity = {"device": device, "task": uuid.uuid4().hex}
        self.cancelled = asyncio.Event()

    def heartbeat(self):
        self.last_phone = asyncio.get_running_loop().time()

    def cancel(self):
        self.cancelled.set()

    async def _exchange(self, op, fields):
        reader, writer = await asyncio.open_unix_connection(str(self.path), limit=256)
        try:
            line = json.dumps(dict(self.identity, op=op, **fields), ensure_ascii=False)
            writer.write(line.encode("utf-8") + b"\n")
            await writer.drain()
            # QLocalSocket writes one status and then disconnects.
            return (await reader.read(128)).decode("ascii").strip()
        finally:
            writer.close()
            await writer.wait_closed()

    async def call(self, op, **fields):
        try:
            return await asyncio.wait_for(self._exchange(op, fields), 1.5)
        except (OSError, asyncio.TimeoutError, UnicodeError, ValueError):
            return "offline"

    async def stop(self):
        status = await self.call("stop")
        for _ in range(6):
            if status != "stopping":
                break
            await asyncio.sleep(0.15)
            status = await self.call("status")
        return outcome(status if status in {"stopped", "declined", "done", "ended"} else "unknown")

    async def preflight(self):
        status = await self.call("check")
        if status == "ready":
            return None
        if status not in {"busy", "permissions", "unsafe", "model_offline", "offline"}:
            status = "incompatible"
        return outcome(status)

    async def run(self, text, emit, allowed):
        if not isinstance(text, str) or not 1 <= len(text.strip()) <= 2000:
            return outcome("invalid")
        problem = await self.preflight()
        if problem:
            return problem
        if self.cancelled.is_set() or not allowed():
            return outcome("stopped")
        self.heartbeat()
        deadline = self.last_phone + self.timeout
        previous = None
        try:
            # Never retry a start, even when its reply gets lost.
            status = await self.call("start", text=text.strip(), lease=True)
            while status in PROGRESS:
                now = asyncio.get_running_loop().time()
                if self.cancelled.is_set() or not allowed() or now >= deadline or now - self.last_phone >= self.phone_timeout:
                    break
                if status != previous:
                    await emit(status, PROGRESS[status])
                    previous = status
                try:
                    await asyncio.wait_for(self.cancelled.wait(), self.interval)
                    break
                except asyncio.TimeoutError:
                    if not allowed():
                        break
                    status = await self.call("status")
            if status in {"busy", "permissions", "unsafe", "model_offline", "done", "declined", "stopped", "error", "ended"}:
                return outcome(status)
            return await self.stop()
        except BaseException:
            # Includes WebSocket teardown and service shutdown. The independent
            # bridge watchdog also stops this task if the server disappears.
            await asyncio.shield(self.call("stop"))
            raise
