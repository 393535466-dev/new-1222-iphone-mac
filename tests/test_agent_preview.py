import asyncio
import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from aiohttp.test_utils import TestClient, TestServer
from backend.task_agent import AgentRunner, validate_decision, parse_tool_response, native_tools
from experiments.task_agent.demo import APPS, DemoComputer
from experiments.task_agent.server import preview_app

SEARCH = {"op": "files.search", "folder": "downloads", "extension": "pdf", "period": "today", "query": ""}


def decision(actions, finish=True):
    return {"decision": "act", "message": "处理下一步", "actions": actions, "finish": finish}


def tool_response(*calls, reason="tool_calls"):
    return {"choices": [{"finish_reason": reason, "message": {"content": None, "tool_calls": [
        {"id": "test-%d" % i, "type": "function", "function": {
            "name": name, "arguments": json.dumps(args, ensure_ascii=False)}}
        for i, (name, args) in enumerate(calls)]}}]}


class ToolBoundaryTests(unittest.TestCase):
    def test_answer_tool_reuses_short_reply_rules_and_cannot_carry_actions(self):
        value = validate_decision(parse_tool_response(tool_response(("reply_to_user", {
            "points": ["截图按⇧⌘3。", "录屏按⇧⌘5。"]}))), APPS)
        self.assertEqual(value["decision"], "reply")
        self.assertEqual(value["message"], "截图按⇧⌘3。\n录屏按⇧⌘5。")
        with self.assertRaises(ValueError):
            parse_tool_response(tool_response(("reply_to_user", {"points": ["答复"]}),
                                              ("open_app", {"app": 1, "finish": True})), APPS)
        with self.assertRaises(ValueError):
            parse_tool_response(tool_response(("reply_to_user", {"points": ["很长" * 100]})))

    def test_native_calls_normalize_once_and_use_runner_validation(self):
        raw = tool_response(("open_app", {"app": 1, "finish": False}),
                            ("set_volume", {"value": 0.3, "finish": True}))
        value = validate_decision(parse_tool_response(raw, APPS), APPS)
        self.assertEqual(value["actions"], [
            {"op": "app.open", "appID": "com.apple.Safari"}, {"op": "volume.set", "value": 0.3}])
        self.assertTrue(value["finish"])
        self.assertIsNone(raw["choices"][0]["message"]["content"])

    def test_terminal_and_malformed_calls_never_become_actions(self):
        value = parse_tool_response(tool_response(("ask_user", {"message": "要打开哪份？"})))
        self.assertEqual(value, {"decision": "clarify", "message": "要打开哪份？", "actions": [], "finish": False})
        invalid = [
            tool_response(("open_app", {"app": 1, "finish": True}), reason="length"),
            tool_response(("shell_run", {"command": "anything", "finish": True})),
            tool_response(("open_app", {"app": 1, "finish": True, "tool": "app.open"})),
            tool_response(("open_app", {"app": 1})),
            tool_response(("open_app", {"app": 1, "finish": True}),
                          ("set_volume", {"value": 0.3, "finish": True})),
            tool_response(("ask_user", {"message": "不明确"}), ("open_app", {"app": 1, "finish": True})),
            tool_response(("search_files", {"folder": "downloads", "finish": False})),
        ]
        for raw in invalid:
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                parse_tool_response(raw, APPS)
        for bad_index in (-1, len(APPS), True, "1", 1.5):
            with self.subTest(app=bad_index), self.assertRaises(ValueError):
                parse_tool_response(tool_response(("open_app", {"app": bad_index, "finish": True})), APPS)
        with self.assertRaises(ValueError):
            validate_decision(parse_tool_response(tool_response(("set_volume", {"value": 9, "finish": True}))), APPS)

    def test_schemas_cover_all_operations_without_leaking_internal_op(self):
        tools = native_tools()
        self.assertEqual(len({tool["function"]["name"] for tool in tools}), len(tools))
        for tool in tools:
            schema = tool["function"]["parameters"]
            self.assertFalse(schema["additionalProperties"])
            self.assertNotIn("op", schema["properties"])
            self.assertTrue(set(schema["required"]) <= set(schema["properties"]))


class ScriptedModel:
    def __init__(self, replies):
        self.replies = list(replies)
        self.inputs = []

    async def __call__(self, payload):
        self.inputs.append(copy.deepcopy(payload))
        reply = self.replies.pop(0)
        if callable(reply):
            reply = reply(payload)
        return reply, {"prompt_tokens": 10, "completion_tokens": 5}


class AgentTests(unittest.IsolatedAsyncioTestCase):
    async def run_agent(self, text, replies, *, scenario="normal"):
        events = []
        async def emit(event):
            events.append(copy.deepcopy(event))
        computer = DemoComputer(scenario, today="2026-11-10")
        model = ScriptedModel(replies)
        result = await AgentRunner(computer, model, emit).run(text)
        return result, computer, model, events

    async def test_simple_command_bypasses_model_and_preserves_literal_input(self):
        result, computer, model, _ = await self.run_agent("打开 Safari", [])
        self.assertTrue(result["ok"])
        self.assertEqual(computer.front["id"], "com.apple.Safari")
        self.assertEqual(result["data"]["metrics"]["modelCalls"], 0)
        self.assertFalse(model.inputs)
        result, computer, _, _ = await self.run_agent("输入：不要删除文件，Word Body。", [])
        self.assertTrue(result["ok"])
        self.assertEqual(computer.draft, "不要删除文件，Word Body。")

    async def test_questions_without_prefix_have_one_model_call_and_no_actions(self):
        for text in ["Mac 怎么截图？", "提问，Mac 怎么截图？", "别打开微信，告诉我怎么截图"]:
            result, computer, model, _ = await self.run_agent(text, [
                {"decision": "reply", "message": "按⇧⌘3截取整个屏幕。", "actions": [], "finish": False}])
            self.assertTrue(result["ok"])
            self.assertEqual(result["data"]["kind"], "answer")
            self.assertEqual(result["data"]["metrics"]["modelCalls"], 1)
            self.assertFalse(computer.records)
            self.assertFalse(model.inputs[0]["instruction"].startswith("提问"))
        result, computer, model, _ = await self.run_agent("给我长篇解释截图方法", [
            {"decision": "reply", "message": "长篇" * 90, "actions": [], "finish": False}])
        self.assertEqual(result["data"]["decision"], "clarify")
        self.assertLessEqual(len(result["message"]), 120)
        self.assertEqual(len(model.inputs), 1)
        self.assertFalse(computer.records)

    async def test_search_feedback_selects_actual_file_id(self):
        def choose(payload):
            observed = payload["observations"][-1]["result"]["data"]["files"]
            return decision([{"op": "files.open", "fileID": observed[0]["id"]}])
        result, computer, model, events = await self.run_agent("找今天下载的PDF，打开最新的一份", [
            decision([SEARCH], False), choose])
        self.assertTrue(result["ok"])
        self.assertEqual(computer.opened_file, "demo-pdf-a")
        self.assertEqual(result["data"]["metrics"]["modelCalls"], 2)
        self.assertEqual(len([event for event in events if event["stage"] == "step"]), 2)
        self.assertNotIn("observations", model.inputs[0]["context"])
        self.assertEqual(model.inputs[1]["observations"][0]["action"], SEARCH)

    async def test_missing_file_stops_without_second_model_call(self):
        result, computer, model, _ = await self.run_agent("找今天下载的PDF并打开", [
            decision([SEARCH], False)], scenario="empty")
        self.assertFalse(result["ok"])
        self.assertEqual(result["data"]["decision"], "clarify")
        self.assertEqual(len(model.inputs), 1)
        self.assertIsNone(computer.opened_file)

    async def test_open_failure_stops_batch_and_does_not_retry(self):
        result, computer, model, _ = await self.run_agent("找最新PDF并打开，然后打开Safari", [
            decision([SEARCH], False),
            decision([{"op": "files.open", "fileID": "demo-pdf-a"}, {"op": "app.open", "appID": "com.apple.Safari"}])
        ], scenario="open-fails")
        self.assertFalse(result["ok"])
        self.assertEqual(len(computer.records), 2)
        self.assertEqual(computer.front["id"], "com.apple.finder")
        self.assertEqual(len(model.inputs), 2)

    async def test_invalid_batch_is_rejected_before_any_step(self):
        result, computer, _, _ = await self.run_agent("帮我处理一件事", [
            decision([{"op": "app.open", "appID": "com.apple.Safari"}, {"op": "shell.run", "command": "echo unsafe"}])])
        self.assertFalse(result["ok"])
        self.assertEqual(computer.records, [])

    async def test_guessed_file_id_in_same_batch_is_rejected(self):
        result, computer, _, _ = await self.run_agent("找到并打开最新PDF", [
            decision([SEARCH, {"op": "files.open", "fileID": "demo-pdf-a"}])])
        self.assertFalse(result["ok"])
        self.assertEqual(computer.records, [])

    async def test_cancellation_during_model_request_has_no_later_actions(self):
        began = asyncio.Event()
        stopped = asyncio.Event()
        async def model(payload):
            began.set()
            try:
                await asyncio.sleep(20)
            finally:
                stopped.set()
            return decision([{"op": "app.open", "appID": "com.apple.Safari"}]), {}
        async def emit(event):
            pass
        computer = DemoComputer()
        runner = AgentRunner(computer, model, emit)
        task = asyncio.create_task(runner.run("帮我做好查资料准备"))
        await asyncio.wait_for(began.wait(), 1)
        runner.cancel()
        result = await asyncio.wait_for(task, 1)
        self.assertEqual(result["data"]["decision"], "cancelled")
        self.assertTrue(stopped.is_set())
        self.assertFalse(computer.records)

    async def test_cancellation_between_steps_and_parent_cancellation(self):
        computer = DemoComputer()
        async def emit(event):
            if event["stage"] == "step":
                runner.cancel()
        model = ScriptedModel([])
        runner = AgentRunner(computer, model, emit)
        result = await runner.run("先打开 Safari，然后打开下载文件夹")
        self.assertEqual(result["data"]["decision"], "cancelled")
        self.assertEqual(len(computer.records), 1)
        event = asyncio.Event()
        async def slow(_):
            event.set()
            await asyncio.sleep(20)
        runner = AgentRunner(DemoComputer(), slow, emit)
        task = asyncio.create_task(runner.run("准备一下查资料"))
        await event.wait()
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task

    async def test_clarification_and_loop_limits(self):
        result, computer, _, _ = await self.run_agent("打开那个文件", [
            {"decision": "clarify", "message": "想打开哪个文件？", "actions": [], "finish": False}])
        self.assertTrue(result["ok"])
        self.assertEqual(result["data"]["decision"], "clarify")
        self.assertFalse(computer.records)
        result, _, model, _ = await self.run_agent("请自己一直找下去", [
            decision([{"op": "apps.list"}], False) for _ in range(3)])
        self.assertEqual(len(model.inputs), 3)
        self.assertEqual(result["data"]["decision"], "clarify")

    def test_data_and_action_boundaries(self):
        bad = [
            decision([{"op": "url.open", "url": "file:///etc/passwd"}]),
            decision([{"op": "dialog.send"}]),
            decision([{"op": "app.open", "appID": "not.installed"}]),
            decision([dict(SEARCH, folder="../../")]),
            {"decision": "reply", "message": "完成", "actions": [{"op": "apps.list"}], "finish": False},
        ]
        for value in bad:
            with self.subTest(value=value), self.assertRaises(ValueError):
                validate_decision(value, APPS)
        with mock.patch("pathlib.Path.read_text", side_effect=AssertionError("不能读真实文件")):
            demo = DemoComputer(today="2026-11-10")
            self.assertEqual(len(demo.call(SEARCH)["data"]["files"]), 2)


class PreviewProtocolTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.model = ScriptedModel([decision([SEARCH], False), decision([{"op": "files.open", "fileID": "demo-pdf-a"}])])
        web = Path(__file__).resolve().parents[1] / "phone"
        self.app = preview_app(root / "data", web, {"ai": {"apiKey": "test-secret"}}, model=self.model)
        self.client = TestClient(TestServer(self.app))
        await self.client.start_server()
        self.origin = str(self.client.make_url("/")).rstrip("/")
        pair = await self.client.post("/api/pair", json={"code": self.app["state"].auth.code, "deviceName": "Agent测试"})
        self.pair = await pair.json()

    async def asyncTearDown(self):
        await self.client.close()
        self.temp.cleanup()

    async def connect(self):
        ws = await self.client.ws_connect("/ws", origin=self.origin)
        await ws.send_json({"type": "auth", "token": self.pair["token"]})
        welcome = await ws.receive_json(timeout=2)
        self.assertEqual(welcome["type"], "welcome")
        self.assertEqual(welcome["experience"], "task-preview")
        return ws

    async def result(self, ws, identity):
        events = []
        while True:
            event = await ws.receive_json(timeout=3)
            events.append(event)
            if event.get("type") == "result" and event.get("id") == identity:
                return event, events

    async def test_paired_task_results_replay_and_isolation(self):
        ws = await self.connect()
        request = {"type": "instruction", "id": "task-1", "text": "找到今天最新PDF并打开", "taskMode": "agent"}
        await ws.send_json(request)
        result, events = await self.result(ws, "task-1")
        self.assertTrue(result["ok"])
        self.assertTrue(result["data"]["simulated"])
        self.assertEqual(result["data"]["task"], request["text"])
        self.assertTrue(any(e.get("type") == "task.progress" for e in events))
        self.assertNotIn("test-secret", json.dumps(events))
        await ws.send_json(request)
        replay, _ = await self.result(ws, "task-1")
        self.assertEqual(replay, result)
        self.assertEqual(len(self.model.inputs), 2)
        self.assertTrue(all(call["op"] in {"status", "apps.list"} for call in self.app["state"].bridge.calls))

    async def test_cancel_and_disconnect_stop_model(self):
        started, stopped = asyncio.Event(), asyncio.Event()
        async def slow(payload):
            started.set()
            try:
                await asyncio.sleep(20)
            finally:
                stopped.set()
        self.app["state"].agent_model = slow
        ws = await self.connect()
        await ws.send_json({"type": "instruction", "id": "cancel-1", "text": "帮我准备好查资料", "taskMode": "agent"})
        await asyncio.wait_for(started.wait(), 1)
        await ws.send_json({"type": "cancel", "id": "cancel-1"})
        result, _ = await self.result(ws, "cancel-1")
        self.assertEqual(result["data"]["decision"], "cancelled")
        self.assertTrue(stopped.is_set())
        started.clear(); stopped.clear()
        await ws.send_json({"type": "instruction", "id": "disconnect-1", "text": "帮我准备好查资料", "taskMode": "agent"})
        await asyncio.wait_for(started.wait(), 1)
        await ws.close()
        await asyncio.wait_for(stopped.wait(), 1)
        self.assertIsNotNone(self.app["state"].requests[self.pair["deviceID"]]["disconnect-1"])

    async def test_product_voice_modes_route_only_thinking_to_agent_and_confirmation_to_draft(self):
        state = self.app["state"]
        state.config["speech"] = {"apiKey": "fake-no-provider-call"}
        ws = await self.connect()
        # This test isolates voice routing; HTTPS is checked by the live smoke.
        connection = next(iter(state.connections))
        connection.secure = True
        class Speech:
            def __init__(self, config, emit):
                self.emit = emit
            async def start(self):
                pass
            async def finish(self):
                await self.emit({"type": "voice.final", "text": "找到今天最新PDF并打开"})
                return "找到今天最新PDF并打开"
            async def cancel(self):
                pass
        with mock.patch("backend.speech.SpeechSession", Speech):
            for mode in ("transcribe", "thinking"):
                identity = "voice-" + mode
                request = {"type": "voice.start", "id": identity, "mode": "command" if mode == "thinking" else mode}
                if mode == "thinking":
                    request["taskMode"] = "agent"
                await ws.send_json(request)
                ready = await ws.receive_json(timeout=2)
                self.assertEqual(ready["type"], "voice.ready")
                await ws.send_json({"type": "voice.stop", "id": identity})
                result, events = await self.result(ws, identity)
                self.assertTrue(result["ok"])
                self.assertTrue(any(event.get("type") == "voice.final" for event in events))
                if mode == "transcribe":
                    self.assertEqual(result["data"]["decision"], "transcribed")
                    self.assertFalse(self.model.inputs)
                else:
                    self.assertEqual(result["data"]["decision"], "completed")
                    self.assertEqual(result["data"]["steps"][-1]["action"]["fileID"], "demo-pdf-a")
                    self.assertEqual(len(self.model.inputs), 2)
                self.assertIsNone(connection.voice)
                self.assertNotIn(identity, connection.runners)

    async def test_ordinary_commands_bypass_task_agent_and_unknown_modes_do_not_execute(self):
        ws = await self.connect()
        await ws.send_json({"type": "instruction", "id": "standard", "text": "打开 Safari"})
        result, events = await self.result(ws, "standard")
        self.assertTrue(result["ok"])
        self.assertFalse(self.model.inputs)
        self.assertFalse(any(event.get("type") == "task.progress" for event in events))
        self.assertEqual([call for call in self.app["state"].bridge.calls if call["op"] == "app.open"],
                         [{"op": "app.open", "appID": "com.apple.Safari"}])
        calls = len(self.app["state"].bridge.calls)
        await ws.send_json({"type": "instruction", "id": "bad-mode", "text": "打开 Safari", "taskMode": "unknown"})
        result, _ = await self.result(ws, "bad-mode")
        self.assertFalse(result["ok"])
        self.assertEqual(len(self.app["state"].bridge.calls), calls)

    async def test_thinking_answer_does_not_hold_input_queue_and_keeps_question_receipt(self):
        started, release = asyncio.Event(), asyncio.Event()
        async def model(payload):
            started.set()
            await release.wait()
            return {"decision": "reply", "message": "截图按⇧⌘3。", "actions": [], "finish": False}, {}
        self.app["state"].agent_model = model
        ws = await self.connect()
        await ws.send_json({"type": "instruction", "id": "qa-background", "text": "Mac怎么截图？", "taskMode": "agent"})
        await asyncio.wait_for(started.wait(), 1)
        await ws.send_json({"type": "command", "id": "read-while-thinking", "action": {"op": "volume.get"}})
        result, _ = await asyncio.wait_for(self.result(ws, "read-while-thinking"), .5)
        self.assertTrue(result["ok"])
        self.assertFalse(release.is_set())
        release.set()
        result, _ = await self.result(ws, "qa-background")
        self.assertEqual(result["data"]["question"], "Mac怎么截图？")
        self.assertEqual(result["data"]["kind"], "answer")
        self.assertFalse(result["data"]["steps"])

    async def test_manual_pointer_input_stops_pending_agent_without_waiting_for_model(self):
        started, stopped = asyncio.Event(), asyncio.Event()
        async def model(_payload):
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                stopped.set()
        self.app["state"].agent_model = model
        ws = await self.connect()
        await ws.send_json({"type": "instruction", "id": "manual-wins", "text": "帮我准备好查资料", "taskMode": "agent"})
        await asyncio.wait_for(started.wait(), 1)
        await ws.send_json({"type": "input", "action": {"op": "pointer.move", "dx": 1, "dy": 0}})
        result, _ = await asyncio.wait_for(self.result(ws, "manual-wins"), .5)
        self.assertEqual(result["data"]["decision"], "cancelled")
        self.assertTrue(stopped.is_set())
        self.assertTrue(any(action["op"] == "pointer.move" for action in self.app["state"].bridge.calls))
