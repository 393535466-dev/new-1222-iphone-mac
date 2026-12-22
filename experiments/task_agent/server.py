"""Run the opt-in, separate-port task preview without replacing the installed app."""
import argparse
import asyncio
import json
from pathlib import Path
import shutil
import signal
import ssl
import sys
import threading

from aiohttp import web
from backend.auth import atomic_json
from backend.bridge import DryRunBridge
from backend.network import address_reader, bonjour_hostname
from backend.task_connection import create_task_app
from .demo import APPS, DemoComputer
from .live import NativeTaskBridge

ROOT = Path(__file__).resolve().parents[2]


class PreviewBridge(DryRunBridge):
    def __init__(self):
        super().__init__()
        self.apps = [dict(app, running=True, active=index == 0) for index, app in enumerate(APPS)]

    def emit(self, event):
        self.events.append(event)
        del self.events[:-32]

    async def call(self, action, timeout=10):
        result = await super().call(action, timeout)
        del self.calls[:-32]
        return result


def preview_app(data_dir, web_root, config, *, model=None, network=None, port=18953, hostname=None, live=False, bridge=None):
    if live and bridge is None:
        raise ValueError("实控测试必须提供原生操作桥接。")
    async def demo_computer(value):
        return DemoComputer(value.get("scenario", "normal"))
    app = create_task_app(data_dir, web_root, bridge or PreviewBridge(), model=model,
                          computer_factory=None if live else demo_computer, preview=True, simulated=not live,
                          network=network, https_port=port, fixed_host=hostname)
    app["state"].config = {"ai": dict(config.get("ai", {})), "speech": dict(config.get("speech", {}))}
    return app


async def serve(args):
    source_config = args.config.expanduser().resolve()
    if not source_config.is_file():
        raise SystemExit("找不到已有服务设置，请先在掌控中配置模型和语音。")
    data = args.data_dir.resolve()
    if data == source_config.parent or source_config.parent in data.parents:
        raise SystemExit("演练数据必须与现用掌控数据分开。")
    data.mkdir(parents=True, exist_ok=True, mode=0o700)
    config = json.loads(source_config.read_text())
    if not isinstance(config, dict):
        raise SystemExit("现用模型设置格式错误。")
    hostname = bonjour_hostname()
    if not hostname:
        raise SystemExit("没有取得这台 Mac 的固定名称。")
    tls = source_config.parent / "tls/bonjour" / hostname
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(tls / "server.crt", tls / "server.key")
    web_root = data / "web"
    # Use the product's actual UI and assets, including all four panels. No
    # second phone layout to keep in sync. Preview behavior comes from welcome.
    shutil.copytree(ROOT / "phone", web_root, dirs_exist_ok=True)
    for name in ("preview.mjs", "preview.css"):
        (web_root / name).unlink(missing_ok=True)
    read_network = address_reader(None, "0.0.0.0")
    bridge = NativeTaskBridge(args.native_helper, config.get("weChatSendShortcut", "returnKey")) if args.live else None
    app = preview_app(data, web_root, config, network=read_network(), port=args.port, hostname=hostname,
                      live=args.live, bridge=bridge)
    state = app["state"]
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)
    def ready(rotate=False):
        if rotate:
            state.auth.rotate()
        info = {"url": "https://%s:%d/" % (hostname, args.port),
                "pairURL": "https://%s:%d/#pair=%s" % (hostname, args.port, state.auth.code),
                "pin": state.auth.pin, "expiresInSeconds": 300, "mode": "live" if args.live else "simulation",
                "localURL": "http://127.0.0.1:%d/" % args.http_port}
        atomic_json(data / "preview-ready.json", info)
        print(json.dumps(info, ensure_ascii=False), flush=True)
    def console():
        for line in sys.stdin:
            if line.strip() == "pair":
                loop.call_soon_threadsafe(ready, True)
            elif line.strip() == "quit":
                loop.call_soon_threadsafe(stop.set)
    async def network_watch():
        while True:
            await asyncio.sleep(2)
            try:
                state.network = await asyncio.to_thread(read_network)
            except (OSError, ValueError):
                pass
    watcher = None
    try:
        await web.TCPSite(runner, "0.0.0.0", args.port, ssl_context=context).start()
        # Desktop visual QA only; the phone uses HTTPS.
        await web.TCPSite(runner, "127.0.0.1", args.http_port).start()
        ready()
        threading.Thread(target=console, daemon=True).start()
        watcher = asyncio.create_task(network_watch())
        await stop.wait()
    finally:
        if watcher:
            watcher.cancel()
            await asyncio.gather(watcher, return_exceptions=True)
        await runner.cleanup()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--data-dir", type=Path, required=True)
    parser.add_argument("--config", type=Path, default=Path("~/Library/Application Support/PhoneMacRebuild/config.json"))
    parser.add_argument("--port", type=int, default=18953)
    parser.add_argument("--http-port", type=int, default=18952)
    parser.add_argument("--live", action="store_true", help="启用独立的 Mac 实控测试桥接")
    parser.add_argument("--native-helper", type=Path, default=ROOT / "build/agent-preview/掌控思考测试.app")
    asyncio.run(serve(parser.parse_args()))
