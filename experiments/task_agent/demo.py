"""In-memory computer for the isolated task rehearsal; never controls the Mac."""
import copy
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from backend.task_agent import TASK_OPS, FOLDERS, validate_task_action

APPS = [
    {"id": "com.apple.finder", "name": "访达"},
    {"id": "com.apple.Safari", "name": "Safari"},
    {"id": "com.apple.Notes", "name": "备忘录"},
    {"id": "com.tencent.xinWeChat", "name": "微信"},
    {"id": "com.tencent.workbuddy.mac", "name": "WorkBuddy"},
]
SCENARIOS = {"normal", "empty", "open-fails"}


class DemoComputer:
    """All state lives in this object's memory. Never reads user files or launches apps."""
    simulated = True
    allowed_ops = TASK_OPS
    def __init__(self, scenario="normal", today=None):
        if scenario not in SCENARIOS:
            raise ValueError("测试场景不正确")
        self.scenario = scenario
        self.today = today or datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat()
        yesterday = (datetime.fromisoformat(self.today) - timedelta(days=1)).date().isoformat()
        self.apps = copy.deepcopy(APPS)
        self.front = self.apps[0]
        self.volume = 0.5
        self.muted = False
        self.draft = ""
        self.folder = None
        self.url = None
        self.opened_file = None
        self.known_files = {}
        self.records = []
        self.files = [] if scenario == "empty" else [
            {"id": "demo-pdf-a", "name": "课程笔记.pdf", "folder": "downloads", "added": self.today + "T09:20:00"},
            {"id": "demo-pdf-b", "name": "作业要求.pdf", "folder": "downloads", "added": self.today + "T08:10:00"},
            {"id": "demo-pdf-c", "name": "上周讲义.pdf", "folder": "downloads", "added": yesterday + "T16:00:00"},
            {"id": "demo-doc-a", "name": "课堂记录.docx", "folder": "documents", "added": self.today + "T08:00:00"},
        ]

    def context(self):
        return {"frontApp": dict(self.front), "volume": self.volume}

    def validate(self, action, *, direct_input=False):
        return validate_task_action(action, self.apps, direct_input=direct_input)

    async def perform(self, action, *, direct_input=False):
        return self.call(action, direct_input=direct_input)

    def call(self, action, *, direct_input=False):
        action = validate_task_action(action, self.apps, direct_input=direct_input)
        op, data = action["op"], {}
        message = ""
        ok = True
        if op == "apps.list":
            data, message = {"apps": copy.deepcopy(self.apps)}, "读取了示例应用列表"
        elif op == "apps.front":
            data, message = {"app": dict(self.front)}, "示例当前应用：" + self.front["name"]
        elif op == "volume.get":
            data, message = {"value": self.volume, "muted": self.muted}, "示例音量为 %d%%" % round(self.volume * 100)
        elif op == "app.open":
            self.front = next(dict(app) for app in self.apps if app["id"] == action["appID"])
            data, message = {"app": dict(self.front)}, "打开 " + self.front["name"]
        elif op == "folder.open":
            self.folder = action["name"]
            self.front = dict(self.apps[0])
            data, message = {"folder": self.folder}, "打开" + FOLDERS[self.folder] + "文件夹"
        elif op == "url.open":
            self.url = action["url"]
            self.front = next(dict(app) for app in self.apps if app["id"] == action.get("appID", "com.apple.Safari"))
            data, message = {"url": self.url}, "打开网页 " + self.url
        elif op == "volume.set":
            self.volume = action.get("value", self.volume)
            self.muted = action.get("muted", self.muted)
            data, message = {"value": self.volume, "muted": self.muted}, "设置示例音量为 %d%%" % round(self.volume * 100)
        elif op == "keyboard.text":
            self.draft = action["text"]
            data, message = {"text": self.draft, "submitted": False}, "写入草稿：" + self.draft[:100]
        elif op in {"app.hide", "app.quit", "system.key", "media.key", "dialog.send", "keyboard.key"}:
            data, message = {"action": dict(action)}, "模拟完成该操作"
        elif op == "files.search":
            files = [dict(f) for f in self.files if f["folder"] == action["folder"]
                     and (action["extension"] == "*" or f["name"].lower().endswith("." + action["extension"]))
                     and (action["period"] == "all" or f["added"].startswith(self.today))
                     and action["query"].casefold() in f["name"].casefold()]
            files.sort(key=lambda f: (f["added"], f["id"]), reverse=True)
            self.known_files = {f["id"]: dict(f) for f in files}
            data = {"files": files, "complete": True, "date": self.today, "source": "demo"}
            message = "找到 %d 个示例文件" % len(files)
        elif op == "files.open":
            file = self.known_files.get(action["fileID"])
            if file is None:
                raise ValueError("助手选择的文件没有出现在查找结果里，演练已停止。")
            if self.scenario == "open-fails":
                ok, message = False, "模拟：文件无法打开。已停止后续步骤，不自动重试。"
            else:
                self.opened_file = file["id"]
                data, message = {"file": dict(file)}, "打开 " + file["name"]
        result = {"ok": ok, "message": message, "data": data, "simulated": True}
        self.records.append({"action": dict(action), "result": copy.deepcopy(result)})
        return result
