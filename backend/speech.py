"""A new bounded streaming ASR adapter based on the provider's public API."""
import asyncio
import base64
import inspect
import json
import uuid
import ssl
import certifi
from urllib.parse import urlencode, urlsplit

import aiohttp


class SpeechError(RuntimeError):
    pass


def join_segments(segments):
    output = ''
    for segment in segments:
        if output and segment and output[-1].isascii() and output[-1].isalnum() and segment[0].isascii() and segment[0].isalnum():
            output += ' '
        output += segment
    return output


class SpeechSession:
    """One recording, one provider session, and one final result after finish."""
    def __init__(self, config, on_event):
        self.config = dict(config)
        self.on_event = on_event
        self.state = 'new'
        self.client = None
        self.socket = None
        self.reader = None
        self.ready = None
        self.finished = None
        self.final_items = {}
        self.order = []
        self.total_bytes = 0
        self.lock = asyncio.Lock()
        self.final_text = None
        self.error = None

    async def _emit(self, value):
        if self.state == 'cancelled':
            return
        result = self.on_event(value)
        if inspect.isawaitable(result):
            await result

    def endpoint(self):
        workspace = self.config.get('workspace', '').strip()
        endpoint = self.config.get('endpoint', '').strip()
        if not endpoint:
            if workspace:
                if not all(c.isalnum() or c == '-' for c in workspace):
                    raise SpeechError('阿里云工作空间格式不正确')
                endpoint = 'wss://%s.cn-beijing.maas.aliyuncs.com/api-ws/v1/realtime' % workspace
            else:
                endpoint = 'wss://dashscope.aliyuncs.com/api-ws/v1/realtime'
        parts = urlsplit(endpoint)
        if parts.scheme != 'wss' or not parts.hostname or parts.username or parts.password or parts.fragment:
            raise SpeechError('语音服务地址必须是有效的WSS地址')
        return endpoint + ('&' if parts.query else '?') + urlencode({'model': self.config.get('model') or 'qwen3-asr-flash-realtime'})

    async def start(self):
        if self.state != 'new':
            raise SpeechError('这次录音已开始或已经结束')
        if self.config.get('provider', 'aliyun') != 'aliyun':
            raise SpeechError('当前重建版支持阿里云实时识别，请在Mac设置中选择阿里云')
        key = self.config.get('apiKey', '').strip()
        if not key:
            raise SpeechError('请先在Mac的语音设置中填写服务商Key')
        self.state = 'connecting'
        loop = asyncio.get_running_loop()
        self.ready, self.finished = loop.create_future(), loop.create_future()
        self.client = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=None, sock_connect=8))
        try:
            self.socket = await self.client.ws_connect(self.endpoint(), ssl=ssl.create_default_context(cafile=certifi.where()), headers={'Authorization': 'Bearer ' + key, 'OpenAI-Beta': 'realtime=v1'}, max_msg_size=1024 * 1024, heartbeat=20)
            self.reader = asyncio.create_task(self._receive())
            await self._send({'type': 'session.update', 'session': {
                'input_audio_format': 'pcm', 'sample_rate': 16000,
                # Language is optional in the legacy realtime API. Do not force Chinese
                # for recordings that can contain English application names.
                'input_audio_transcription': {},
                'turn_detection': {'type': 'server_vad', 'threshold': 0.0, 'silence_duration_ms': 400},
            }})
            ready = await asyncio.wait_for(asyncio.shield(self.ready), timeout=8)
            if not ready or self.error:
                raise SpeechError(self.error or '语音连接在准备完成前中断')
            if self.state == 'cancelled':
                raise SpeechError('录音已取消')
            if self.socket.closed or (self.finished.done() and self.finished.result() is False):
                raise SpeechError('语音连接在准备完成后中断，请重试')
            self.state = 'recording'
        except BaseException as error:
            await self.cancel()
            if isinstance(error, asyncio.CancelledError):
                raise
            if isinstance(error, SpeechError):
                raise
            raise SpeechError('语音连接失败，请检查网络、Key和工作空间所属地区') from None

    async def _send(self, value):
        if not self.socket or self.socket.closed:
            raise SpeechError('语音连接已经中断')
        value['event_id'] = uuid.uuid4().hex
        await self.socket.send_json(value)

    async def send_audio(self, pcm):
        async with self.lock:
            if self.state != 'recording':
                raise SpeechError('语音尚未准备好或已经结束')
            if not isinstance(pcm, bytes) or len(pcm) % 2 or len(pcm) > 65536:
                raise SpeechError('录音数据格式不正确')
            self.total_bytes += len(pcm)
            if self.total_bytes > 60 * 32000:
                raise SpeechError('一次录音最多一分钟')
            if pcm:
                await self._send({'type': 'input_audio_buffer.append', 'audio': base64.b64encode(pcm).decode('ascii')})

    async def _receive(self):
        try:
            async for message in self.socket:
                if message.type != aiohttp.WSMsgType.TEXT:
                    if message.type in {aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.ERROR}:
                        break
                    continue
                event = json.loads(message.data)
                kind = event.get('type', '')
                if kind == 'session.updated':
                    if not self.ready.done():
                        self.ready.set_result(True)
                elif kind == 'conversation.item.input_audio_transcription.text':
                    item = str(event.get('item_id', 'current'))
                    if item not in self.order:
                        self.order.append(item)
                    confirmed = [self.final_items[key] for key in self.order if key in self.final_items and key != item]
                    preview = str(event.get('text', '')) + str(event.get('stash', ''))
                    await self._emit({'type': 'voice.partial', 'text': join_segments(confirmed + [preview])})
                elif kind == 'conversation.item.input_audio_transcription.completed':
                    item = str(event.get('item_id', 'current'))
                    if item not in self.order:
                        self.order.append(item)
                    self.final_items[item] = str(event.get('transcript', ''))
                    await self._emit({'type': 'voice.partial', 'text': join_segments([self.final_items[key] for key in self.order if key in self.final_items])})
                elif kind == 'session.finished':
                    if not self.finished.done():
                        self.finished.set_result(True)
                    return
                elif kind in {'error', 'conversation.item.input_audio_transcription.failed'}:
                    self.error = '语音服务没有完成识别，请检查Key、额度和网络；这次录音不会执行'
                    break
        except (aiohttp.ClientError, ValueError, TypeError):
            self.error = '语音连接中断，已保留文字草稿；本次不会自动执行'
        finally:
            for future in (self.ready, self.finished):
                if future is not None and not future.done():
                    future.set_result(False)

    async def finish(self):
        async with self.lock:
            if self.state == 'finished':
                return self.final_text
            if self.state != 'recording':
                raise SpeechError('录音已取消或尚未开始')
            self.state = 'finishing'
            try:
                await self._send({'type': 'session.finish'})
                complete = await asyncio.wait_for(asyncio.shield(self.finished), timeout=12)
                if not complete or self.error or self.state == 'cancelled':
                    raise SpeechError(self.error or '语音没有完整结束，本次不会执行')
                self.final_text = join_segments([self.final_items[key] for key in self.order if key in self.final_items])
                self.state = 'finished'
                await self._emit({'type': 'voice.final', 'text': self.final_text})
                return self.final_text
            except asyncio.TimeoutError:
                await self.cancel()
                raise SpeechError('等待语音最终结果超时，请保留草稿后重试') from None
            finally:
                await self._close()

    async def _close(self):
        if self.socket and not self.socket.closed:
            await self.socket.close()
        if self.reader and self.reader is not asyncio.current_task() and not self.reader.done():
            self.reader.cancel()
            try:
                await self.reader
            except asyncio.CancelledError:
                pass
        if self.client and not self.client.closed:
            await self.client.close()

    async def cancel(self):
        self.state = 'cancelled'
        for future in (self.ready, self.finished):
            if future is not None and not future.done():
                future.cancel()
        await self._close()
