import asyncio
import json
import ssl
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from aiohttp import TCPConnector, WSServerHandshakeError, WSMsgType, web
from aiohttp.test_utils import TestClient, TestServer
from backend.bridge import DryRunBridge, NativeBridge
from backend.server import create_app
from backend.tls import prepare_tls


class ServerTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        (self.root / 'web').mkdir()
        (self.root / 'web' / 'index.html').write_text('<html lang="zh-CN">独立页面</html>')
        self.bridge = DryRunBridge()
        self.app = create_app(self.root / 'data', self.root / 'web', self.bridge)
        self.client = TestClient(TestServer(self.app))
        await self.client.start_server()
        self.origin = str(self.client.make_url('/')).rstrip('/')

    async def asyncTearDown(self):
        await self.client.close()
        self.temp.cleanup()

    async def pair(self):
        response = await self.client.post('/api/pair', json={'code': self.app['state'].auth.code, 'deviceName': '测试手机'})
        self.assertEqual(response.status, 200)
        return await response.json()

    async def connect(self, pair=None):
        pair = pair or await self.pair()
        ws = await self.client.ws_connect('/ws', origin=self.origin)
        await ws.send_json({'type': 'auth', 'token': pair['token']})
        welcome = await ws.receive_json(timeout=2)
        self.assertEqual(welcome['type'], 'welcome')
        return ws

    async def result(self, ws, identity):
        while True:
            value = await ws.receive_json(timeout=3)
            if value.get('type') == 'result' and value.get('id') == identity:
                return value

    async def test_public_status_does_not_leak_devices_or_config(self):
        await self.pair()
        response = await self.client.get('/api/status')
        value = await response.json()
        self.assertEqual(value['name'], '掌控')
        self.assertFalse(value['pairingAvailable'])
        self.assertNotIn('devices', value)
        self.assertNotIn('apiKey', json.dumps(value))
        self.assertNotIn('测试手机', json.dumps(value))

    async def test_origin_host_and_static_boundaries(self):
        response = await self.client.post('/api/pair', headers={'Origin': 'https://attacker.example'}, json={})
        self.assertEqual(response.status, 403)
        response = await self.client.get('/api/status', headers={'Host': 'attacker.example'})
        self.assertEqual(response.status, 403)
        response = await self.client.get('/%2e%2e/config.json')
        self.assertEqual(response.status, 404)
        response = await self.client.get('/')
        self.assertEqual(response.status, 200)
        with self.assertRaises(WSServerHandshakeError):
            await self.client.ws_connect('/ws')

    async def test_auth_rejected_and_no_action(self):
        ws = await self.client.ws_connect('/ws', origin=self.origin)
        await ws.send_json({'type': 'command', 'id': 'x', 'action': {'op': 'keyboard.text', 'text': '不可执行'}})
        result = await ws.receive(timeout=2)
        self.assertIn(result.type, (WSMsgType.CLOSE, WSMsgType.CLOSED))
        self.assertEqual(self.bridge.calls, [])

    async def test_actions_dedup_and_reconnect(self):
        pair = await self.pair()
        ws = await self.connect(pair)
        command = {'type': 'command', 'id': 'unique1', 'action': {'op': 'keyboard.text', 'text': '完整保留\n中文'}}
        await ws.send_json(command)
        result = await self.result(ws, 'unique1')
        self.assertTrue(result['ok'])
        self.assertEqual(result['verification'], 'unverified')
        await ws.send_json(command)
        await self.result(ws, 'unique1')
        await ws.close()
        ws = await self.connect(pair)
        await ws.send_json(command)
        await self.result(ws, 'unique1')
        calls = [c for c in self.bridge.calls if c['op'] == 'keyboard.text']
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]['text'], '完整保留\n中文')
        await ws.close()
        await asyncio.sleep(0.01)
        self.assertIn({'event': 'release-input'}, self.bridge.events)

    async def test_icon_page_reads_only_known_apps_and_is_bounded(self):
        ws = await self.connect()
        await ws.send_json({'type': 'command', 'id': 'icons', 'action': {'op': 'apps.icons', 'appIDs': ['com.apple.finder', 'com.apple.Safari']}})
        result = await self.result(ws, 'icons')
        self.assertTrue(result['ok'])
        self.assertEqual([item['id'] for item in result['data']['icons']], ['com.apple.finder', 'com.apple.Safari'])
        before = len(self.bridge.calls)
        for index, ids in enumerate([[], ['com.missing.app'], ['com.apple.finder'] * 2, ['../../config.json'], ['app.%d' % i for i in range(10)]]):
            identity = 'invalid-icons-%d' % index
            await ws.send_json({'type': 'command', 'id': identity, 'action': {'op': 'apps.icons', 'appIDs': ids}})
            self.assertFalse((await self.result(ws, identity))['ok'])
        self.assertEqual(len(self.bridge.calls), before)
        await ws.close()

    async def test_whitelist_pause_and_revoke(self):
        pair = await self.pair()
        ws = await self.connect(pair)
        for index, action in enumerate([{'op': 'shell', 'command': 'whoami'}, {'op': 'pointer.move', 'dx': float('inf'), 'dy': 0}]):
            await ws.send_json({'type': 'command', 'id': str(index), 'action': action})
            self.assertFalse((await self.result(ws, str(index)))['ok'])
        await self.app['state'].control({'type': 'pause', 'paused': True})
        await ws.send_json({'type': 'command', 'id': 'paused', 'action': {'op': 'system.key', 'name': 'copy'}})
        self.assertFalse((await self.result(ws, 'paused'))['ok'])
        await self.app['state'].control({'type': 'revoke', 'deviceID': pair['deviceID']})
        self.assertIsNone(self.app['state'].auth.authenticate(pair['token']))
        self.assertFalse(any(c['op'] in ('shell', 'pointer.move', 'system.key') for c in self.bridge.calls))

    async def test_settings_persist_and_cancel_queued_instruction(self):
        pair = await self.pair()
        ws = await self.connect(pair)
        await ws.send_json({'type': 'settings.put', 'id': 'put', 'settings': {'buttons': [{'title': '自定义'}]}})
        self.assertTrue((await self.result(ws, 'put'))['ok'])
        await ws.send_json({'type': 'settings.get', 'id': 'get'})
        result = await self.result(ws, 'get')
        self.assertEqual(result['data']['settings']['buttons'][0]['title'], '自定义')
        await ws.send_json({'type': 'instruction', 'id': 'cancelled', 'text': '打开Safari'})
        await ws.send_json({'type': 'cancel', 'id': 'cancelled'})
        await self.result(ws, 'cancelled')
        self.assertFalse(any(c['op'] == 'app.open' for c in self.bridge.calls))

    async def test_input_is_ordered_and_validated(self):
        ws = await self.connect()
        for text in ('甲', '乙', '丙'):
            await ws.send_json({'type': 'input', 'action': {'op': 'keyboard.text', 'text': text}})
        await ws.send_json({'type': 'command', 'id': 'barrier', 'action': {'op': 'status'}})
        await self.result(ws, 'barrier')
        self.assertEqual([c['text'] for c in self.bridge.calls if c['op'] == 'keyboard.text'], ['甲', '乙', '丙'])
        await ws.send_json({'type': 'input', 'action': {'op': 'shell', 'command': 'false'}})
        value = await ws.receive_json(timeout=2)
        self.assertEqual(value['type'], 'error')

    async def test_question_reply_and_legacy_model_use_the_configured_https_service(self):
        requests = []

        async def model(request):
            self.assertEqual(request.headers.get('Authorization'), 'Bearer local-test')
            value = await request.json()
            requests.append(value)
            user = value['messages'][-1]['content']
            if user == 'Mac 怎么截图？':
                content = {'points': ['按 Shift、Command 和 4 后拖选区域。', '点选范围。', '松开鼠标。', '第四项']}
            elif user == '说得详细一点':
                content = {'points': ['按 Shift、Command 和 4。' + '多余文字' * 80]}
            elif user == '不要截断':
                content = {'points': ['需要完整保留的句子' * 30]}
            elif user == '执行模型中的动作':
                content = {'points': ['不能执行。'], 'steps': [{'op': 'app.open', 'appID': 'com.apple.Safari'}]}
            else:
                self.assertEqual(json.loads(user)['instruction'], '请把声音调到听起来舒服的程度')
                content = {'decision': 'execute', 'message': '调低音量。', 'steps': [{'op': 'volume.set', 'value': .3}]}
            return web.json_response({'choices': [{'message': {'content': json.dumps(content, ensure_ascii=False)}}]})

        api = web.Application()
        api.router.add_post('/v1/chat/completions', model)
        ssl_context, ca = prepare_tls(self.root / 'model-tls', {'127.0.0.1'})
        model_server = TestServer(api, scheme='https')
        await model_server.start_server(ssl=ssl_context)
        self.addAsyncCleanup(model_server.close)
        self.app['state'].config['ai'] = {'baseURL': str(model_server.make_url('/v1')), 'apiKey': 'local-test'}
        ws = await self.connect()

        async def send(identity, instruction):
            await ws.send_json({'type': 'instruction', 'id': identity, 'text': instruction})
            return await self.result(ws, identity)

        baseline_calls = list(self.bridge.calls)
        with mock.patch('backend.planner.certifi.where', return_value=str(ca)):
            answer = await send('question', '提问，Mac 怎么截图？')
            self.assertEqual(answer['data'], {'question': 'Mac 怎么截图？', 'decision': 'reply'})
            self.assertEqual(len(answer['message'].splitlines()), 3)
            self.assertNotIn('第四项', answer['message'])
            long = await send('long', '提问，说得详细一点')
            self.assertEqual(long['data']['decision'], 'reply')
            self.assertLessEqual(len(long['message']), 120)
            self.assertNotIn('多余文字', long['message'])
            oversized = await send('oversized', '提问，不要截断')
            self.assertEqual(oversized['data']['decision'], 'clarify')
            self.assertNotIn('…', oversized['message'])
            self.assertNotIn('需要完整保留的句子', oversized['message'])
            invalid = await send('invalid', '提问，执行模型中的动作')
            self.assertEqual(invalid['data']['decision'], 'clarify')
            self.assertEqual(self.bridge.calls, baseline_calls)
            self.assertEqual(len(requests), 4)
            for request in requests:
                self.assertEqual(request['max_tokens'], 320)
                self.assertEqual(request['response_format'], {'type': 'json_object'})
                self.assertEqual(request['thinking'], {'type': 'disabled'})
            legacy = await send('legacy-model', '请把声音调到听起来舒服的程度')
        self.assertTrue(legacy['ok'])
        self.assertEqual(self.bridge.volume, .3)
        self.assertEqual(requests[-1]['max_tokens'], 1500)
        await ws.close()

    async def test_question_read_and_action_use_only_clear_supported_routes(self):
        ws = await self.connect()
        self.bridge.volume = .35
        self.app['state'].config['ai']['apiKey'] = 'unusable-test-key'
        async def send(identity, instruction):
            await ws.send_json({'type': 'instruction', 'id': identity, 'text': instruction})
            return await self.result(ws, identity)

        with mock.patch('backend.planner.model_json', new_callable=mock.AsyncMock) as model:
            start = len(self.bridge.calls)
            volume = await send('read', '提问，电脑现在的音量是多少？')
            self.assertEqual(volume['message'], '当前音量 35%')
            self.assertEqual(self.bridge.calls[start:], [{'op': 'volume.get'}])
            start = len(self.bridge.calls)
            ambiguous = await send('ambiguous', '提问，把那个关掉')
            self.assertEqual(ambiguous['data']['decision'], 'clarify')
            self.assertIn('哪个应用', ambiguous['message'])
            self.assertEqual(self.bridge.calls[start:], [])
            for index, text in enumerate(('帮我发送', '帮我打开Safari然后删除文件', '帮我找昨天的 PDF')):
                result = await send(f'unsupported-{index}', '提问，' + text)
                self.assertEqual(result['data']['decision'], 'clarify')
            self.assertFalse(any(call['op'] in {'app.open', 'dialog.send'} for call in self.bridge.calls[start:]))
            command = '提问，帮我把音量调到 40%，再打开下载文件夹。'
            start = len(self.bridge.calls)
            result = await send('act', command)
            self.assertTrue(result['ok'])
            self.assertEqual(len(result['data']['steps']), 2)
            self.assertEqual(self.bridge.calls[-2:], [{'op': 'volume.set', 'value': .4}, {'op': 'folder.open', 'name': 'downloads'}])
            calls = list(self.bridge.calls)
            self.assertGreater(len(calls), start)
            await send('act', command)
            self.assertEqual(self.bridge.calls, calls)
            literal = await send('literal', '输入：提问，怎么打开微信？')
            self.assertTrue(literal['ok'])
            self.assertEqual(self.bridge.calls[-1], {'op': 'keyboard.text', 'text': '提问，怎么打开微信？'})
            model.assert_not_awaited()
        await ws.close()

    async def test_pending_question_leaves_desktop_input_available(self):
        ws = await self.connect()
        self.app['state'].config['ai']['apiKey'] = 'unusable-test-key'
        started = asyncio.Event()
        release = asyncio.Event()

        async def wait_for_answer(*args, **kwargs):
            started.set()
            await release.wait()
            return {'points': ['按 Shift、Command 和 4。']}

        with mock.patch('backend.planner.model_json', side_effect=wait_for_answer) as model:
            await ws.send_json({'type': 'instruction', 'id': 'question', 'text': '提问，Mac 怎么截图？'})
            await asyncio.wait_for(started.wait(), 2)
            await ws.send_json({'type': 'input', 'action': {'op': 'pointer.move', 'dx': 2, 'dy': -1}})
            await ws.send_json({'type': 'instruction', 'id': 'open', 'text': '打开Safari'})
            opened = await self.result(ws, 'open')
            self.assertTrue(opened['ok'])
            self.assertIn({'op': 'pointer.move', 'dx': 2, 'dy': -1}, self.bridge.calls)
            self.assertIn({'op': 'app.open', 'appID': 'com.apple.Safari'}, self.bridge.calls)
            await ws.send_json({'type': 'instruction', 'id': 'other', 'text': '提问，如何复制文字？'})
            self.assertFalse((await self.result(ws, 'other'))['ok'])
            await ws.send_json({'type': 'voice.cancel', 'id': 'question'})
            # Another completed request serves as a barrier after the cancellation message.
            await ws.send_json({'type': 'command', 'id': 'barrier', 'action': {'op': 'status'}})
            await self.result(ws, 'barrier')
            release.set()
            self.assertFalse((await self.result(ws, 'question'))['ok'])
            model.assert_awaited_once()
        await ws.close()

    async def test_http_voice_is_explicitly_unavailable(self):
        ws = await self.connect()
        await ws.send_json({'type': 'voice.prepare'})
        self.assertFalse((await ws.receive_json(timeout=2))['ready'])
        await ws.send_json({'type': 'voice.start', 'id': 'voice', 'mode': 'dictate'})
        value = await self.result(ws, 'voice')
        self.assertFalse(value['ok'])
        self.assertIn('HTTPS', value['message'])
        self.assertFalse(any(c['op'] == 'keyboard.text' for c in self.bridge.calls))

    async def test_dry_run_muted_only_volume_and_parent_shutdown(self):
        result = await self.bridge.call({'op': 'volume.set', 'muted': True})
        self.assertTrue(result['ok'])
        self.assertEqual(self.bridge.volume, 0.5)
        await self.app['state'].control({'type': 'shutdown'})
        self.assertTrue(self.app['state'].shutdown_event.is_set())

    async def test_completed_receipt_eviction_cannot_reexecute_old_id(self):
        ws = await self.connect()
        state = self.app['state']
        connection = next(iter(state.connections))
        ok, _ = connection.reserve('old')
        self.assertTrue(ok)
        await connection.result('old', {'ok': True, 'message': '已完成'}, 0)
        await self.result(ws, 'old')
        for index in range(512):
            request_id = 'other' + str(index)
            ok, _ = connection.reserve(request_id)
            self.assertTrue(ok)
            state.requests[connection.device_id][request_id] = {'ok': True, 'message': '回执'}
        self.assertNotIn('old', state.requests[connection.device_id])
        await ws.send_json({'type': 'command', 'id': 'old', 'action': {'op': 'keyboard.text', 'text': '不应重放'}})
        self.assertFalse((await self.result(ws, 'old'))['ok'])
        self.assertFalse(any(c['op'] == 'keyboard.text' for c in self.bridge.calls))

    async def test_tls_trust_is_scoped_to_generated_ca(self):
        with self.assertRaises(ValueError):
            prepare_tls(self.root / 'bad-tls', {'8.8.8.8'})
        context, ca = prepare_tls(self.root / 'tlsdata', {'127.0.0.1', '::1'})
        trust = ssl.create_default_context(cafile=str(ca))
        secure_app = create_app(self.root / 'securedata', self.root / 'web', DryRunBridge())
        secure_server = TestServer(secure_app, scheme='https')
        await secure_server.start_server(ssl=context)
        secure_client = TestClient(secure_server, connector=TCPConnector(ssl=trust))
        await secure_client.start_server()
        try:
            response = await secure_client.get('/api/status')
            self.assertEqual(response.status, 200)
            self.assertTrue((await response.json())['https'])
            # A fake provider proves orchestration without using a real Key or cloud.
            instances = []
            class FakeSpeech:
                def __init__(self, config, on_event):
                    self.on_event = on_event
                    self.audio = []
                    self.cancelled = False
                    self.block_finish = False
                    self.text = '完整听写'
                    instances.append(self)
                async def start(self):
                    await asyncio.sleep(0)
                async def send_audio(self, data):
                    self.audio.append(data)
                    await self.on_event({'type': 'voice.partial', 'text': '未完成草稿'})
                async def finish(self):
                    if self.block_finish:
                        await asyncio.Event().wait()
                    await self.on_event({'type': 'voice.final', 'text': self.text})
                    return self.text
                async def cancel(self):
                    self.cancelled = True
            secure_app['state'].config['speech']['apiKey'] = 'fake-provider-no-network'
            pair = secure_app['state'].auth.pair(secure_app['state'].auth.code, '语音测试手机')
            ws = await secure_client.ws_connect('/ws', origin=str(secure_client.make_url('/')).rstrip('/'))
            await ws.send_json({'type': 'auth', 'token': pair['token']})
            await ws.receive_json(timeout=2)
            async def next_type(kind):
                while True:
                    event = await ws.receive_json(timeout=3)
                    if event.get('type') == kind:
                        return event
            with mock.patch('backend.speech.SpeechSession', FakeSpeech):
                await ws.send_json({'type': 'voice.start', 'id': 'voice-final', 'mode': 'dictate'})
                await next_type('voice.ready')
                await ws.send_bytes(b'\x01\x00' * 160)
                await next_type('voice.partial')
                self.assertFalse(any(c['op'] == 'keyboard.text' for c in secure_app['state'].bridge.calls))
                await ws.send_json({'type': 'voice.stop', 'id': 'voice-final'})
                await ws.send_json({'type': 'voice.stop', 'id': 'voice-final'})
                self.assertTrue((await next_type('result'))['ok'])
                await ws.send_json({'type': 'voice.start', 'id': 'voice-final', 'mode': 'dictate'})
                await next_type('result')
                self.assertEqual([c['text'] for c in secure_app['state'].bridge.calls if c['op'] == 'keyboard.text'], ['完整听写'])
                self.assertEqual(instances[0].audio, [b'\x01\x00' * 160])
                # 确认模式既不调用意图模型，也不把转写送入电脑动作队列。
                before_review = list(secure_app['state'].bridge.calls)
                with mock.patch('backend.server.Connection.instruction', new_callable=mock.AsyncMock) as planning:
                    await ws.send_json({'type': 'voice.start', 'id': 'voice-review', 'mode': 'transcribe'})
                    await next_type('voice.ready')
                    await ws.send_bytes(b'\x02\x00' * 160)
                    await next_type('voice.partial')
                    self.assertEqual(secure_app['state'].bridge.calls, before_review)
                    await ws.send_json({'type': 'voice.stop', 'id': 'voice-review'})
                    review = await next_type('result')
                    self.assertTrue(review['ok'])
                    self.assertEqual(review['data'], {'decision': 'transcribed', 'text': '完整听写'})
                    await ws.send_json({'type': 'voice.start', 'id': 'voice-review', 'mode': 'transcribe'})
                    await next_type('result')
                    planning.assert_not_awaited()
                    self.assertEqual(secure_app['state'].bridge.calls, before_review)
                # 用户点执行后才执行，并由原有请求 ID 防止重复提交。
                confirmation = {'type': 'instruction', 'id': 'review-confirmed', 'text': '显示桌面'}
                await ws.send_json(confirmation)
                self.assertTrue((await next_type('result'))['ok'])
                await ws.send_json(confirmation)
                await next_type('result')
                desktop = lambda: [c for c in secure_app['state'].bridge.calls if c.get('name') == 'showDesktop']
                self.assertEqual(len(desktop()), 1)
                # 松开执行模式仍由服务端执行一次，前端无需重发最终文本。
                await ws.send_json({'type': 'voice.start', 'id': 'voice-auto', 'mode': 'command'})
                await next_type('voice.ready')
                instances[-1].text = '发送。'
                await ws.send_json({'type': 'voice.stop', 'id': 'voice-auto'})
                await ws.send_json({'type': 'voice.stop', 'id': 'voice-auto'})
                self.assertTrue((await next_type('result'))['ok'])
                self.assertEqual([c for c in secure_app['state'].bridge.calls if c['op'] == 'dialog.send'], [
                    {'op': 'dialog.send', 'appID': 'com.apple.finder'},
                ])
                self.assertEqual(len(desktop()), 1)
                # Both modes use the final transcript. Only the automatic mode reads immediately.
                for mode in ('transcribe', 'command'):
                    identity = 'voice-question-' + mode
                    await ws.send_json({'type': 'voice.start', 'id': identity, 'mode': mode})
                    await next_type('voice.ready')
                    question = '提问，电脑现在的音量是多少？'
                    instances[-1].text = question
                    before_question = len(secure_app['state'].bridge.calls)
                    await ws.send_json({'type': 'voice.stop', 'id': identity})
                    answer = await next_type('result')
                    if mode == 'transcribe':
                        self.assertEqual(answer['data'], {'decision': 'transcribed', 'text': question})
                        self.assertEqual(len(secure_app['state'].bridge.calls), before_question)
                        await ws.send_json({'type': 'instruction', 'id': 'submit-question', 'text': question})
                        answer = await next_type('result')
                    self.assertEqual(answer['message'], '当前音量 50%')
                    self.assertEqual(secure_app['state'].bridge.calls[before_question:], [{'op': 'volume.get'}])
                await ws.send_json({'type': 'voice.start', 'id': 'voice-cancel', 'mode': 'dictate'})
                await next_type('voice.ready')
                instances[-1].block_finish = True
                await ws.send_json({'type': 'voice.stop', 'id': 'voice-cancel'})
                await ws.send_json({'type': 'voice.cancel', 'id': 'voice-cancel'})
                cancelled = await next_type('result')
                self.assertFalse(cancelled['ok'])
                self.assertTrue(instances[-1].cancelled)
                self.assertEqual(len([c for c in secure_app['state'].bridge.calls if c['op'] == 'keyboard.text']), 1)
            await ws.close()
        finally:
            await secure_client.close()
        self.assertEqual(ssl._ssl._test_decode_cert(str(ca))['subject'][0][0][1], '掌控 Local CA')
        self.assertEqual(ssl._ssl._test_decode_cert(str(ca.parent / 'server.crt'))['subject'][0][0][1], '掌控')
        self.assertEqual((ca.parent / 'ca.key').stat().st_mode & 0o777, 0o600)
        self.assertEqual((ca.parent / 'server.key').stat().st_mode & 0o777, 0o600)


class BridgeTests(unittest.IsolatedAsyncioTestCase):
    async def test_timeout_is_unverified_and_unknown_completion_not_retried(self):
        import io
        writer = io.StringIO()
        bridge = NativeBridge(writer)
        result = await bridge.call({'op': 'status'}, timeout=0.01)
        self.assertFalse(result['ok'])
        self.assertEqual(result['verification'], 'unverified')
        self.assertEqual(len(writer.getvalue().splitlines()), 1)
        self.assertEqual(bridge.pending, {})

    async def test_real_speech_start_does_not_mark_disconnected_provider_ready(self):
        from backend.speech import SpeechSession, SpeechError
        class FakeSocket:
            def __init__(self, events):
                self.events = list(events)
                self.closed = False
            def __aiter__(self):
                return self
            async def __anext__(self):
                if not self.events:
                    self.closed = True
                    raise StopAsyncIteration
                return mock.Mock(type=WSMsgType.TEXT, data=json.dumps(self.events.pop(0)))
            async def send_json(self, _value):
                pass
            async def close(self):
                self.closed = True
        class FakeClient:
            def __init__(self, socket):
                self.socket = socket
                self.closed = False
            async def ws_connect(self, *_args, **_kwargs):
                return self.socket
            async def close(self):
                self.closed = True
        for events in ([], [{'type': 'session.updated'}]):
            socket = FakeSocket(events)
            client = FakeClient(socket)
            emitted = []
            session = SpeechSession({'apiKey': 'fake-no-network'}, emitted.append)
            with mock.patch('backend.speech.aiohttp.ClientSession', return_value=client):
                with self.assertRaises(SpeechError):
                    await session.start()
            self.assertEqual(session.state, 'cancelled')
            self.assertTrue(client.closed)
            self.assertEqual(emitted, [])

    async def test_response_correlates_to_unique_request(self):
        import io
        writer = io.StringIO()
        bridge = NativeBridge(writer)
        task = asyncio.create_task(bridge.call({'op': 'status'}))
        await asyncio.sleep(0)
        request = json.loads(writer.getvalue())
        await bridge.receive({'type': 'native.result', 'id': request['id'], 'result': {'ok': True, 'message': '确认', 'data': {}, 'verification': 'verified'}})
        self.assertTrue((await task)['ok'])


if __name__ == '__main__':
    unittest.main()
