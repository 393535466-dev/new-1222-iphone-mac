import json
import unittest
from backend.automatic import route
from backend.task_agent import parse_tool_response

APPS = [{"name": "微信", "id": "com.tencent.xinWeChat"}, {"name": "Safari", "id": "com.apple.Safari"}]


class AutomaticTests(unittest.TestCase):
    def test_short_requests(self):
        for text in ("打开微信", "请帮我打开微信好吗？", "帮我打开一下微信。", "把微信打开", "能不能帮我打开微信？", "Open WeChat."):
            with self.subTest(text=text):
                kind, result = route(text, APPS)
                self.assertEqual(kind, "local")
                self.assertEqual(result["steps"], [{"op": "app.open", "appID": APPS[0]["id"]}])
        self.assertEqual(route("音量调到50%", APPS)[1]["steps"], [{"op": "volume.set", "value": .5}])
        self.assertEqual(route("取消静音", APPS)[1]["steps"][0]["muted"], False)
        self.assertEqual(len(route("打开微信然后打开 Safari", APPS)[1]["steps"]), 2)

    def test_keep_literals(self):
        body = "Don't click Send! 打开微信，然后点击按钮。"
        for prefix in ("输入", "请帮我输入：", "Type ", "在微信里输入"):
            kind, result = route(prefix + body, APPS)
            self.assertEqual(kind, "local")
            self.assertEqual(result["steps"][-1], {"op": "keyboard.text", "text": body})

    def test_screen_examples(self):
        for text in ("打开 Chrome，搜索 GitHub Actions", "请帮我点一下右上角的登录按钮",
                     "把当前网页放大一级", "在 Safari 里搜索 OpenSkydive", "总结一下当前网页",
                     "帮我识别屏幕上的文字", "Scroll down two pages", "Click the top left button"):
            with self.subTest(text=text):
                self.assertEqual(route(text, APPS), ("desktop", text))

    def test_ambiguous_negation_or_question_never_click(self):
        for text in ("不要点击右上角", "别打开微信", "如果打开微信", "点击这个", "点一下那里",
                     "打开那个", "Don't click this button", "输入", "停止"):
            self.assertEqual(route(text, APPS)[0], "clarify", text)
        for text in ("怎么打开微信？", "How do I click a button?", "当前音量是多少", "提问，网页怎么放大"):
            self.assertEqual(route(text, APPS)[0], "standard", text)

    def test_model_cannot_inject_task_or_mix_actions(self):
        call = {"type":"function", "function":{"name":"request_desktop", "arguments":"{}"}}
        calls = [call]
        envelope = {"choices":[{"message":{"tool_calls":calls},"finish_reason":"tool_calls"}]}
        self.assertEqual(parse_tool_response(envelope, desktop=True)["decision"], "desktop")
        with self.assertRaises(ValueError):
            parse_tool_response(envelope)
        calls.append(call)
        with self.assertRaises(ValueError):
            parse_tool_response(envelope, desktop=True)
        calls.pop()
        call["function"]["arguments"] = json.dumps({"text":"substituted task"})
        with self.assertRaises(ValueError):
            parse_tool_response(envelope, desktop=True)
