"""中文手机控 Mac 的独立本地双端口服务。"""
import argparse
import asyncio
import collections
import errno
import json
import logging
import math
from pathlib import Path
import socket
import subprocess
import sys
import time
from urllib.parse import urlsplit

from aiohttp import web, WSMsgType
from .auth import AuthStore, AuthError, atomic_json
from .bridge import NativeBridge, DryRunBridge
from .network import LOOPBACK, NetworkAddresses, address_reader, bonjour_hostname
from .tls import LiveTLS, prepare_fixed_tls, prepare_tls

PRODUCT_NAME = "掌控"
# 父进程据此显示可恢复的端口冲突提示，不依赖日志/退出事件的到达顺序。
PORT_IN_USE_EXIT_CODE = 69
DEFAULT_CONFIG = {"ai": {"provider": "deepseek", "baseURL": "https://api.deepseek.com/v1", "model": "deepseek-flash", "apiKey": ""}, "speech": {"provider": "aliyun", "model": "qwen3-asr-flash-realtime", "apiKey": ""}, "allowShell": False}
MAX_FRAME = 256 * 1024


def read_config(path):
    if not path.exists():
        atomic_json(path, DEFAULT_CONFIG)
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict) or not isinstance(raw.get("ai", {}), dict) or not isinstance(raw.get("speech", {}), dict):
        raise ValueError("模型设置格式错误，未覆盖原设置")
    # Unknown settings are retained on disk, never forwarded to a phone.
    return raw


def speech_configured(config):
    return bool(config.get("speech", {}).get("apiKey", "").strip())


def failure(message):
    return {"ok": False, "message": message, "data": {}, "verification": "unverified"}


def clean_result(value):
    if not isinstance(value, dict) or not isinstance(value.get("ok"), bool):
        return failure("Mac 返回了无效的执行结果")
    return {"ok": value["ok"], "message": str(value.get("message", "")), "data": value.get("data", {}) if isinstance(value.get("data", {}), dict) else {}, "verification": "verified" if value.get("verification") == "verified" else "unverified"}


class State:
    def __init__(self, data_dir, web_root, bridge, network, http_port, https_port, fixed_host, fixed_certificate):
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.web_root = Path(web_root).resolve()
        self.config = read_config(self.data_dir / "config.json")
        self.auth = AuthStore(self.data_dir)
        self.bridge = bridge
        self.network = network
        self.network_updating = False
        self.fixed_host = fixed_host
        self.fixed_certificate = fixed_certificate
        self.http_port, self.https_port = http_port, https_port
        self.paused = False
        self.connections = set()
        self.requests = collections.defaultdict(collections.OrderedDict)
        self.seen_ids = collections.defaultdict(set)
        self.shutdown_event = asyncio.Event()

    def emit_status(self):
        self.bridge.emit({"event": "status", "paused": self.paused, "devices": self.auth.public_devices(), "connected": bool(self.connections)})

    def emit_ready(self, copy_pair=False, fixed_pair=False):
        host = None if self.network_updating else self.network.host
        http = https = ""
        if host:
            display_host = f"[{host}]" if ":" in host else host
            http = f"http://{display_host}:{self.http_port}"
            https = f"https://{display_host}:{self.https_port}"
        fixed_https = f"https://{self.fixed_host}:{self.https_port}" if https and self.fixed_host else ""
        pairing_fragment = "/#pair=" + self.auth.code
        self.bridge.emit({
            "event": "ready", "httpURL": http, "httpsURL": https,
            "pairURL": https + pairing_fragment if https else "",
            "certificateURL": http + "/ca.crt" if http else "",
            "fixedHTTPSURL": fixed_https,
            "fixedPairURL": fixed_https + pairing_fragment if fixed_https else "",
            "fixedCertificateURL": http + "/fixed-ca.crt" if fixed_https else "",
            "pin": self.auth.pin if https else "", "dataDir": str(self.data_dir),
            "copyPair": bool(https and copy_pair and not fixed_pair),
            "copyFixedPair": bool(fixed_https and copy_pair and fixed_pair),
        })

    async def control(self, value):
        try:
            kind = value.get("type")
            if kind == "shutdown":
                self.shutdown_event.set()
            elif kind == "reload":
                self.config = read_config(self.data_dir / "config.json")
            elif kind in ("rotate-pair", "copy-pair"):
                if not self.network.host or self.network_updating:
                    return
                fixed_pair = value.get("fixed") is True
                if fixed_pair and not self.fixed_host:
                    return
                if kind == "rotate-pair" or not self.auth.available:
                    self.auth.rotate()
                self.emit_ready(copy_pair=kind == "copy-pair", fixed_pair=fixed_pair)
            elif kind == "pause" and isinstance(value.get("paused"), bool):
                self.paused = value["paused"]
                if self.paused:
                    self.bridge.emit({"event": "release-input"})
                    for connection in list(self.connections):
                        connection.cancelled.update(connection.active_ids)
                        await connection.cancel_voice("Mac 已暂停控制，语音已取消")
                await asyncio.gather(*(c.send({"type": "paused", "paused": self.paused}) for c in self.connections))
            elif kind == "revoke" and isinstance(value.get("deviceID"), str):
                device_id = value["deviceID"]
                self.auth.revoke(device_id)
                for connection in list(self.connections):
                    if connection.device_id == device_id:
                        connection.cancelled.update(connection.active_ids)
                        await connection.cancel_voice("设备已被撤销")
                        await connection.ws.close(code=4003, message="设备已撤销".encode())
            self.emit_status()
        except Exception:
            self.bridge.emit({"event": "error", "message": "本地设置或设备管理操作失败，请检查新应用数据目录"})


@web.middleware
async def boundary(request, handler):
    state = request.app["state"]
    try:
        parsed = urlsplit("//" + request.host)
        hostname, port = parsed.hostname, parsed.port
    except ValueError:
        raise web.HTTPForbidden(text="主机地址不正确")
    known_host = hostname is not None and (hostname in ("localhost", state.fixed_host) or hostname in state.network.ips)
    if not known_host or parsed.username is not None or parsed.password is not None or parsed.path or (port is not None and not 1 <= port <= 65535):
        raise web.HTTPForbidden(text="拒绝未知主机地址")
    origin = request.headers.get("Origin")
    expected = request.scheme + "://" + request.host
    if origin is not None and origin != expected:
        raise web.HTTPForbidden(text="只接受同源请求")
    if request.path == "/ws" and origin != expected:
        raise web.HTTPForbidden(text="WebSocket 需要同源网页发起")
    try:
        return await handler(request)
    except web.HTTPException:
        raise
    except (ValueError, AuthError) as error:
        return web.json_response({"ok": False, "message": str(error)}, status=400)
    except Exception:
        logging.exception("本地请求处理失败")
        return web.json_response({"ok": False, "message": "本地服务处理失败，请查看 Mac 状态"}, status=500)


async def api_status(request):
    state = request.app["state"]
    return web.json_response({"name": PRODUCT_NAME, "version": 1, "pairingAvailable": state.auth.available, "speechConfigured": speech_configured(state.config), "https": request.secure})


async def api_pair(request):
    state = request.app["state"]
    try:
        value = await request.json()
        if not isinstance(value, dict):
            raise AuthError("配对请求格式不正确")
        result = state.auth.pair(value.get("code"), value.get("deviceName", "我的手机"), request.remote or "unknown")
    except (ValueError, AuthError) as error:
        return web.json_response({"ok": False, "message": str(error)}, status=429 if "频繁" in str(error) else 400)
    state.emit_status()
    response = web.json_response(result)
    response.headers["Cache-Control"] = "no-store"
    return response


async def certificate(request):
    state = request.app["state"]
    fixed = request.path == "/fixed-ca.crt"
    path = state.fixed_certificate if fixed else state.data_dir / "tls" / "ca.crt"
    if path is None or not path.is_file():
        raise web.HTTPNotFound(text="本次本地 CA 证书尚未生成")
    response = web.FileResponse(path)
    response.headers["Content-Type"] = "application/x-x509-ca-cert"
    filename = "ZhangKong-Fixed-CA.crt" if fixed else "ZhangKong-CA.crt"
    response.headers["Content-Disposition"] = f'attachment; filename="{filename}"'
    return response


async def static_file(request):
    root = request.app["state"].web_root
    raw = request.match_info.get("path", "") or "index.html"
    path = (root / raw).resolve()
    if root not in path.parents or not path.is_file() or path.name.startswith("."):
        raise web.HTTPNotFound(text="找不到页面")
    response = web.FileResponse(path)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "same-origin"
    response.headers["Content-Security-Policy"] = "default-src 'self'; connect-src 'self' wss: ws:; img-src 'self' data:; style-src 'self'; script-src 'self'; worker-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'"
    if path.name in ("index.html", "sw.js"):
        response.headers["Cache-Control"] = "no-cache"
    return response


class Connection:
    def __init__(self, state, ws, device_id, secure):
        self.state, self.ws, self.device_id, self.secure = state, ws, device_id, secure
        self.queue = asyncio.Queue(maxsize=128)
        self.cancelled = set()
        self.active_ids = set()
        self.voice = None
        self.apps = []
        self.worker = None
        self.answer_task = None

    async def send(self, value):
        if not self.ws.closed:
            try:
                await self.ws.send_json(value)
            except (ConnectionError, RuntimeError):
                pass

    def allowed(self):
        return not self.state.paused and self.device_id in self.state.auth.devices and not self.ws.closed

    async def native(self, action, request_id=None):
        if not self.allowed():
            return failure("Mac 已暂停控制或设备已被撤销")
        if request_id is not None and request_id in self.cancelled:
            return failure("已取消，尚未执行的步骤不会继续")
        from .planner import validate_action
        normalized = validate_action(action, self.apps)
        result = clean_result(await self.state.bridge.call(normalized))
        if normalized.get("op") == "apps.list" and result["ok"]:
            self.apps = result["data"].get("apps", [])
        return result

    def reserve(self, request_id):
        if not isinstance(request_id, str) or not request_id or len(request_id) > 128:
            return False, failure("请求 ID 需要 1 至 128 个字符")
        records = self.state.requests[self.device_id]
        if request_id in records:
            return False, records[request_id] or failure("此请求正在处理中，不会重复执行")
        seen = self.state.seen_ids[self.device_id]
        if request_id in seen:
            return False, failure("此请求已处理；旧回执已释放，不会重复执行")
        if len(seen) >= 32768:
            return False, failure("本设备会话请求数已达上限，请在 Mac 撤销设备后重新配对")
        if len(records) >= 512:
            # In-flight reservations are never evicted; reject on capacity.
            completed = next((key for key, value in records.items() if value is not None), None)
            if completed is None:
                return False, failure("待处理请求过多，请稍后再试")
            records.pop(completed)
        records[request_id] = None
        seen.add(request_id)
        self.active_ids.add(request_id)
        return True, None

    async def result(self, request_id, value, start):
        output = dict(clean_result(value), type="result", id=request_id, timing={"totalMs": round((time.monotonic() - start) * 1000)})
        if isinstance(request_id, str) and request_id in self.state.requests[self.device_id]:
            # Keep the complete fresh result inline, with a bounded retained replay receipt.
            encoded = json.dumps(output, ensure_ascii=False).encode()
            self.state.requests[self.device_id][request_id] = output if len(encoded) <= 8192 else failure("此请求已执行；较大回执未缓存，不会重复执行")
        self.active_ids.discard(request_id)
        self.cancelled.discard(request_id)
        await self.send(output)

    async def enqueue(self, value, reserved=False):
        request_id = value.get("id")
        if value.get("type") != "input" and not reserved:
            ok, previous = self.reserve(request_id)
            if not ok:
                await self.send(dict(previous, type="result", id=request_id))
                return
        if value.get("type") == "instruction":
            from . import questions

            text = value.get("text")
            question = questions.split_question(text) if isinstance(text, str) and len(text) <= 16000 else None
            if question is not None and questions.route(question)[0] == "answer":
                start = time.monotonic()
                if self.answer_task and not self.answer_task.done():
                    await self.result(request_id, failure("上一条提问仍在回答中，请稍后再问。"), start)
                else:
                    # A text-only answer never touches the Mac action queue.
                    self.answer_task = asyncio.create_task(self.answer_question(question, request_id, start))
                return
        try:
            self.queue.put_nowait(value)
        except asyncio.QueueFull:
            if value.get("type") != "input":
                await self.result(request_id, failure("操作队列已满，请稍后重试"), time.monotonic())
            else:
                await self.send({"type": "error", "message": "手势发送过快，请重新连接"})
                await self.ws.close(code=4008)

    async def context(self):
        results = await asyncio.gather(*(self.native({"op": op}) for op in ("apps.list", "apps.front", "volume.get")))
        self.apps = results[0].get("data", {}).get("apps", [])
        front = results[1].get("data", {}).get("app")
        context = {}
        if front:
            context["frontApp"] = front
        volume = results[2].get("data", {}).get("value")
        if volume is not None:
            context["volume"] = volume
        return context

    async def answer_question(self, question, request_id, start):
        from . import questions

        cancelled = failure("本次提问已取消，尚未执行电脑操作")
        if request_id in self.cancelled or not self.allowed():
            await self.result(request_id, cancelled, start)
            return
        try:
            plan = await questions.answer(question, self.state.config)
            result = {
                "ok": True, "message": plan["message"],
                "data": {"decision": plan["decision"], "question": question},
                "verification": "unverified",
            }
        except Exception:
            logging.exception("语音问答失败")
            result = failure("回答失败，请检查模型设置后再试。")
        if request_id in self.cancelled or not self.allowed():
            result = cancelled
        await self.result(request_id, result, start)

    async def question_plan(self, question, request_id):
        from . import questions

        kind, value = questions.route(question)
        if kind == "clarify":
            return questions.reply("clarify", value)
        if kind == "lookup":
            result = await self.native({"op": value}, request_id)
            return questions.read_reply(value, result)
        if kind == "action":
            context = await self.context()
            return questions.action_plan(value, self.apps, context)
        return await questions.answer(value, self.state.config)

    async def instruction(self, value):
        from . import planner, questions

        request_id = value["id"]
        text = value.get("text")
        if not isinstance(text, str) or not text.strip() or len(text) > 16000:
            return failure("请输入 1 至 16000 个字符的指令")
        question = questions.split_question(text)
        data = {}
        if question is None:
            context = await self.context()
            # Context supplied by phones is never treated as trusted executable state.
            if request_id in self.cancelled or not self.allowed():
                return failure("指令已取消，尚未执行")
            plan = await planner.plan(text, self.apps, context, self.state.config)
        else:
            data["question"] = question
            plan = await self.question_plan(question, request_id)
            if request_id in self.cancelled or not self.allowed():
                return failure("本次提问已取消，尚未执行电脑操作")

        return await self.execute_plan(plan, request_id, data)

    async def execute_plan(self, plan, request_id, data):
        from . import planner
        plan = planner.validate_plan(plan, self.apps, local_input=plan.get("source") == "local")
        await self.send(dict(plan, type="plan", id=request_id))
        if plan["decision"] != "execute":
            data["decision"] = plan["decision"]
            return {"ok": True, "message": plan["message"] or "请补充指令", "data": data, "verification": "unverified"}

        steps = plan["steps"]
        verified = bool(steps)
        results = []
        data["steps"] = results
        for index, action in enumerate(steps):
            result = await self.native(action, request_id)
            results.append(result)
            verified = verified and result.get("verification") == "verified"
            await self.send({"type": "step", "id": request_id, "index": index, "result": result})
            if not result["ok"]:
                return dict(result, data=data)
        return {"ok": True, "message": plan["message"] or "操作已完成", "data": data, "verification": "verified" if verified else "unverified"}

    async def work(self):
        while True:
            value = await self.queue.get()
            request_id, kind, start = value.get("id"), value.get("type"), time.monotonic()
            try:
                if not self.allowed() or request_id in self.cancelled:
                    result = failure("操作已取消或 Mac 已暂停控制")
                elif kind in ("command", "input"):
                    result = await self.native(value.get("action"), request_id)
                elif kind == "instruction":
                    result = await self.instruction(value)
                elif kind == "settings.get":
                    result = {"ok": True, "message": "已读取本设备设置", "data": {"settings": self.state.auth.get_settings(self.device_id)}, "verification": "verified"}
                elif kind == "settings.put":
                    self.state.auth.put_settings(self.device_id, value.get("settings"))
                    result = {"ok": True, "message": "本设备设置已保存", "data": {"settings": self.state.auth.get_settings(self.device_id)}, "verification": "verified"}
                else:
                    result = failure("暂不支持这个消息类型")
            except asyncio.CancelledError:
                raise
            except (ValueError, TypeError, KeyError) as error:
                result = failure(str(error) or "指令格式不正确")
            except Exception:
                logging.exception("操作失败")
                result = failure("执行失败，请检查模型配置、辅助功能权限或 Mac 日志")
            finally:
                self.queue.task_done()
            if kind != "input":
                await self.result(request_id, result, start)
            elif not result["ok"]:
                await self.send(dict(result, type="error"))

    async def cancel_voice(self, message="语音已取消"):
        voice, self.voice = self.voice, None
        if voice is None:
            return
        voice["cancelled"] = True
        timer = voice.get("timer")
        if timer and timer is not asyncio.current_task():
            timer.cancel()
        task = voice.get("task")
        if task and task is not asyncio.current_task():
            task.cancel()
        try:
            await voice["session"].cancel()
        except Exception:
            pass
        await self.result(voice["id"], failure(message), voice["start"])

    def accept_voice_task(self, mode):
        return mode == "standard"

    async def check_voice_task(self, mode):
        return None

    async def start_voice(self, value):
        request_id = value.get("id")
        if self.voice is not None:
            await self.send({"type": "voice.error", "id": request_id, "message": "已有录音，请先结束或取消"})
            return
        ok, previous = self.reserve(request_id)
        if not ok:
            await self.send(dict(previous, type="result", id=request_id))
            return
        if value.get("taskMode") is not None and (value.get("mode", "command") != "command"
                or not self.accept_voice_task(value.get("taskMode"))):
            await self.result(request_id, failure("该连接或录音模式不支持此类任务"), time.monotonic())
            return
        if not self.secure or not self.allowed() or not speech_configured(self.state.config) or value.get("mode", "command") not in ("command", "dictate", "transcribe"):
            await self.result(request_id, failure("语音需要 HTTPS、有效语音 Key 及 Mac 恢复控制"), time.monotonic())
            return
        from .speech import SpeechSession
        voice = {"id": request_id, "mode": value.get("mode", "command"), "taskMode": value.get("taskMode"), "ready": False, "cancelled": False, "finishing": False, "start": time.monotonic(), "bytes": 0}
        async def on_event(event):
            if self.voice is voice and not voice["cancelled"]:
                await self.send(dict(event, id=request_id))
        voice["session"] = SpeechSession(self.state.config.get("speech", {}), on_event)
        self.voice = voice
        async def lifetime():
            try:
                await asyncio.sleep(60)
                if self.voice is voice:
                    await self.cancel_voice("录音已超过 60 秒，已取消；请分段重录")
            except asyncio.CancelledError:
                pass
        voice["timer"] = asyncio.create_task(lifetime())
        async def begin():
            try:
                problem = await self.check_voice_task(voice["taskMode"])
                if self.voice is not voice or voice["cancelled"]:
                    return
                if problem:
                    await self.cancel_voice(problem["message"])
                    return
                await voice["session"].start()
                if self.voice is voice and not voice["cancelled"]:
                    voice["ready"] = True
                    await self.send({"type": "voice.ready", "id": request_id})
            except asyncio.CancelledError:
                pass
            except Exception as error:
                await self.cancel_voice("语音连接失败：" + str(error))
        voice["task"] = asyncio.create_task(begin())

    async def finish_voice(self, value):
        voice = self.voice
        if voice is None or value.get("id") != voice["id"]:
            return
        if not voice["ready"] or voice["finishing"]:
            return
        voice["finishing"] = True
        async def finish():
            try:
                text = await voice["session"].finish()
                if self.voice is not voice or voice["cancelled"] or not self.allowed():
                    return
                self.voice = None
                voice["timer"].cancel()
                if not isinstance(text, str) or not text.strip():
                    await self.result(voice["id"], failure("没有识别到完整语音，请重试"), voice["start"])
                    return
                if voice["mode"] == "transcribe":
                    # 确认模式只返回最终文字，不进入模型规划或电脑操作队列。
                    await self.result(voice["id"], {
                        "ok": True, "message": "转写完成，等待你确认后执行",
                        "data": {"decision": "transcribed", "text": text},
                        "verification": "unverified",
                    }, voice["start"])
                    return
                message = {"type": "instruction", "id": voice["id"], "text": text}
                if voice["taskMode"] is not None:
                    message["taskMode"] = voice["taskMode"]
                if voice["mode"] == "dictate":
                    message = {"type": "command", "id": voice["id"], "action": {"op": "keyboard.text", "text": text}}
                await self.enqueue(message, reserved=True)
            except asyncio.CancelledError:
                pass
            except Exception as error:
                await self.cancel_voice("语音结束失败：" + str(error))
        voice["task"] = asyncio.create_task(finish())

    async def receive(self, value):
        if not isinstance(value, dict):
            await self.send({"type": "error", "message": "消息必须是 JSON 对象"})
            return
        kind = value.get("type")
        if kind == "cancel":
            request_id = value.get("id")
            if isinstance(request_id, str) and request_id in self.active_ids:
                self.cancelled.add(request_id)
        elif kind == "voice.prepare":
            configured = speech_configured(self.state.config)
            await self.send({"type": "voice.prepared", "ready": self.secure and configured and self.allowed(), "speechConfigured": configured, "message": "语音配置已就绪，开始后连接识别服务" if self.secure and configured else "请使用 HTTPS 并在 Mac 配置语音 Key"})
        elif kind == "voice.start":
            await self.start_voice(value)
        elif kind == "voice.stop":
            await self.finish_voice(value)
        elif kind == "voice.cancel":
            if isinstance(value.get("id"), str) and value["id"] in self.active_ids:
                self.cancelled.add(value["id"])
            if self.voice and value.get("id") == self.voice["id"]:
                await self.cancel_voice()
        elif kind in ("command", "input", "instruction", "settings.get", "settings.put"):
            await self.enqueue(value)
        else:
            await self.send({"type": "error", "message": "暂不支持这个消息类型"})

    async def binary(self, data):
        voice = self.voice
        if not voice or not voice["ready"] or voice["finishing"] or not self.allowed():
            await self.send({"type": "voice.error", "message": "请等待语音准备就绪后发送录音"})
            return
        if len(data) > 65536 or len(data) % 2:
            await self.cancel_voice("录音帧格式不正确，需要 PCM16LE 单声道数据")
            return
        voice["bytes"] += len(data)
        if voice["bytes"] > 16000 * 2 * 60:
            await self.cancel_voice("录音超过 60 秒上限，已取消")
            return
        try:
            await voice["session"].send_audio(data)
        except Exception as error:
            await self.cancel_voice("录音发送失败：" + str(error))


async def websocket(request):
    state = request.app["state"]
    ws = web.WebSocketResponse(max_msg_size=MAX_FRAME, heartbeat=25, receive_timeout=None)
    if len(state.connections) >= 32:
        raise web.HTTPServiceUnavailable(text="连接数量已达上限，请断开不用的设备")
    await ws.prepare(request)
    connection = None
    try:
        first = await asyncio.wait_for(ws.receive(), 8)
        if first.type != WSMsgType.TEXT:
            await ws.close(code=4001, message="请先认证".encode())
            return ws
        value = json.loads(first.data)
        device_id = state.auth.authenticate(value.get("token")) if isinstance(value, dict) and value.get("type") == "auth" else None
        if device_id is None:
            await ws.close(code=4001, message="认证失败，请重新配对".encode())
            return ws
        connection_type = request.app.get("connection_factory", Connection)
        connection = connection_type(state, ws, device_id, request.secure)
        state.connections.add(connection)
        state.emit_status()
        status, apps = await asyncio.gather(state.bridge.call({"op": "status"}), state.bridge.call({"op": "apps.list"}))
        connection.apps = apps.get("data", {}).get("apps", [])
        await connection.send({"type": "welcome", "version": 1, "host": {"name": socket.gethostname()}, "permissions": status.get("data", {}).get("permissions", {"accessibility": False}), "apps": connection.apps, "speechConfigured": speech_configured(state.config), "deviceID": device_id, "paused": state.paused})
        connection.worker = asyncio.create_task(connection.work())
        async for message in ws:
            if message.type == WSMsgType.TEXT:
                try:
                    await connection.receive(json.loads(message.data))
                except (ValueError, TypeError):
                    await connection.send({"type": "error", "message": "消息格式不正确"})
            elif message.type == WSMsgType.BINARY:
                await connection.binary(message.data)
            elif message.type in (WSMsgType.ERROR, WSMsgType.CLOSE, WSMsgType.CLOSED):
                break
    except (asyncio.TimeoutError, ValueError):
        await ws.close(code=4001, message="认证超时或格式错误".encode())
    finally:
        if connection is not None:
            # Release ownership synchronously before any cancellable cleanup await.
            connection.cancelled.update(connection.active_ids)
            tasks = [task for task in (connection.worker, connection.answer_task) if task is not None]
            for task in tasks:
                task.cancel()
            for request_id in list(connection.active_ids):
                state.requests[device_id][request_id] = failure("上次连接在操作中断开；请检查电脑，不会自动重试")
            state.connections.discard(connection)
            state.bridge.emit({"event": "release-input"})
            state.emit_status()
            try:
                await asyncio.shield(connection.cancel_voice("连接已断开，语音已取消"))
                if tasks:
                    await asyncio.gather(*tasks, return_exceptions=True)
            except asyncio.CancelledError:
                pass
    return ws


def create_app(data_dir, web_root, bridge=None, network=None, http_port=18892, https_port=18893, *, fixed_host=None, fixed_certificate=None, connection_factory=None):
    app = web.Application(middlewares=[boundary], client_max_size=MAX_FRAME + 4096)
    state = State(data_dir, web_root, bridge or DryRunBridge(), network or NetworkAddresses("127.0.0.1", LOOPBACK), http_port, https_port, fixed_host, fixed_certificate)
    app["state"] = state
    if connection_factory is not None:
        app["connection_factory"] = connection_factory
    app.router.add_get("/api/status", api_status)
    app.router.add_post("/api/pair", api_pair)
    app.router.add_get("/ca.crt", certificate)
    app.router.add_get("/fixed-ca.crt", certificate)
    app.router.add_get("/ws", websocket)
    app.router.add_get("/{path:.*}", static_file)
    async def startup(_app):
        await state.bridge.start(state.control)
    async def shutdown(_app):
        for connection in list(state.connections):
            await connection.ws.close(code=1001, message="服务正在退出".encode())
    async def cleanup(_app):
        state.bridge.emit({"event": "release-input"})
        await state.bridge.close()
    app.on_startup.append(startup)
    app.on_shutdown.append(shutdown)
    app.on_cleanup.append(cleanup)
    return app


async def monitor_network(state, read, tls, interval=2):
    """Keep advertised addresses, accepted hosts, and the live certificate in sync."""
    while True:
        await asyncio.sleep(interval)
        try:
            network = await asyncio.to_thread(read)
            if network == state.network and not state.network_updating:
                continue
            if network.ips != state.network.ips:
                if not state.network_updating:
                    state.network_updating = True
                    state.emit_ready()
                tls.current, _ = await asyncio.to_thread(prepare_tls, state.data_dir, network.ips)
            if network.host and network.host != state.network.host:
                state.auth.rotate()
            state.network = network
            state.network_updating = False
            state.emit_ready()
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
            if not state.network_updating:
                state.network_updating = True
                state.emit_ready()
            logging.warning("无法更新局域网地址，稍后重试：%s", type(error).__name__)


async def serve(args):
    read = address_reader(args.advertise_host, args.bind)
    network = read()
    context, _cert = prepare_tls(args.data_dir, network.ips)
    fixed_host = bonjour_hostname() if args.advertise_host is None and args.bind == "0.0.0.0" else None
    fixed_context = fixed_certificate = None
    if fixed_host:
        try:
            fixed_context, fixed_certificate = prepare_fixed_tls(args.data_dir, fixed_host)
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
            logging.warning("固定链接证书未能准备好，保留局域网 IP 入口：%s", type(error).__name__)
            fixed_host = None
    tls = LiveTLS(context, fixed_host, fixed_context)
    bridge = DryRunBridge(writer=sys.stdout) if args.dry_run else NativeBridge()
    from .task_connection import create_task_app
    app = create_task_app(args.data_dir, args.web_root, bridge, simulated=args.dry_run, network=network,
                          http_port=args.http_port, https_port=args.https_port,
                          fixed_host=fixed_host, fixed_certificate=fixed_certificate)
    state = app["state"]
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    watcher = None
    try:
        await web.TCPSite(runner, args.bind, args.http_port).start()
        await web.TCPSite(runner, args.bind, args.https_port, ssl_context=tls.listener).start()
        state.emit_ready()
        state.emit_status()
        watcher = asyncio.create_task(monitor_network(state, read, tls))
        await state.shutdown_event.wait()
    finally:
        if watcher is not None:
            watcher.cancel()
            await asyncio.gather(watcher, return_exceptions=True)
        await runner.cleanup()


def main():
    parser = argparse.ArgumentParser(description=PRODUCT_NAME)
    parser.add_argument("--data-dir", type=Path, default=Path.home() / "Library/Application Support/PhoneMacRebuild")
    parser.add_argument("--web-root", type=Path, default=Path(__file__).resolve().parent.parent / "phone")
    parser.add_argument("--bind", default="0.0.0.0")
    parser.add_argument("--advertise-host")
    parser.add_argument("--http-port", "--port", type=int, default=18892)
    parser.add_argument("--https-port", "--tls-port", type=int, default=18893)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    logging.basicConfig(stream=sys.stderr, level=logging.INFO, format="%(levelname)s %(message)s")
    try:
        asyncio.run(serve(args))
    except KeyboardInterrupt:
        pass
    except OSError as error:
        if error.errno != errno.EADDRINUSE:
            logging.exception("服务未能启动")
            print(json.dumps({"event": "error", "message": "本机服务启动失败，请检查本机日志"}, ensure_ascii=False), flush=True)
            return 1
        message = "连接端口被占用，可能有另一个掌控正在运行。请先退出另一个版本，再点击重新启动。"
        logging.error(message)
        print(json.dumps({"event": "error", "message": message}, ensure_ascii=False), flush=True)
        return PORT_IN_USE_EXIT_CODE
    except Exception:
        logging.exception("服务未能启动")
        print(json.dumps({"event": "error", "message": "新服务启动失败；请检查 18892/18893 端口及新数据目录，不要修改旧版"}, ensure_ascii=False), flush=True)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
