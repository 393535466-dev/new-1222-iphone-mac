import asyncio
from pathlib import Path
import tempfile
import unittest
from aiohttp.test_utils import TestClient, TestServer
from backend.bridge import DryRunBridge
from backend.task_connection import create_task_app

class ReleaseTaskTests(unittest.IsolatedAsyncioTestCase):
    async def test_production_entry_routes_questions_and_preserves_standard_commands(self):
        calls=[]
        async def model(payload):
            calls.append(payload)
            return {'decision':'reply','message':'按⇧⌘3截取全屏。','actions':[],'finish':False}, {}
        with tempfile.TemporaryDirectory() as directory:
            bridge=DryRunBridge()
            app=create_task_app(Path(directory),Path(__file__).resolve().parents[1]/'phone',bridge,model=model,simulated=True)
            async with TestClient(TestServer(app)) as client:
                response=await client.post('/api/pair',json={'code':app['state'].auth.code,'deviceName':'正式入口验收'})
                paired=await response.json()
                async with client.ws_connect('/ws',origin=str(client.make_url('/')).rstrip('/')) as ws:
                    await ws.send_json({'type':'auth','token':paired['token']})
                    welcome=await ws.receive_json()
                    self.assertEqual(welcome['capabilities'],{'thinking':True})
                    self.assertNotIn('experience',welcome)
                    async def request(identity,text,**extra):
                        await ws.send_json(dict(type='instruction',id=identity,text=text,**extra))
                        while True:
                            value=await asyncio.wait_for(ws.receive_json(),2)
                            if value.get('type')=='result' and value.get('id')==identity:
                                return value
                    result=await request('question','Mac怎么截图？',taskMode='agent')
                    self.assertTrue(result['ok'])
                    self.assertEqual(result['data']['kind'],'answer')
                    self.assertEqual(result['data']['steps'],[])
                    self.assertEqual(len(calls),1)
                    self.assertNotIn('files.open',calls[0]['allowedOps'])
                    result=await request('ordinary','打开 Safari')
                    self.assertTrue(result['ok'])
                    self.assertEqual(len(calls),1)
                    self.assertEqual(bridge.calls[-1],{'op':'app.open','appID':'com.apple.Safari'})
