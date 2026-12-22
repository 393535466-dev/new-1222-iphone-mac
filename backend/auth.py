"""配对、令牌和设备设置；仅持久化令牌摘要。"""
import collections
import hashlib
import hmac
import json
import os
from pathlib import Path
import secrets
import time
import uuid


def atomic_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary = path.with_name(path.name + "." + secrets.token_hex(6) + ".tmp")
    try:
        fd = os.open(str(temporary), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(value, stream, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(str(temporary), str(path))
        os.chmod(str(path), 0o600)
    finally:
        if temporary.exists():
            temporary.unlink()


class AuthError(ValueError):
    pass


class AuthStore:
    def __init__(self, data_dir, clock=time.time):
        self.path = Path(data_dir) / "devices.json"
        self.clock = clock
        self.devices = {}
        self.attempts = collections.defaultdict(collections.deque)
        if self.path.exists():
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict) or not isinstance(raw.get("devices"), dict):
                raise AuthError("设备记录损坏，请备份后修复新应用的数据目录")
            self.devices = raw["devices"]
            for key, device in self.devices.items():
                if not isinstance(device, dict) or device.get("id") != key or not isinstance(device.get("tokenHash"), str):
                    raise AuthError("设备记录格式不正确，未覆盖原文件")
        self.rotate()

    def save(self):
        atomic_json(self.path, {"version": 1, "devices": self.devices})

    def rotate(self):
        self.code = secrets.token_urlsafe(32)
        self.pin = "%06d" % secrets.randbelow(1000000)
        self.expires = self.clock() + 300
        self.consumed = False

    @property
    def available(self):
        return not self.consumed and self.clock() < self.expires

    def pair(self, code, device_name, peer="unknown"):
        now = self.clock()
        attempts = self.attempts[peer]
        while attempts and attempts[0] <= now - 60:
            attempts.popleft()
        if len(attempts) >= 5:
            raise AuthError("配对尝试过于频繁，请一分钟后再试")
        attempts.append(now)
        if not isinstance(code, str) or len(code) > 256 or not self.available:
            raise AuthError("配对码已过期或已使用，请在 Mac 上刷新")
        if not (hmac.compare_digest(code.encode(), self.code.encode()) or hmac.compare_digest(code.encode(), self.pin.encode())):
            raise AuthError("配对码不正确")
        if not isinstance(device_name, str) or not device_name.strip() or len(device_name) > 80:
            raise AuthError("设备名称需要 1 至 80 个字符")
        token = secrets.token_urlsafe(32)
        device_id = uuid.uuid4().hex
        self.devices[device_id] = {"id": device_id, "name": device_name.strip(), "tokenHash": hashlib.sha256(token.encode()).hexdigest(), "lastSeen": now, "settings": {}}
        try:
            self.save()
        except Exception:
            self.devices.pop(device_id, None)
            raise
        self.consumed = True
        return {"token": token, "deviceID": device_id}

    def authenticate(self, token):
        if not isinstance(token, str) or len(token) > 256:
            return None
        digest = hashlib.sha256(token.encode()).hexdigest()
        for device in self.devices.values():
            if hmac.compare_digest(digest, device["tokenHash"]):
                device["lastSeen"] = self.clock()
                return device["id"]
        return None

    def revoke(self, device_id):
        old = self.devices.pop(device_id, None)
        if old is not None:
            try:
                self.save()
            except Exception:
                self.devices[device_id] = old
                raise
        return old is not None

    def public_devices(self):
        return [{key: value[key] for key in ("id", "name", "lastSeen")} for value in self.devices.values()]

    def get_settings(self, device_id):
        return self.devices[device_id].get("settings", {})

    def put_settings(self, device_id, settings):
        if not isinstance(settings, dict):
            raise AuthError("设置必须是 JSON 对象")
        encoded = json.dumps(settings, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
        if len(encoded) > 256 * 1024:
            raise AuthError("设置超过 256KB，请减少按钮或导入内容")
        old = self.devices[device_id].get("settings", {})
        self.devices[device_id]["settings"] = json.loads(encoded)
        try:
            self.save()
        except Exception:
            self.devices[device_id]["settings"] = old
            raise
