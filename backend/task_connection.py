"""Thinking requests use a background task, leaving manual control responsive."""
import asyncio
import time
from . import automatic
from .desktop import DesktopTask
from .server import Connection, create_app, failure
from .task_agent import QUERY_OPS, AgentRunner, TaskModel
from .task_computer import LiveComputer


class TaskConnection(Connection):
    def __init__(self, *args):
        super().__init__(*args)
        self.runners = {}

    def desktop_enabled(self):
        return self.secure and not self.state.task_simulated and not self.state.task_preview

    def accept_voice_task(self, mode):
        return mode in ("standard", "agent") or (mode in ("desktop", "auto") and self.desktop_enabled())

    async def check_voice_task(self, mode):
        if mode == "desktop":
            return await self.state.desktop_factory(self.device_id).preflight()
        return None

    async def send(self, value):
        if value.get("type") == "welcome":
            value = dict(value, capabilities={"thinking": True}, executionMode="simulation" if self.state.task_simulated else "live")
            if self.desktop_enabled():
                value["capabilities"].update(desktop=True, automatic=True)
            if self.state.task_preview:
                value["experience"] = "task-preview"
        await super().send(value)

    async def receive(self, value):
        if isinstance(value, dict):
            if value.get("type") == "desktop.heartbeat":
                request_id = value.get("id")
                runner = self.runners.get(request_id) if isinstance(request_id, str) else None
                if runner and runner is self.state.active_desktop and self.allowed():
                    runner.heartbeat()
                return
            if value.get("type") == "desktop.check":
                if self.desktop_enabled() and self.allowed():
                    problem = await self.check_voice_task("desktop")
                    await self.send({"type": "desktop.ready", "ready": problem is None,
                                     "message": problem["message"] if problem else ""})
                return
            if value.get("type") in {"cancel", "voice.cancel"} and isinstance(value.get("id"), str):
                runner = self.runners.get(value.get("id"))
                if runner:
                    runner.cancel()
            action = value.get("action")
            if (value.get("type") in {"input", "command"} and isinstance(action, dict)
                    and action.get("op") not in QUERY_OPS | {"apps.icons", "status"}):
                # Manual control stays responsive and wins over a pending plan.
                if self.state.active_desktop:
                    self.state.active_desktop.cancel()
                for request_id, runner in self.runners.items():
                    self.cancelled.add(request_id)
                    runner.cancel()
        await super().receive(value)

    async def enqueue(self, value, reserved=False):
        if value.get("type") != "instruction":
            return await super().enqueue(value, reserved)
        request_id = value.get("id")
        if value.get("taskMode") in (None, "standard"):
            if self.state.active_desktop:
                self.state.active_desktop.cancel()
            return await super().enqueue(value, reserved)
        if not reserved:
            ok, previous = self.reserve(request_id)
            if not ok:
                await self.send(dict(previous, type="result", id=request_id))
                return
        if self.answer_task and not self.answer_task.done():
            await self.result(request_id, failure("上一条任务仍在处理中，请先完成或停止。"), time.monotonic())
            return
        # Reuse Connection's owned background-task slot: disconnect cleanup
        # already cancels and awaits it. Model latency never holds the input queue.
        self.answer_task = asyncio.create_task(self.run_task(value))

    async def run_task(self, value):
        started = time.monotonic()
        try:
            if not self.allowed() or value["id"] in self.cancelled:
                result = failure("任务已取消，尚未执行。")
            else:
                result = await self.instruction(value)
        except asyncio.CancelledError:
            raise
        except (ValueError, TypeError, KeyError) as error:
            result = failure(str(error) or "任务格式不正确。")
        except Exception:
            result = failure("任务未完成，请检查连接后重试。")
        await self.result(value["id"], result, started)

    async def desktop(self, value):
        if not self.desktop_enabled():
            return failure("电脑任务需要正式版的 HTTPS 配对连接")
        if self.state.active_desktop:
            return failure("另一项电脑任务仍在进行，请先停止或等待完成")
        request_id = value["id"]
        runner = self.state.desktop_factory(self.device_id)
        self.state.active_desktop = self.runners[request_id] = runner

        async def emit(stage, message):
            await self.send({"type": "desktop.progress", "id": request_id, "stage": stage, "message": message})

        try:
            return await runner.run(value.get("text"), emit,
                                    lambda: self.allowed() and request_id not in self.cancelled)
        finally:
            self.runners.pop(request_id, None)
            self.state.active_desktop = None

    async def automatic_instruction(self, value):
        if not self.desktop_enabled():
            return failure("智能执行需要配对后的 HTTPS 连接。")
        if self.state.active_desktop:
            return failure("电脑任务仍在进行，请先停止或等待完成。")
        route, payload = automatic.route(value.get("text"), self.apps)
        if route == "clarify":
            return {"ok": True, "message": payload, "verification": "unverified",
                    "data": {"decision": "clarify", "kind": "answer", "question": value.get("text", "")}}
        if route == "local":
            return await self.execute_plan(payload, value["id"], {"source": "local"})
        if route == "standard":
            return await super().instruction(dict(value, text=payload, taskMode="standard"))
        if route == "auto":
            result = await self.agent_instruction(value)
            if result.get("data", {}).get("decision") != "desktop":
                return result
        if not self.allowed() or value["id"] in self.cancelled:
            return failure("任务已取消。")
        return await self.desktop(value)

    async def instruction(self, value):
        if value.get("taskMode") == "auto":
            return await self.automatic_instruction(value)
        if value.get("taskMode") == "desktop":
            return await self.desktop(value)
        if value.get("taskMode") in (None, "standard"):
            return await super().instruction(value)
        if value.get("taskMode") not in ("agent", "quick"):
            return failure("任务模式无效，请重新选择语音模式。")
        return await self.agent_instruction(value)

    async def agent_instruction(self, value):
        request_id = value["id"]
        started = time.perf_counter()
        computer = await self.state.task_computer_factory(value)
        context_ms = round((time.perf_counter() - started) * 1000)
        if not self.allowed() or request_id in self.cancelled:
            return failure("任务已取消，尚未执行。")
        async def emit(event):
            if not self.allowed() or request_id in self.cancelled:
                runner.cancel()
            await self.send(dict(event, type="task.progress", id=request_id))
        runner = AgentRunner(computer, self.state.agent_model, emit)
        self.runners[request_id] = runner
        try:
            result = await runner.run(value.get("text"), value.get("taskMode", "agent"))
            result["data"]["task"] = value.get("text", "")
            if result["data"].get("kind") == "answer":
                result["data"]["question"] = value.get("text", "")
            result["data"]["metrics"]["contextMs"] = context_ms
            result["data"]["metrics"]["totalMs"] = round((time.perf_counter() - started) * 1000)
            return result
        finally:
            self.runners.pop(request_id, None)


def create_task_app(data_dir, web_root, bridge=None, *, model=None, computer_factory=None, preview=False, simulated=False, **options):
    app = create_app(data_dir, web_root, bridge, connection_factory=TaskConnection, **options)
    state = app["state"]
    state.active_desktop = None
    state.desktop_factory = DesktopTask
    state.task_preview = preview
    state.task_simulated = simulated
    async def native_computer(_value):
        return await LiveComputer(state.bridge, simulated=simulated).prepare()
    state.task_computer_factory = computer_factory or native_computer
    state.agent_model = model or TaskModel(lambda: state.config.get("ai", {}))
    async def close_model(_app):
        if isinstance(state.agent_model, TaskModel):
            await state.agent_model.close()
    app.on_cleanup.append(close_model)
    return app
