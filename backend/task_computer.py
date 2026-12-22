"""Native actions and bounded metadata-only file selection for thinking mode."""
import asyncio
import copy
from datetime import datetime
import os
from pathlib import Path
import stat
import uuid
from zoneinfo import ZoneInfo
from .task_agent import TASK_OPS, validate_task_action

LIVE_OPS = TASK_OPS
EXTENSIONS = {"pdf", "txt", "docx", "xlsx", "png", "jpg"}

def failed(message):
    return {"ok": False, "message": message, "data": {}, "verification": "unverified"}


class LiveComputer:
    simulated = False
    allowed_ops = LIVE_OPS

    def __init__(self, bridge, roots=None, *, simulated=False):
        self.bridge = bridge
        self.simulated = simulated
        self.allowed_ops = LIVE_OPS - {"files.search", "files.open"} if simulated else LIVE_OPS
        self.roots = roots or {key: Path.home() / name for key, name in
                              (("downloads", "Downloads"), ("documents", "Documents"), ("desktop", "Desktop"))}
        self.today = datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat()
        self.apps = []
        self.front = None
        self.volume = None
        self.records = []
        self.known_files = {}

    async def prepare(self):
        apps, front, volume = await asyncio.gather(
            self.bridge.call({"op": "apps.list"}), self.bridge.call({"op": "apps.front"}),
            self.bridge.call({"op": "volume.get"}))
        if not apps["ok"]:
            raise ValueError("没有读到本机应用列表，已停止任务。")
        self.apps = [{"id": app["id"], "name": app["name"]} for app in apps["data"]["apps"]]
        self.front = front.get("data", {}).get("app") if front["ok"] else None
        self.volume = volume.get("data", {}).get("value") if volume["ok"] else None
        return self

    def context(self):
        context = {"frontApp": self.front} if self.front else {}
        if type(self.volume) in (int, float) and 0 <= self.volume <= 1:
            context["volume"] = self.volume
        return context

    def validate(self, action, *, direct_input=False):
        value = validate_task_action(action, self.apps, direct_input=direct_input)
        if not direct_input and value["op"] not in self.allowed_ops:
            raise ValueError("本轮不支持这项操作。")
        return value

    @staticmethod
    def identity(info):
        return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)

    def candidates(self, action):
        root = self.roots[action["folder"]].resolve(strict=True)
        candidates = []
        with os.scandir(root) as entries:
            for index, entry in enumerate(entries):
                if index >= 10000:
                    raise ValueError("文件夹条目过多，本次没有完整检查，已停止。")
                suffix = Path(entry.name).suffix.lower().lstrip(".")
                if suffix not in EXTENSIONS or (action["extension"] != "*" and suffix != action["extension"]):
                    continue
                if action["query"].casefold() not in entry.name.casefold() or entry.is_symlink():
                    continue
                info = entry.stat(follow_symlinks=False)
                if not stat.S_ISREG(info.st_mode):
                    continue
                candidates.append((Path(entry.path), self.identity(info)))
                if len(candidates) > 500:
                    raise ValueError("匹配文件超过 500 个，请加上文件名关键词后重试。")
        return root, candidates

    async def search(self, action):
        self.known_files = {}
        root, candidates = await asyncio.to_thread(self.candidates, action)
        dates = await self.bridge.call({"op": "files.dates", "paths": [str(path) for path, _ in candidates]})
        if not dates["ok"]:
            return dates
        entries = dates["data"]["entries"]
        if len(entries) != len(candidates):
            return failed("未能完整读取文件添加时间，已停止。")
        files = []
        for (path, identity), entry in zip(candidates, entries):
            if entry.get("path") != str(path):
                return failed("文件时间回执与查找对象不一致，已停止。")
            timestamp = entry.get("added")
            if not isinstance(timestamp, (float, int)):
                return failed("此文件夹有文件的添加时间不可用，无法可靠选择最新文件。")
            added = datetime.fromtimestamp(timestamp, ZoneInfo("Asia/Shanghai")).isoformat(timespec="seconds")
            if action["period"] == "today" and not added.startswith(self.today):
                continue
            file_id = uuid.uuid4().hex
            self.known_files[file_id] = {"path": path, "root": root, "identity": identity}
            files.append({"id": file_id, "name": path.name, "folder": action["folder"], "added": added})
        files.sort(key=lambda file: (file["added"], file["name"]), reverse=True)
        # We examined every candidate; retain only displayed IDs for opening.
        displayed = files[:20]
        self.known_files = {file["id"]: self.known_files[file["id"]] for file in displayed}
        return {"ok": True, "message": "找到 %d 个文件，按添加时间从新到旧显示%s。" % (len(files), "前 20 个" if len(files) > 20 else ""),
                "data": {"files": displayed, "complete": len(files) <= 20, "totalMatches": len(files),
                         "newestIncluded": True, "source": "local-metadata", "scope": "所选文件夹第一层"},
                "verification": "verified"}

    async def open_file(self, action):
        selected = self.known_files.get(action["fileID"])
        if selected is None:
            return failed("请先查找文件，再从真实回执中选择要打开的文件。")
        path = selected["path"]
        info = path.lstat()
        if (not stat.S_ISREG(info.st_mode) or path.resolve(strict=True).parent != selected["root"]
                or self.identity(info) != selected["identity"]):
            return failed("文件在查找后发生变化，本次没有打开；请重新查找。")
        result = await self.bridge.call({"op": "file.open", "path": str(path)})
        return dict(result, data={"name": path.name})

    async def perform(self, action, *, direct_input=False):
        action = self.validate(action, direct_input=direct_input)
        record = {"action": dict(action), "result": dict(failed("操作处理中断，结果未知；请查看电脑。"), simulated=self.simulated)}
        self.records.append(record)
        try:
            if action["op"] == "files.search":
                result = await self.search(action)
            elif action["op"] == "files.open":
                result = await self.open_file(action)
            else:
                result = await self.bridge.call(action)
                if result["ok"] and action["op"] == "app.open":
                    self.front = next(app for app in self.apps if app["id"] == action["appID"])
                if result["ok"] and action["op"] in {"volume.get", "volume.set"}:
                    self.volume = result.get("data", {}).get("value")
        except PermissionError:
            result = failed("系统尚未允许读取这个文件夹，请在 Mac 授权后重试。")
        except FileNotFoundError:
            result = failed("文件或文件夹已不存在，请重新查找。")
        except (OSError, ValueError, KeyError, TypeError):
            result = failed("文件信息未能完整核对，已停止当前任务。")
        result = dict(result, simulated=self.simulated)
        record["result"] = copy.deepcopy(result)
        return result
