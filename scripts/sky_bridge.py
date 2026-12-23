"""Qt adapter for the pinned Steelman-Labs OpenSkydive release."""
import json
import os
import socket
import subprocess
import sys
import time
import logging
from pathlib import Path

from PySide6.QtCore import Qt, QTimer
from PySide6.QtNetwork import QLocalServer
from PySide6.QtWidgets import QMessageBox
from open_skydive import app as sky


ROOT = Path.home() / ".palm-skydive"
LEASE_SECONDS = 8
PARENT = int(os.environ.get("ZHANGKONG_PARENT", "0"))


class BackgroundTray(sky.Tray):
    def show(self):
        # The parent owns the menu bar and process lifetime.
        pass


class BackgroundPanel(sky.Panel):
    def show(self):
        self.notices_window.setProperty("shown", True)

    def set_question(self, text, choices):
        super().set_question(text, choices)
        self.input_window.setProperty("shown", bool(text))



def local_only(settings):
    return (settings.openai_base_url.rstrip("/") == "http://127.0.0.1:18942/v1"
            and not settings.dexter_server_url and settings.openai_model == str(ROOT / "qwen"))


def model_online():
    try:
        with socket.create_connection(("127.0.0.1", 18942), timeout=0.12):
            return True
    except OSError:
        return False


class PhoneMicrophone(sky.Microphone):
    """The paired iPhone handles speech. Do not request the Mac microphone."""
    def request_permission(self):
        return []

    def start(self):
        self.error.emit("请在掌控手机页面按住说话")


class PalmApp(sky.App):
    def toggle_listening(self):
        self._panel.notify("请在手机的掌控页面选择电脑任务并按住说话")

    def prepare_model(self):
        self.model_process = None
        if model_online():
            return
        python = ROOT / "vision/bin/python"
        if not python.is_file() or not (ROOT / "qwen").is_dir():
            return
        # No command shell, network download, or API key in the argument list.
        env = dict(os.environ, HF_HUB_OFFLINE="1",
                   MLX_VLM_SERVER_API_KEY=self._settings.openai_api_key.get_secret_value())
        with (ROOT / "vision.log").open("ab") as log:
            self.model_process = subprocess.Popen(
                [str(python), "-m", "mlx_vlm.server", "--host", "127.0.0.1",
                 "--port", "18942", "--model", str(ROOT / "qwen"), "--log-level", "WARNING"],
                cwd=ROOT, env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=log)
        sky.QApplication.instance().aboutToQuit.connect(self.close_model)

    def close_model(self):
        if self.model_process and self.model_process.poll() is None:
            self.model_process.terminate()

    def check(self):
        if not local_only(self._settings):
            return "unsafe"
        if self._startup_error:
            return "permissions"
        if self.dialog or not self.available():
            return "busy"
        return "ready" if model_online() else "model_offline"

    def renew(self):
        self.expires = time.monotonic() + LEASE_SECONDS

    def expire(self):
        if self.expires and time.monotonic() >= self.expires:
            self.expires = None
            self.stop_phone()

    def stop_phone(self):
        if self.dialog:
            self.dialog.reject()
            self.result = "stopped"
        elif self.remote and self._run is self.remote:
            self.stop()
            self.result = "stopping"

    def maintain(self):
        try:
            os.kill(PARENT, 0)
        except ProcessLookupError:
            self.quit()
            return
        status = self.check()
        if status != getattr(self, "last_health", None):
            (ROOT / "zhangkong-status").write_text(f"{os.getpid()} {status}")
            self.last_health = status
        if status == "permissions" and self._startup_error.startswith("OpenSkydive needs"):
            with self._mac.adapter.permissions() as permissions:
                if not list(permissions.missing()) and self._mac.input_monitoring.granted():
                    (ROOT / "zhangkong-status").write_text(f"{os.getpid()} permissions_granted")
                    self.quit()
        if status == "model_offline" and self.model_process and self.model_process.poll() is not None:
            now = time.monotonic()
            if now >= getattr(self, "retry_after", 0):
                self.retry_after = now + 30
                self.prepare_model()

    def start(self):
        if not local_only(self._settings):
            raise RuntimeError("Only the local visual model and local desktop are supported")
        if PARENT:
            sky.QApplication.instance().setQuitOnLastWindowClosed(False)
        super().start()
        if not self._startup_error:
            self.prepare_model()
        self.expires = None
        self.watch = QTimer(self)
        self.watch.timeout.connect(self.expire)
        self.watch.start(500)
        if PARENT:
            self.health = QTimer(self)
            self.health.timeout.connect(self.maintain)
            self.health.start(2000)
        logging.info("Palm bridge ready, desktop enabled=%s", self._startup_error is None)
        self.owner = self.dialog = self.remote = None
        self.result = "unknown"
        self.server = QLocalServer(self)
        self.server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
        path = str(ROOT / "control.sock")
        # The upstream single-instance lock has already been acquired.
        QLocalServer.removeServer(path)
        self.server.newConnection.connect(self.accept_phone)
        if not self.server.listen(path):
            raise RuntimeError(self.server.errorString())

    def accept_phone(self):
        socket = self.server.nextPendingConnection()
        socket.setReadBufferSize(16384)
        socket.disconnected.connect(socket.deleteLater)
        QTimer.singleShot(2500, socket, socket.disconnectFromServer)

        def read():
            if not socket.canReadLine():
                return
            try:
                req = json.loads(bytes(socket.readLine()))
                status = self.command(req)
                if req["op"] != "status" or status != getattr(self, "last_status", None):
                    logging.info("Phone %s: %s", req["op"], status)
                    self.last_status = status
            except Exception:
                status = "error"
            socket.write(status.encode())
            socket.disconnectFromServer()

        socket.readyRead.connect(read)
        read()

    def available(self):
        return (self.idle() and not self._stopping and not self._closed
                and not self._listening and not self._endpoint.fragment)

    def command(self, req):
        self.expire()
        if req["op"] == "check":
            return self.check()
        key = (req["device"], req["task"])
        if not all(isinstance(part, str) and 0 < len(part) <= 128 for part in key):
            return "error"
        if key != self.owner:
            if req["op"] != "start":
                return "unknown"
            ready = self.check()
            if ready != "ready":
                return ready
            text = req.get("text")
            if not isinstance(text, str) or not 1 <= len(text.strip()) <= 2000:
                return "error"
            self.renew()
            self.owner = key
            self.remote = None
            self.result = "pending"
            box = self.dialog = QMessageBox()
            box.setWindowTitle("掌控 · 已配对手机请求操作电脑")
            box.setTextFormat(Qt.TextFormat.PlainText)
            box.setText("请核对手机任务\n\n" + text)
            box.setInformativeText("允许 OpenSkydive 读取屏幕并操作键鼠吗？视觉模型在这台 Mac 上运行。")
            box.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
            box.setDefaultButton(QMessageBox.StandardButton.No)

            def decide(code):
                if self.dialog is not box:
                    return
                self.dialog = None
                self.result = "declined"
                if (code == QMessageBox.StandardButton.Yes and self.expires
                        and time.monotonic() < self.expires and self.check() == "ready"):
                    try:
                        self.new_conversation()
                        self.submit(text)
                        self.remote = self._run
                        self.result = "running" if self.remote else "error"
                    except Exception:
                        if self._run is not None:
                            self.stop()
                        self.result = "error"

            box.finished.connect(decide)
            QTimer.singleShot(60000, box, box.reject)
            box.show()
            box.raise_()
            box.activateWindow()
        if req["op"] == "stop":
            self.stop_phone()
        elif req["op"] == "status" and self.expires:
            self.renew()
        run = self.remote
        if run:
            if self._run is run:
                if run.question_id:
                    return "question"
                return {"THINKING": "thinking", "ACTING": "acting"}.get(run.state.name, "running")
            if run in self._stopping:
                return "stopping"
            if self.result == "stopping":
                return "stopped"
            return {"DONE": "done", "ERROR": "error"}.get(run.state.name, "ended")
        return self.result


def lazy_transcriber(settings):
    # Text tasks must not wait for the optional desktop speech weights.
    backend = None

    def begin(utterance_id):
        nonlocal backend
        if backend is None:
            backend = sky.load_backend(settings.speech_backend, settings.speech_model)
        return backend(utterance_id)

    return sky.Transcriber(lambda: begin)


if __name__ == "__main__":
    sys.dont_write_bytecode = True
    os.umask(0o077)
    os.environ["NO_PROXY"] = os.environ["no_proxy"] = "localhost,127.0.0.1,::1"
    from sky_coordinates import LocalDesktop, local_prompt, local_schema
    if PARENT:
        sky.Panel = BackgroundPanel
        sky.Tray = BackgroundTray
    sky.Desktop = LocalDesktop
    sky.load_prompt = local_prompt
    sky.reply_schema = local_schema
    sky.Microphone = PhoneMicrophone
    sky.open_transcriber = lazy_transcriber
    sky.App = PalmApp
    if os.environ.get("ZHANGKONG_DESKTOP_CHECK") == "1":
        # Exercise the embedded interpreter and packaged imports before asking
        # the user for any desktop permissions. Do not start a desktop session.
        if not local_only(sky.Settings.load()):
            raise SystemExit(2)
        local_prompt()
        local_schema()
        raise SystemExit(0)
    sky.main()
