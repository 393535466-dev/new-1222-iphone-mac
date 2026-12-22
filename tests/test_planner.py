import unittest
from backend.planner import plan, validate_action, validate_plan, local_plan

APPS = [{'id': 'com.tencent.xinWeChat', 'name': '微信'}, {'id': 'com.apple.Safari', 'name': 'Safari'}, {'id': 'com.apple.finder', 'name': '访达'}]


class PlanningTests(unittest.IsolatedAsyncioTestCase):
    async def test_clear_commands_do_not_need_a_model(self):
        cases = [
            ('打开微信', {'op': 'app.open', 'appID': 'com.tencent.xinWeChat'}),
            ('请帮我打开Safari', {'op': 'app.open', 'appID': 'com.apple.Safari'}),
            ('打开 Safari。', {'op': 'app.open', 'appID': 'com.apple.Safari'}),
            ('打开苹果浏览器', {'op': 'app.open', 'appID': 'com.apple.Safari'}),
            ('音量设为30%', {'op': 'volume.set', 'value': .3}),
            ('打开下载文件夹', {'op': 'folder.open', 'name': 'downloads'}),
            ('把音量调到百分之三十', {'op': 'volume.set', 'value': .3}),
            ('取消静音', {'op': 'volume.set', 'muted': False}),
            ('复制', {'op': 'system.key', 'name': 'copy'}),
            ('请帮我发送。', {'op': 'dialog.send'}),
            ('按回车', {'op': 'keyboard.key', 'key': 'return'}),
        ]
        for text, action in cases:
            with self.subTest(text=text):
                result = await plan(text, APPS, {}, {})
                self.assertEqual(result['steps'], [action])
                self.assertEqual(result['source'], 'local')

    async def test_literal_text_never_becomes_actions(self):
        original = ' 不要打开微信，然后输入 Hello world！\n第二行。 '
        result = await plan('输入：' + original, APPS, {}, {})
        self.assertEqual(result['steps'], [{'op': 'keyboard.text', 'text': original}])
        result = await plan('在微信里输入：不要关闭网页。', APPS, {}, {})
        self.assertEqual(result['steps'], [{'op': 'app.open', 'appID': 'com.tencent.xinWeChat'}, {'op': 'keyboard.text', 'text': '不要关闭网页。'}])
        result = await plan('输入发送', APPS, {}, {})
        self.assertEqual(result['steps'], [{'op': 'keyboard.text', 'text': '发送'}])

    async def test_workbuddy_transcription_alias_only_resolves_open_commands(self):
        workbuddy = {'id': 'com.tencent.workbuddy.mac', 'name': 'WorkBuddy'}
        apps = APPS + [workbuddy]
        corrected = await plan('打开Word Body。', apps, {}, {})
        self.assertEqual(corrected['steps'], [{'op': 'app.open', 'appID': workbuddy['id']}])
        self.assertEqual(corrected['source'], 'local')
        other = {'id': 'test.word.body', 'name': 'Word Body'}
        exact = await plan('打开Word Body。', apps + [other], {}, {})
        self.assertEqual(exact['steps'], [{'op': 'app.open', 'appID': other['id']}])
        for text, installed in [('关闭Word Body', apps), ('打开Word Body', APPS), ('不要打开Word Body', apps)]:
            self.assertNotEqual((await plan(text, installed, {}, {}))['decision'], 'execute')
        literal = await plan('输入打开Word Body。', apps, {}, {})
        self.assertEqual(literal['steps'], [{'op': 'keyboard.text', 'text': '打开Word Body。'}])

    async def test_negation_questions_and_unknown_objects_do_not_execute(self):
        for text in ['不要打开苹果浏览器', '不要打开微信', '别打开Safari，然后退出微信', '打开微信吗？', '如果我说打开微信', '打开一个不存在的软件', '帮我给老板发消息', '先不发送', '发送吗？', '打开微信然后发送']:
            with self.subTest(text=text):
                result = await plan(text, APPS, {}, {})
                self.assertNotEqual(result['decision'], 'execute')
                self.assertEqual(result['steps'], [])

        missing = await plan('打开苹果浏览器', [APPS[0]], {}, {})
        self.assertNotEqual(missing['decision'], 'execute')
        greeting = await plan('你好。', APPS, {}, {})
        self.assertEqual((greeting['decision'], greeting['source']), ('reply', 'local'))

    async def test_multistep_is_complete_and_ordered(self):
        result = await plan('先打开Safari然后打开微信', APPS, {}, {})
        self.assertEqual([s['appID'] for s in result['steps']], ['com.apple.Safari', 'com.tencent.xinWeChat'])
        result = await plan('先打开Safari然后删除文件', APPS, {}, {})
        self.assertEqual(result['steps'], [])

    async def test_context_volume_adjustment_does_not_guess(self):
        result = await plan('声音小一点', APPS, {'volume': .4}, {})
        self.assertEqual(result['steps'], [{'op': 'volume.set', 'value': .3}])
        result = await plan('声音小一点', APPS, {}, {})
        self.assertEqual(result['steps'], [])

    def test_entire_plan_rejects_a_later_invalid_action(self):
        safe = {'op': 'app.open', 'appID': APPS[0]['id']}
        invalid = [
            {'op': 'shell', 'command': 'anything'},
            {'op': 'keyboard.key', 'key': 'return'},
            {'op': 'dialog.send'},
            {'op': 'keyboard.text', 'text': '你好', 'enter': True},
            {'op': 'app.open', 'appID': 'com.missing.app'},
            {'op': 'url.open', 'url': 'javascript:alert(1)'},
            {'op': 'volume.set', 'value': True},
            {'op': 'volume.set', 'muted': 1},
            {'op': 'volume.set', 'value': float('nan')},
            {'op': 'folder.open', 'name': '/private'},
        ]
        for action in invalid:
            with self.subTest(action=action):
                with self.assertRaises(ValueError):
                    validate_plan({'decision': 'execute', 'steps': [safe, action]}, APPS)
        with self.assertRaises(ValueError):
            validate_plan({'decision': 'execute', 'source': 'local', 'steps': [{'op': 'dialog.send'}]}, APPS)

    def test_valid_manual_input_and_limits(self):
        self.assertEqual(validate_action({'op': 'keyboard.key', 'key': 'a', 'modifiers': ['command']})['key'], 'a')
        for action in [{'op': 'pointer.move', 'dx': 9999, 'dy': 1}, {'op': 'keyboard.key', 'key': 'not a key'}, {'op': 'keyboard.text', 'text': ''}, {'op': 'volume.set'}]:
            with self.assertRaises(ValueError):
                validate_action(action)
        for decision, steps in [('execute', []), ('reply', [{'op': 'system.key', 'name': 'copy'}]), ('execute', [{'op': 'system.key', 'name': 'copy'}] * 9)]:
            with self.assertRaises(ValueError):
                validate_plan({'decision': decision, 'steps': steps}, APPS)


if __name__ == '__main__':
    unittest.main()
