"""Real TLS, pairing, WebSocket and Unix sockets, with no live screen or speech."""
import asyncio
import json
from pathlib import Path
import ssl
import tempfile
import unittest
from unittest.mock import patch, AsyncMock

from aiohttp import TCPConnector
from aiohttp.test_utils import TestClient, TestServer

from backend.bridge import DryRunBridge
from backend.desktop import DesktopTask
from backend.task_connection import create_task_app
from backend.tls import prepare_tls


class Speech:
    def __init__(self, config, emit):
        self.emit = emit

    async def start(self):
        pass

    async def send_audio(self, data):
        await self.emit({"type": "voice.partial", "text": "打开"})

    async def finish(self):
        text = "在测试页面搜索 GitHub Actions"
        await self.emit({"type": "voice.final", "text": text})
        return text

    async def cancel(self):
        pass


class DesktopTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.path = self.root / "s"
        self.requests = []
        self.stopped = asyncio.Event()
        self.stages = ["pending"]
        self.check = "ready"
        self.local = await asyncio.start_unix_server(self.handle, path=str(self.path))
        context, ca = prepare_tls(self.root / "tls", {"127.0.0.1", "::1"})
        self.bridge = DryRunBridge()
        self.model = AsyncMock()
        app = create_task_app(self.root / "data", self.root / "web", self.bridge, model=self.model)
        self.state = app["state"]
        self.state.desktop_factory = self.runner
        self.state.config["speech"]["apiKey"] = "fake-provider-no-network"
        server = TestServer(app, scheme="https")
        await server.start_server(ssl=context)
        self.client = TestClient(server, connector=TCPConnector(ssl=ssl.create_default_context(cafile=str(ca))))
        await self.client.start_server()
        self.ws = await self.connect()

    async def asyncTearDown(self):
        await self.client.close()
        self.local.close()
        await self.local.wait_closed()
        self.tmp.cleanup()

    def runner(self, device):
        runner = DesktopTask(device, self.path)
        runner.interval = 0.02
        return runner

    async def connect(self):
        pair = self.state.auth.pair(self.state.auth.code, "自动化测试")
        ws = await self.client.ws_connect("/ws", origin=str(self.client.make_url("/")).rstrip("/"))
        await ws.send_json({"type": "auth", "token": pair["token"]})
        welcome = await ws.receive_json(timeout=3)
        self.assertTrue(welcome["capabilities"]["desktop"])
        self.device = pair["deviceID"]
        return ws

    async def handle(self, reader, writer):
        try:
            msg = json.loads(await reader.readline())
            self.requests.append(msg)
            if msg["op"] == "check":
                status = self.check
            elif msg["op"] == "stop":
                status = "stopped"
                self.stopped.set()
            else:
                status = self.stages.pop(0) if len(self.stages) > 1 else self.stages[0]
            writer.write(status.encode("ascii"))
            await writer.drain()
        finally:
            writer.close()
            await writer.wait_closed()

    async def submit(self, identity="task", text="打开 Safari", ws=None):
        await (ws or self.ws).send_json({"type": "instruction", "id": identity, "taskMode": "desktop", "text": text})

    async def event(self, kind="result", ws=None):
        while True:
            msg = await (ws or self.ws).receive_json(timeout=3)
            if msg["type"] == kind:
                return msg

    async def test_voice_only_final_transcript_once(self):
        self.stages = ["pending", "thinking", "acting", "question", "done"]
        with patch("backend.speech.SpeechSession", Speech):
            start = {"type": "voice.start", "id": "voice", "mode": "command", "taskMode": "desktop"}
            await self.ws.send_json(start)
            await self.event("voice.ready")
            await self.ws.send_bytes(b"\x01\x00" * 320)
            await self.event("voice.partial")
            self.assertFalse(any(x["op"] == "start" for x in self.requests))
            for _ in range(2):
                await self.ws.send_json({"type": "voice.stop", "id": "voice"})
            for stage in ("pending", "thinking", "acting", "question"):
                self.assertEqual((await self.event("desktop.progress"))["stage"], stage)
            result = await self.event()
            self.assertTrue(result["ok"])
            self.assertEqual(result["verification"], "unverified")
            await self.ws.send_json(start)
            self.assertEqual((await self.event())["data"]["status"], "done")
        starts = [x for x in self.requests if x["op"] == "start"]
        self.assertEqual([x["text"] for x in starts], ["在测试页面搜索 GitHub Actions"])
        self.assertEqual(starts[0]["device"], self.device)
        self.assertNotEqual(starts[0]["task"], "voice")
        self.model.assert_not_awaited()
        self.assertFalse(any(x["op"] in {"keyboard.text", "app.open"} for x in self.bridge.calls))

    async def test_stop_during_confirmation_and_global_exclusion(self):
        await self.submit()
        self.assertEqual((await self.event("desktop.progress"))["stage"], "pending")
        self.state.auth.rotate()
        other = await self.connect()
        await self.submit("other", ws=other)
        self.assertFalse((await self.event(ws=other))["ok"])
        await self.ws.send_json({"type": "cancel", "id": "task"})
        self.assertEqual((await self.event())["data"]["status"], "stopped")
        self.assertTrue(self.stopped.is_set())
        self.assertEqual(sum(x["op"] == "start" for x in self.requests), 1)
        self.assertEqual(len({x["task"] for x in self.requests}), 1)

    async def test_offline_preflight_does_not_connect_speech_provider(self):
        self.check = "model_offline"
        await self.ws.send_json({"type": "desktop.check"})
        self.assertFalse((await self.event("desktop.ready"))["ready"])
        with patch("backend.speech.SpeechSession", Speech), patch.object(Speech, "start", new_callable=AsyncMock) as start:
            await self.ws.send_json({"type": "voice.start", "id": "test", "taskMode": "desktop", "mode": "command"})
            self.assertFalse((await self.event())["ok"])
            start.assert_not_awaited()
        self.assertTrue(all(x["op"] == "check" for x in self.requests))

    async def test_disconnect_while_running_stops(self):
        self.stages = ["running"]
        await self.submit()
        await self.event("desktop.progress")
        await self.ws.close()
        await asyncio.wait_for(self.stopped.wait(), 2)

    async def test_silent_phone_stops_even_when_socket_is_open(self):
        with patch.object(DesktopTask, "phone_timeout", 0.10):
            await self.submit()
            await self.event("desktop.progress")
            for _ in range(5):
                await asyncio.sleep(.035)
                await self.ws.send_json({"type": "desktop.heartbeat", "id": "task"})
            self.assertFalse(self.stopped.is_set())
            self.assertEqual((await self.event())["data"]["status"], "stopped")
            self.assertTrue(self.stopped.is_set())

    async def test_pause_stops(self):
        await self.submit()
        await self.event("desktop.progress")
        self.state.paused = True
        self.assertEqual((await self.event())["data"]["status"], "stopped")
        self.assertTrue(self.stopped.is_set())

    async def test_manual_input_stops(self):
        await self.submit()
        await self.event("desktop.progress")
        await self.ws.send_json({"type": "command", "id": "manual", "action": {"op": "app.open", "appID": "com.apple.Safari"}})
        await asyncio.wait_for(self.stopped.wait(), 2)

    async def test_unsupported_combinations_and_unsafe_targets_are_closed(self):
        connection = next(iter(self.state.connections))
        for field, target, value in (("secure", connection, False), ("task_simulated", self.state, True),
                                     ("task_preview", self.state, True)):
            with patch.object(target, field, value):
                await self.submit(field)
                self.assertFalse((await self.event())["ok"])
        await self.ws.send_json({"type": "voice.start", "id": "dictation", "mode": "dictate", "taskMode": "desktop"})
        self.assertFalse((await self.event())["ok"])
        await self.submit("empty", " ")
        self.assertFalse((await self.event())["ok"])
        self.assertFalse(self.requests)
        for status in ("busy", "permissions", "unsafe", "model_offline", "unknown"):
            self.check = status
            await self.submit(status)
            self.assertFalse((await self.event())["ok"])
        self.assertTrue(all(x["op"] == "check" for x in self.requests))
        self.assertFalse(any(x["op"] == "app.open" for x in self.bridge.calls))

    async def test_denial_and_lost_ack_never_replay(self):
        self.stages = ["declined"]
        await self.submit()
        self.assertFalse((await self.event())["ok"])
        await self.submit()
        self.assertEqual((await self.event())["data"]["status"], "declined")
        self.stages = ["unknown"]
        await self.submit("lost")
        self.assertFalse((await self.event())["ok"])
        self.assertEqual(sum(x["op"] == "start" for x in self.requests), 2)
        self.assertTrue(self.stopped.is_set())

    async def auto(self, identity, text):
        await self.ws.send_json({"type": "instruction", "id": identity, "taskMode": "auto", "text": text})

    async def test_auto_fast_path_skips_context_and_model_even_without_desktop(self):
        self.check = "permissions"
        self.bridge.calls.clear()
        await self.auto("quick", "请帮我打开 Safari 好吗？")
        self.assertTrue((await self.event())["ok"])
        self.assertEqual(self.bridge.calls, [{"op": "app.open", "appID": "com.apple.Safari"}])
        await self.auto("safe", "不要点击网页里的按钮")
        self.assertEqual((await self.event())["data"]["decision"], "clarify")
        self.assertEqual(len(self.bridge.calls), 1)
        self.assertFalse(self.requests)
        self.model.assert_not_awaited()

    async def test_auto_voice_one_final_one_desktop_no_keyboard(self):
        self.stages = ["pending", "done"]
        with patch("backend.speech.SpeechSession", Speech):
            await self.ws.send_json({"type":"voice.start","id":"one","mode":"command","taskMode":"auto"})
            await self.event("voice.ready")
            await self.ws.send_bytes(b"\x01\x00" * 160)
            await self.event("voice.partial")
            self.assertFalse(self.requests)
            for _ in range(2):
                await self.ws.send_json({"type":"voice.stop","id":"one"})
            self.assertEqual((await self.event("desktop.progress"))["stage"], "pending")
            self.assertEqual((await self.event())["data"]["status"], "done")
        self.assertEqual([x["text"] for x in self.requests if x["op"] == "start"], ["在测试页面搜索 GitHub Actions"])
        self.model.assert_not_awaited()
        self.assertFalse(any(x["op"] == "keyboard.text" for x in self.bridge.calls))

    async def test_auto_handoff_only_original_text_no_replay(self):
        self.model.return_value = ({"decision":"desktop","actions":[],"finish":False}, {})
        self.stages = ["pending","declined"]
        text = "将浏览器最左边那个栏目展开"
        for _ in range(2):
            await self.auto("vis", text)
            self.assertEqual((await self.event())["data"]["status"], "declined")
        self.assertEqual(self.model.await_count, 1)
        self.assertEqual([x["text"] for x in self.requests if x["op"]=="start"], [text])

    async def test_auto_never_falls_back_to_typing_on_permission_failure(self):
        self.check = "permissions"
        await self.auto("blocked", "点击页面里的搜索框")
        self.assertEqual((await self.event())["data"]["status"], "permissions")
        self.assertFalse(any(x["op"] == "keyboard.text" for x in self.bridge.calls))
        self.model.assert_not_awaited()
