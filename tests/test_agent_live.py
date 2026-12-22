import asyncio
import json
from pathlib import Path
import tempfile
import time
import unittest
from aiohttp.test_utils import TestClient, TestServer

from backend.task_agent import AgentRunner
from experiments.task_agent.demo import APPS
from backend.task_computer import LiveComputer
from experiments.task_agent.live import NativeTaskBridge
from experiments.task_agent.server import preview_app

SEARCH = {"op": "files.search", "folder": "downloads", "extension": "txt", "period": "all", "query": ""}


class Bridge:
    def __init__(self):
        self.calls = []
        self.missing_date = False
    async def call(self, action):
        self.calls.append(dict(action))
        data = {}
        if action["op"] == "apps.list":
            data = {"apps": APPS}
        elif action["op"] == "apps.front":
            data = {"app": APPS[0]}
        elif action["op"] == "volume.get":
            data = {"value": 0.5, "muted": False}
        elif action["op"] == "files.dates":
            data = {"entries": [{"path": path, "added": None if self.missing_date else time.time()}
                                for path in action["paths"]]}
        return {"ok": True, "message": "已接收", "data": data, "verification": "unverified"}


class LiveTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.bridge = Bridge()
        self.computer = await LiveComputer(self.bridge, {"downloads": self.root}).prepare()
    async def asyncTearDown(self):
        self.temp.cleanup()

    async def test_search_open_uses_observed_id_without_exposing_local_paths(self):
        target = self.root / "测试文件.txt"
        target.write_text("fixture")
        (self.root / "script.command").write_text("not executable")
        result = await self.computer.perform(SEARCH)
        self.assertTrue(result["ok"])
        self.assertFalse(result["simulated"])
        self.assertNotIn(str(self.root), json.dumps(result))
        self.assertEqual(len(result["data"]["files"]), 1)
        identity = result["data"]["files"][0]["id"]
        opened = await self.computer.perform({"op": "files.open", "fileID": identity})
        self.assertTrue(opened["ok"])
        self.assertEqual(self.bridge.calls[-1], {"op": "file.open", "path": str(target.resolve())})
        self.assertNotIn(str(self.root), json.dumps(self.computer.records))

    async def test_changed_file_or_symlink_is_not_opened(self):
        target = self.root / "测试.txt"
        target.write_text("first")
        result = await self.computer.perform(SEARCH)
        identity = result["data"]["files"][0]["id"]
        target.write_text("changed contents")
        self.assertFalse((await self.computer.perform({"op": "files.open", "fileID": identity}))["ok"])
        self.assertFalse(any(call["op"] == "file.open" for call in self.bridge.calls))
        target.unlink()
        target.symlink_to("/etc/hosts")
        result = await self.computer.perform(SEARCH)
        self.assertEqual(result["data"]["files"], [])

    async def test_missing_timestamp_and_overflow_do_not_claim_newest(self):
        (self.root / "文件.txt").write_text("fixture")
        self.bridge.missing_date = True
        self.assertFalse((await self.computer.perform(SEARCH))["ok"])
        self.bridge.missing_date = False
        for index in range(501):
            (self.root / ("%d.txt" % index)).write_text("")
        self.assertFalse((await self.computer.perform(SEARCH))["ok"])
        self.assertFalse(self.computer.known_files)

    async def test_live_task_has_restricted_tools_and_real_receipts(self):
        (self.root / "测试.txt").write_text("fixture")
        inputs = []
        async def model(payload):
            inputs.append(json.loads(json.dumps(payload)))
            action = SEARCH if not payload["observations"] else {
                "op": "files.open", "fileID": payload["observations"][0]["result"]["data"]["files"][0]["id"]}
            return {"decision": "act", "message": "处理", "actions": [action],
                    "finish": bool(payload["observations"])}, {}
        async def emit(event):
            pass
        result = await AgentRunner(self.computer, model, emit).run("找今天最新的txt并打开")
        self.assertTrue(result["ok"])
        self.assertFalse(result["data"]["simulated"])
        self.assertEqual(inputs[0]["environment"], "live")
        self.assertIn("keyboard.text", inputs[0]["allowedOps"])
        self.assertIn("volume.set", inputs[0]["allowedOps"])
        self.assertNotIn("dialog.send", inputs[0]["allowedOps"])
        self.assertNotIn("keyboard.key", inputs[0]["allowedOps"])
        self.assertNotIn(str(self.root), json.dumps(inputs))
        self.assertEqual(len(result["data"]["steps"]), 2)

    async def test_existing_common_commands_and_queries_keep_the_local_fast_path(self):
        async def no_model(_payload):
            raise AssertionError("简单指令不应请求模型")
        async def emit(_event):
            pass
        for text, operation in [("复制", "system.key"), ("帮我把音量调到百分之三十", "volume.set"),
                                ("输入你好", "keyboard.text"), ("发送", "dialog.send"), ("回车", "keyboard.key")]:
            computer = await LiveComputer(self.bridge).prepare()
            result = await AgentRunner(computer, no_model, emit).run(text)
            self.assertTrue(result["ok"], result["message"])
            self.assertEqual(result["data"]["metrics"]["modelCalls"], 0)
            self.assertEqual(result["data"]["steps"][0]["action"]["op"], operation)
        computer = await LiveComputer(self.bridge).prepare()
        result = await AgentRunner(computer, no_model, emit).run("当前音量是多少？")
        self.assertEqual(result["data"]["kind"], "answer")
        self.assertIn("50%", result["message"])

    async def test_cancelled_inflight_operation_remains_unknown_in_receipt(self):
        began = asyncio.Event()
        async def slow(action):
            began.set()
            await asyncio.Event().wait()
        self.bridge.call = slow
        task = asyncio.create_task(self.computer.perform({"op": "app.open", "appID": "com.apple.Safari"}))
        await began.wait()
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(len(self.computer.records), 1)
        self.assertFalse(self.computer.records[0]["result"]["ok"])
        self.assertIn("结果未知", self.computer.records[0]["result"]["message"])


class NativeLifecycleTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_helper_starts_through_public_server_and_is_reaped_on_close(self):
        source = Path(__file__).resolve().parents[1]
        helper = source / "build/agent-preview/掌控思考测试.app"
        if not helper.is_dir():
            self.skipTest("实控辅助程序尚未编译")
        bridge = NativeTaskBridge(helper)
        with tempfile.TemporaryDirectory() as temporary:
            client = TestClient(TestServer(preview_app(Path(temporary), source / "phone", {}, live=True, bridge=bridge)))
            await client.start_server()
            try:
                response = await client.get("/api/status")
                self.assertEqual(response.status, 200)
                result = await bridge.call({"op": "status"})
                self.assertTrue(result["ok"])
                self.assertIn("accessibility", result["data"]["permissions"])
                self.assertIsNone(bridge.process.returncode)
                apps = await bridge.call({"op": "apps.list"}, timeout=3)
                self.assertTrue(apps["ok"], apps["message"])
                self.assertGreater(len(apps["data"]["apps"]), 0)
                # A frame larger than a pipe buffer must drain without blocking
                # the event loop or interleaving another request's JSON bytes.
                replies = await asyncio.gather(
                    bridge.call({"op": "configure", "padding": "x" * 131072}),
                    bridge.call({"op": "status"}))
                self.assertTrue(all(reply["ok"] for reply in replies))
                oversized = await bridge.call({"op": "configure", "padding": "x" * 1048576})
                self.assertFalse(oversized["ok"])
                self.assertFalse(bridge.pending)
            finally:
                await client.close()
            self.assertEqual(bridge.process.returncode, 0)
            self.assertFalse(bridge.pending)
            self.assertFalse(bridge.ipc.exists())
