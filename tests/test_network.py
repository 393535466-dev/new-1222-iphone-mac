import asyncio
import json
from pathlib import Path
import ssl
import tempfile
import unittest
from urllib.parse import urlsplit

from aiohttp.test_utils import TestServer

from backend.bridge import DryRunBridge
from backend.network import LOOPBACK, NetworkAddresses, lan_addresses
from backend.server import create_app, monitor_network
from backend.tls import LiveTLS, prepare_fixed_tls, prepare_tls


class NetworkTests(unittest.IsolatedAsyncioTestCase):
    def test_wifi_wins_over_ethernet_and_virtual_networks(self):
        interfaces = """en0: flags=8863<UP,BROADCAST,RUNNING> mtu 1500
\tinet 10.0.0.20 netmask 0xffffff00
\tstatus: active
en1: flags=8863<UP,BROADCAST,RUNNING> mtu 1500
\tinet 192.168.1.20 netmask 0xffffff00
\tstatus: active
utun7: flags=8051<UP,POINTOPOINT,RUNNING,MULTICAST> mtu 9000
\tinet 172.19.0.1 --> 172.19.0.1 netmask 0xfffffffc
en2: flags=8863<UP,BROADCAST,RUNNING> mtu 1500
\tinet 192.168.9.20 netmask 0xffffff00
\tstatus: inactive
"""
        network = lan_addresses(interfaces, "en1")
        self.assertEqual(network.host, "192.168.1.20")
        self.assertEqual(network.ips, LOOPBACK | {"10.0.0.20", "192.168.1.20"})
        self.assertEqual(lan_addresses(interfaces[interfaces.index("utun7:"):], "en1"), NetworkAddresses(None, LOOPBACK))

    async def test_switch_network_updates_live_https_and_pair_links(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            old, new = "192.168.31.65", "192.168.1.227"
            initial = NetworkAddresses(old, LOOPBACK | {old})
            current = [initial]
            context, ca = prepare_tls(root, initial.ips)
            original_ca = ca.read_bytes()
            trust = ssl.create_default_context(cafile=str(ca))
            fixed_host = 'zhangkong-test.local'
            fixed_context, fixed_ca = prepare_fixed_tls(root, fixed_host)
            fixed_trust = ssl.create_default_context(cafile=str(fixed_ca))
            tls = LiveTLS(context, fixed_host, fixed_context)
            bridge = DryRunBridge()
            app = create_app(root, root, bridge, network=initial, fixed_host=fixed_host, fixed_certificate=fixed_ca)
            state = app["state"]
            server = TestServer(app, scheme="https")
            await server.start_server(ssl=tls.listener)
            state.https_port = server.port
            state.emit_ready()
            monitor = asyncio.create_task(monitor_network(state, lambda: current[0], tls, interval=0.02))

            async def request(ip, host=None, pair_code=None, path='/api/status'):
                # Loopback is only the transport. Verify the literal LAN IP in
                # TLS and in the HTTP Host header, as a phone browser would.
                certificate_trust = fixed_trust if ip == fixed_host else trust
                reader, writer = await asyncio.open_connection("127.0.0.1", server.port, ssl=certificate_trust, server_hostname=ip)
                try:
                    address = f"Host: {host or ip}:{server.port}\r\nConnection: close\r\n"
                    if pair_code is None:
                        writer.write(f"GET {path} HTTP/1.1\r\n{address}\r\n".encode())
                    else:
                        body = json.dumps({"code": pair_code, "deviceName": "测试手机"}).encode()
                        headers = f"POST /api/pair HTTP/1.1\r\n{address}Content-Type: application/json\r\nContent-Length: {len(body)}\r\n\r\n"
                        writer.write(headers.encode() + body)
                    await writer.drain()
                    raw = await asyncio.wait_for(reader.read(), 3)
                    header, body = raw.split(b"\r\n\r\n", 1)
                    return int(header.split(b" ", 2)[1]), body
                finally:
                    writer.close()
                    await asyncio.wait_for(writer.wait_closed(), 3)

            async def switch_to(network):
                current[0] = network
                while state.network != network or state.network_updating:
                    await asyncio.sleep(0.01)
                return next(e for e in reversed(bridge.events) if e["event"] == "ready")

            try:
                self.assertEqual((await request(old))[0], 200)
                self.assertEqual((await request(fixed_host))[0], 200)
                self.assertEqual(await request(old, path='/fixed-ca.crt'), (200, fixed_ca.read_bytes()))
                first_fixed = bridge.events[0]['fixedHTTPSURL']
                consumed = state.auth.code
                status, body = await request(fixed_host, pair_code=consumed)
                self.assertEqual(status, 200)
                paired = json.loads(body)
                await state.control({"type": "copy-pair"})
                copied = next(e for e in reversed(bridge.events) if e["event"] == "ready")
                self.assertTrue(copied["copyPair"])
                self.assertNotEqual(urlsplit(copied["pairURL"]).fragment, "pair=" + consumed)
                await state.control({'type': 'copy-pair', 'fixed': True})
                copied = next(e for e in reversed(bridge.events) if e['event'] == 'ready')
                self.assertTrue(copied['copyFixedPair'])
                self.assertEqual(urlsplit(copied['fixedPairURL']).hostname, fixed_host)

                disconnected = await asyncio.wait_for(switch_to(NetworkAddresses(None, LOOPBACK)), 5)
                self.assertEqual(disconnected["pairURL"], "")
                self.assertEqual(disconnected["httpsURL"], "")

                ready = await asyncio.wait_for(switch_to(NetworkAddresses(new, LOOPBACK | {new})), 5)
                self.assertEqual(urlsplit(ready["pairURL"]).hostname, new)
                self.assertEqual(urlsplit(ready["certificateURL"]).hostname, new)
                self.assertEqual(urlsplit(ready["httpsURL"]).port, server.port)
                self.assertEqual((await request(new))[0], 200)
                self.assertEqual(ready['fixedHTTPSURL'], first_fixed)
                self.assertEqual((await request(fixed_host))[0], 200)
                self.assertEqual((await request(fixed_host, host='unrelated.local'))[0], 403)
                self.assertEqual((await request(new, host=old))[0], 403)
                with self.assertRaises(ssl.SSLCertVerificationError):
                    await request(old)
                self.assertEqual(ca.read_bytes(), original_ca)
                self.assertEqual(state.auth.authenticate(paired["token"]), paired["deviceID"])
            finally:
                monitor.cancel()
                await asyncio.gather(monitor, return_exceptions=True)
                await server.close()
