"""Thinking requests use a background task, leaving manual control responsive."""
import asyncio
import time
from .server import Connection, create_app, failure
from .task_agent import QUERY_OPS, AgentRunner, TaskModel
from .task_computer import LiveComputer


class TaskConnection(Connection):
    def __init__(self, *args):
        super().__init__(*args)
        self.runners = {}
        self.thinking_recordings = set()

    async def send(self, value):
        if value.get("type") == "welcome":
            value = dict(value, capabilities={"thinking": True}, executionMode="simulation" if self.state.task_simulated else "live")
            if self.state.task_preview:
                value["experience"] = "task-preview"
        await super().send(value)

    async def receive(self, value):
        if isinstance(value, dict):
            if value.get("type") in {"cancel", "voice.cancel"} and isinstance(value.get("id"), str):
                runner = self.runners.get(value.get("id"))
                if runner:
                    runner.cancel()
            action = value.get("action")
            if (value.get("type") in {"input", "command"} and isinstance(action, dict)
                    and action.get("op") not in QUERY_OPS | {"apps.icons", "status"}):
                # Manual control stays responsive and wins over a pending plan.
                for request_id, runner in self.runners.items():
                    self.cancelled.add(request_id)
                    runner.cancel()
        await super().receive(value)
        if (isinstance(value, dict) and value.get("type") == "voice.start"
                and value.get("taskMode") == "agent" and value.get("mode") == "command"
                and self.voice and self.voice["id"] == value.get("id")):
            self.thinking_recordings.add(self.voice["id"])

    async def result(self, request_id, value, start):
        try:
            await super().result(request_id, value, start)
        finally:
            self.thinking_recordings.discard(request_id)

    async def enqueue(self, value, reserved=False):
        if value.get("type") != "instruction":
            return await super().enqueue(value, reserved)
        request_id = value.get("id")
        if isinstance(request_id, str) and request_id in self.thinking_recordings:
            value = dict(value, taskMode="agent")
        if value.get("taskMode") in (None, "standard"):
            return await super().enqueue(value, reserved)
        if not reserved:
            ok, previous = self.reserve(request_id)
            if not ok:
                await self.send(dict(previous, type="result", id=request_id))
                return
        if self.answer_task and not self.answer_task.done():
            await self.result(request_id, failure("上一条思考任务仍在处理中，请先完成或停止。"), time.monotonic())
            return
        # Reuse Connection's owned background-task slot: disconnect cleanup
        # already cancels and awaits it. Model latency never holds the input queue.
        self.answer_task = asyncio.create_task(self.run_thinking(value))

    async def run_thinking(self, value):
        started = time.monotonic()
        try:
            if not self.allowed() or value["id"] in self.cancelled:
                result = failure("思考任务已取消，尚未执行。")
            else:
                result = await self.instruction(value)
        except asyncio.CancelledError:
            raise
        except (ValueError, TypeError, KeyError) as error:
            result = failure(str(error) or "任务格式不正确。")
        except Exception:
            result = failure("思考任务未完成，请检查连接后重试。")
        await self.result(value["id"], result, started)

    async def instruction(self, value):
        if value.get("taskMode") in (None, "standard"):
            return await super().instruction(value)
        if value.get("taskMode") not in ("agent", "quick"):
            return failure("任务模式无效，请重新选择语音模式。")
        request_id = value["id"]
        started = time.perf_counter()
        computer = await self.state.task_computer_factory(value)
        context_ms = round((time.perf_counter() - started) * 1000)
        if not self.allowed() or request_id in self.cancelled:
            return failure("思考任务已取消，尚未执行。")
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
