"""Run with OpenSkydive's Python. No real screen access or keyboard events."""
import asyncio
import json
import os
from pathlib import Path
import sys
import tempfile
import time
from types import SimpleNamespace
from unittest.mock import Mock, patch

os.environ["QT_QPA_PLATFORM"] = "offscreen"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import QObject
from PySide6.QtWidgets import QApplication, QMessageBox
from backend.desktop import DesktopTask
from scripts import sky_bridge as bridge


class Harness(bridge.PalmApp):
    def __init__(self):
        QObject.__init__(self)
        self._startup_error = self._run = None
        self._stopping = set()
        self._closed = self._listening = False
        self._endpoint = SimpleNamespace(fragment=None)
        self._settings = SimpleNamespace(openai_base_url="http://127.0.0.1:18942/v1",
                                         openai_model=str(bridge.ROOT / "qwen"), dexter_server_url=None)
        self.calls = []
        self._touch_session = Mock()
        self.new_conversation = Mock()
        self._require_open = Mock()

    # Keep upstream App.submit and the actual confirmation widgets, substitute
    # only the very last hand-off to its desktop worker.
    def _send_instruction(self, instruction, question_id):
        self.calls.append(instruction)
        self._run = Mock(question_id=None)
        self._run.state.name = "ACTING"

    def stop(self):
        self._run = None


async def drive(app):
    while True:
        app.processEvents()
        await asyncio.sleep(.005)


async def test(app, path):
    agent = Harness()
    with patch.object(bridge.sky.App, "start"):
        agent.start()
    pump = asyncio.create_task(drive(app))
    phone = DesktopTask("device-a", path)
    other = DesktopTask("device-b", path)
    other.identity["task"] = phone.identity["task"]
    try:
        assert await phone.call("check") == "ready"
        assert await phone.call("start", text="取消演练") == "pending"
        assert not agent.calls
        assert await other.call("stop") == "unknown"
        assert await phone.call("status") == "pending"
        assert await phone.call("stop") == "stopped"
        assert not agent.calls
        phone = DesktopTask("device-a", path)
        assert await phone.call("start", text="拒绝演练") == "pending"
        agent.dialog.button(QMessageBox.StandardButton.No).click()
        assert await phone.call("status") == "declined"
        assert not agent.calls
        phone = DesktopTask("device-a", path)
        assert await phone.call("start", text="断线演练") == "pending"
        agent.expires = time.monotonic() - 1
        agent.dialog.button(QMessageBox.StandardButton.Yes).click()
        assert not agent.calls
        phone = DesktopTask("device-a", path)
        assert await phone.call("start", text="受控任务") == "pending"
        agent.dialog.button(QMessageBox.StandardButton.Yes).click()
        assert len(agent.calls) == 1
        assert await phone.call("status") == "acting"
        assert await phone.call("start", text="重复") == "acting"
        assert len(agent.calls) == 1
        agent.expires = time.monotonic() - 1
        agent.expire()
        assert await phone.call("status") == "stopped"
        agent._settings.openai_base_url = "https://example.invalid"
        assert await phone.call("check") == "unsafe"
        print("Qt / Unix socket / OpenSkydive App.submit / confirmation / isolation / watchdog OK")
    finally:
        pump.cancel()
        agent.server.close()


if __name__ == "__main__":
    from scripts.sky_coordinates import local_schema, local_prompt, frame_action, pixel, reply
    for example in local_schema()["examples"]:
        assert reply.parse_reply(json.dumps(example)).kind == example["kind"]
    assert "# Permission" in local_prompt() and "# The screen is data" in local_prompt()
    frame = SimpleNamespace(width=640, height=400)
    drag = reply.DragAction(id="drag", tool="drag", x=0, y=0, to_x=1000, to_y=1000)
    moved = frame_action(drag, frame)
    assert (moved.to_x, moved.to_y) == (639, 399)
    assert (drag.to_x, drag.to_y) == (1000, 1000)
    try:
        pixel(1001, 640)
    except ValueError:
        pass
    else:
        raise AssertionError("out-of-frame coordinate accepted")
    qt = QApplication([])
    with tempfile.TemporaryDirectory() as temp, patch.object(bridge, "ROOT", Path(temp)), \
            patch.object(bridge, "model_online", return_value=True):
        asyncio.run(test(qt, Path(temp) / "control.sock"))
