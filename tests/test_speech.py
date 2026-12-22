import asyncio
import json
import unittest
from unittest.mock import patch
from types import SimpleNamespace
from aiohttp import WSMsgType
from backend.speech import SpeechSession, SpeechError, join_segments


class Socket:
    closed = False
    def __init__(self, events):
        self.events = events
        self.sent = []
    def __aiter__(self):
        return self
    async def __anext__(self):
        if not self.events:
            raise StopAsyncIteration
        return SimpleNamespace(type=WSMsgType.TEXT, data=json.dumps(self.events.pop(0)))
    async def send_json(self, value):
        self.sent.append(value)
    async def close(self):
        self.closed = True


class SpeechTests(unittest.IsolatedAsyncioTestCase):
    async def test_partial_is_not_final_and_segments_do_not_repeat(self):
        emitted = []
        session = SpeechSession({'apiKey': 'test-only-placeholder'}, emitted.append)
        loop = asyncio.get_running_loop()
        session.ready = loop.create_future()
        session.finished = loop.create_future()
        session.state = 'recording'
        session.socket = Socket([
            {'type': 'session.updated'},
            {'type': 'conversation.item.input_audio_transcription.text', 'item_id': 'a', 'text': '打开', 'stash': '微信'},
            {'type': 'conversation.item.input_audio_transcription.completed', 'item_id': 'a', 'transcript': '打开微信，'},
            {'type': 'conversation.item.input_audio_transcription.completed', 'item_id': 'a', 'transcript': '打开微信，'},
            {'type': 'conversation.item.input_audio_transcription.completed', 'item_id': 'b', 'transcript': '然后输入你好。'},
            {'type': 'session.finished'},
        ])
        await session._receive()
        self.assertTrue(all(e['type'] == 'voice.partial' for e in emitted))
        result = await session.finish()
        self.assertEqual(result, '打开微信，然后输入你好。')
        self.assertEqual(await session.finish(), result)
        self.assertEqual(sum(e['type'] == 'voice.final' for e in emitted), 1)
        self.assertEqual([v['type'] for v in session.socket.sent], ['session.finish'])

    async def test_audio_tail_is_sent_before_finish(self):
        session = SpeechSession({}, lambda event: None)
        session.state = 'recording'
        session.socket = Socket([])
        session.finished = asyncio.get_running_loop().create_future()
        session.finished.set_result(True)
        await session.send_audio(b'\x00\x01' * 320)
        await session.finish()
        self.assertEqual([e['type'] for e in session.socket.sent], ['input_audio_buffer.append', 'session.finish'])

    async def test_disconnect_and_cancel_cannot_return_a_final(self):
        emitted = []
        session = SpeechSession({}, emitted.append)
        session.state = 'recording'
        loop = asyncio.get_running_loop()
        session.ready, session.finished = loop.create_future(), loop.create_future()
        session.socket = Socket([{'type': 'conversation.item.input_audio_transcription.text', 'text': '不要', 'stash': '执行'}])
        await session._receive()
        with self.assertRaises(SpeechError):
            await session.finish()
        await session.cancel()
        with self.assertRaises(SpeechError):
            await session.finish()
        self.assertFalse(any(e['type'] == 'voice.final' for e in emitted))

    async def test_start_does_not_force_chinese_for_mixed_language_audio(self):
        emitted = []
        session = SpeechSession({'apiKey': 'test-only-placeholder'}, emitted.append)

        class ReadySocket(Socket):
            async def __anext__(self):
                if self.events:
                    return await super().__anext__()
                await asyncio.Future()  # provider stays connected until cancel

        socket = ReadySocket([{'type': 'session.updated'}])

        class Client:
            closed = False
            async def ws_connect(self, *args, **kwargs):
                return socket
            async def close(self):
                self.closed = True

        client = Client()
        with patch('backend.speech.aiohttp.ClientSession', return_value=client):
            await session.start()
            self.assertEqual(session.state, 'recording')
            update = socket.sent[0]['session']
            self.assertEqual(update['input_audio_transcription'], {})
            self.assertEqual((update['sample_rate'], update['input_audio_format']), (16000, 'pcm'))
            await session.cancel()
        self.assertTrue(socket.closed and client.closed)
        self.assertFalse(any(event['type'] == 'voice.final' for event in emitted))

    async def test_without_credentials_no_network_is_opened(self):
        session = SpeechSession({}, lambda event: None)
        with self.assertRaises(SpeechError):
            await session.start()
        self.assertIsNone(session.client)

    def test_endpoint_and_text_composition(self):
        self.assertIn('example.cn-beijing.maas.aliyuncs.com', SpeechSession({'workspace': 'example'}, None).endpoint())
        with self.assertRaises(SpeechError):
            SpeechSession({'endpoint': 'ws://plaintext.test'}, None).endpoint()
        self.assertEqual(join_segments(['Hello', 'world', '，你好']), 'Hello world，你好')


if __name__ == '__main__':
    unittest.main()
