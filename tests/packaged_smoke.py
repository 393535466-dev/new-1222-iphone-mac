"""Exercise the actual packaged server with temporary data and fake native input."""
import asyncio
import json
import os
from pathlib import Path
import socket
import ssl
import sys
import tempfile

from aiohttp import ClientSession, TCPConnector


def unused_port():
    with socket.socket() as listener:
        listener.bind(('127.0.0.1', 0))
        return listener.getsockname()[1]


async def read_ready(process):
    while True:
        line = await asyncio.wait_for(process.stdout.readline(), 15)
        if not line:
            raise RuntimeError('服务未准备好：' + (await process.stderr.read()).decode())
        event = json.loads(line)
        if event.get('event') == 'ready':
            return event


async def main():
    with tempfile.TemporaryDirectory(prefix='zhangkong-packaged-') as temporary:
        data = Path(temporary) / 'data'
        http_port, tls_port = unused_port(), unused_port()
        prefix = [os.environ['REBUILD_SMOKE_BINARY']] if os.environ.get('REBUILD_SMOKE_BINARY') else [sys.executable, '-m', 'backend.server']
        web_root = Path(os.environ.get('REBUILD_SMOKE_WEB_ROOT', str(Path.cwd() / 'phone')))
        base = prefix + ['--web-root', str(web_root), '--data-dir', str(data), '--bind', '127.0.0.1', '--advertise-host', '127.0.0.1', '--port', str(http_port), '--tls-port', str(tls_port)]
        options = dict(stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        process = await asyncio.create_subprocess_exec(*base, '--dry-run', **options)
        try:
            ready = await read_ready(process)
            trust = ssl.create_default_context(cafile=str(data / 'tls/ca.crt'))
            async with ClientSession(connector=TCPConnector(ssl=trust)) as client:
                for key in ('httpURL', 'httpsURL'):
                    async with client.get(ready[key] + '/api/status') as response:
                        assert response.status == 200
                        assert (await response.json())['name'] == '掌控'
                for asset in ('app.mjs', 'interaction.mjs', 'voice.mjs', 'keyboard.mjs', 'apps.mjs', 'inline-keyboard.mjs', 'pinyin-worker.mjs', 'pinyin-client.mjs', 'pinyin-engine.mjs'):
                    async with client.get(ready['httpsURL'] + '/' + asset) as response:
                        assert response.status == 200 and 'javascript' in response.headers.get('Content-Type', '')
                        assert await response.read() == (web_root / asset).read_bytes()
                async with client.get(ready['httpsURL'] + '/') as response:
                    html = await response.text()
                    assert html.count('data-page=') == 4
                    assert 'data-voice-mode="desktop"' in html
                    assert 'data-voice-mode="transcribe"' in html and '<dialog' not in html
                    assert 'id="quick-typing"' in html and 'id="quick-keys"' in html
                    assert 'aria-readonly="true"' in html
                async with client.get(ready['httpsURL'] + '/pinyin-data/dict.json') as response:
                    assert response.status == 200 and 'application/json' in response.headers.get('Content-Type', '')
                    assert await response.read() == (web_root / 'pinyin-data/dict.json').read_bytes()
                async with client.get(ready['httpsURL'] + '/pinyin-data/NOTICE') as response:
                    assert response.status == 200 and b'Apache License' in await response.read()
                # 真实复现第二份服务抢占 HTTP / HTTPS：必须返回失败，不能误报 0。
                for occupied in ('http', 'https'):
                    free_port = unused_port()
                    collision = prefix + ['--web-root', str(web_root), '--data-dir', str(Path(temporary) / ('collision-' + occupied)),
                                          '--bind', '127.0.0.1', '--advertise-host', '127.0.0.1',
                                          '--port', str(http_port if occupied == 'http' else free_port),
                                          '--tls-port', str(tls_port if occupied == 'https' else free_port), '--dry-run']
                    duplicate = await asyncio.create_subprocess_exec(*collision, **options)
                    try:
                        output, errors = await asyncio.wait_for(duplicate.communicate(), 15)
                        assert duplicate.returncode == 69, (occupied, duplicate.returncode, errors.decode())
                        events = [json.loads(line) for line in output.splitlines()]
                        assert not any(event.get('event') == 'ready' for event in events)
                        assert any(event.get('event') == 'error' and '连接端口被占用' in event.get('message', '') for event in events)
                    finally:
                        if duplicate.returncode is None:
                            duplicate.kill()
                            await duplicate.communicate()
                    with socket.socket() as probe:
                        probe.bind(('127.0.0.1', free_port))
                    async with client.get(ready['httpsURL'] + '/api/status') as response:
                        assert response.status == 200
                async with client.post(ready['httpsURL'] + '/api/pair', json={'code': ready['pin'], 'deviceName': '打包验收测试'}) as response:
                    assert response.status == 200
                    paired = await response.json()
                async with client.ws_connect(ready['httpsURL'] + '/ws', origin=ready['httpsURL']) as websocket:
                    await websocket.send_json({'type': 'auth', 'token': paired['token']})
                    welcome = await websocket.receive_json()
                    assert welcome['type'] == 'welcome'
                    assert welcome['capabilities']['thinking'] is True
                    assert 'experience' not in welcome
                    await websocket.send_json({'type': 'command', 'id': 'packaged-icons', 'action': {'op': 'apps.icons', 'appIDs': ['com.apple.finder']}})
                    icons = await websocket.receive_json()
                    assert icons['ok'] and icons['data']['icons'] == [{'id': 'com.apple.finder', 'icon': None}]
                    await websocket.send_json({'type': 'command', 'id': 'packaged-test-1', 'action': {'op': 'keyboard.text', 'text': '演练，不控制真实桌面'}})
                    result = await websocket.receive_json()
                    assert result['ok'] and result['verification'] == 'unverified'
                    for index, instruction in enumerate(('打开苹果浏览器', '打开 Safari。', '音量设为30%')):
                        request_id = 'packaged-instruction-%d' % index
                        await websocket.send_json({'type': 'instruction', 'id': request_id, 'text': instruction})
                        events = []
                        while True:
                            event = await asyncio.wait_for(websocket.receive_json(), 5)
                            if event.get('id') != request_id:
                                continue
                            events.append(event)
                            if event['type'] == 'result':
                                assert event['ok'] and event['verification'] == 'unverified'
                                break
                        planned = [event for event in events if event['type'] == 'plan']
                        steps = [event for event in events if event['type'] == 'step']
                        assert len(planned) == len(steps) == 1
                        assert planned[0]['source'] == 'local'
                        expected = {'op': 'app.open', 'appID': 'com.apple.Safari'} if index < 2 else {'op': 'volume.set', 'value': .3}
                        assert planned[0]['steps'] == [expected]
                    await websocket.send_json({'type': 'instruction', 'id': 'packaged-question', 'text': '提问，电脑现在音量是多少？'})
                    while True:
                        answer = await asyncio.wait_for(websocket.receive_json(), 5)
                        if answer.get('type') == 'result' and answer.get('id') == 'packaged-question':
                            break
                    assert answer['message'] == '当前音量 30%'
                    assert answer['data']['decision'] == 'reply'
                    await websocket.send_json({'type': 'instruction', 'id': 'packaged-thinking',
                                               'text': '当前音量是多少？', 'taskMode': 'agent'})
                    while True:
                        answer = await asyncio.wait_for(websocket.receive_json(), 5)
                        if answer.get('type') == 'result' and answer.get('id') == 'packaged-thinking':
                            break
                    assert answer['ok'] and answer['message'] == '当前音量 30%'
                    assert answer['data']['kind'] == 'answer'
                    assert answer['data']['metrics']['modelCalls'] == 0
                    assert answer['data']['simulated'] is True
                    assert answer['data']['steps'][0]['result']['simulated'] is True
                    assert 'data-keyboard-mode="custom"' not in html
            print('打包程序 HTTP、仅本次CA信任HTTPS、MJS类型、配对和鉴权假动作：通过')
            print('打包程序中文应用名、Safari英文名、音量示例的本地规划与单次假动作：通过')
            print('正式入口启用思考模式，无前缀状态问答保留本地快速路径，键盘移除自定义：通过')
            print('HTTP / HTTPS 端口冲突返回69及明确提示，原服务不受影响，失败进程释放端口：通过')
        finally:
            if process.returncode is None:
                process.terminate()
            await asyncio.wait_for(process.communicate(), 5)
        process = await asyncio.create_subprocess_exec(*base, **options)
        await read_ready(process)
        process.stdin.close()
        await asyncio.wait_for(process.wait(), 5)
        assert process.returncode == 0
        print('打包程序父进程管道关闭后正常退出并释放端口：通过')


if __name__ == '__main__':
    asyncio.run(main())
