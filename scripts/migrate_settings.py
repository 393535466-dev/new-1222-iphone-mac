"""Explicit, local-only import of a user's existing provider settings.

Does nothing without --apply. Does not import product code, pairings or histories.
"""
import argparse
import json
import os
from pathlib import Path
import tempfile
from urllib.parse import urlsplit

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--apply', action='store_true')
args = parser.parse_args()
base = Path.home() / 'Library/Application Support'
sources = [base / 'iPhone Computer Next/ai-config.json', base / 'CmdPalm AI/ai-config.json']
target = base / 'PhoneMacRebuild/config.json'
if not args.apply:
    print('未读取任何密钥。显式加 --apply 后，仅本机读取此前版本的模型/语音设置，填入掌控尚未填写的项目；不导入代码、配对或历史。')
    raise SystemExit(0)


def read_private(path):
    if not path.exists():
        return {}
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 1024 * 1024 or path.stat().st_uid != os.getuid():
        raise SystemExit('配置文件类型、大小或所有者不符合预期，已停止，未导入。')
    with path.open(encoding='utf-8') as file:
        value = json.load(file)
    if not isinstance(value, dict):
        raise SystemExit('配置格式不符合预期，已停止，未导入。')
    return value


def atomic(path, value):
    descriptor, temporary = tempfile.mkstemp(prefix='.provider-import-', dir=path.parent)
    try:
        with os.fdopen(descriptor, 'w', encoding='utf-8') as file:
            os.chmod(temporary, 0o600)
            json.dump(value, file, ensure_ascii=False, indent=2)
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary, path)
        os.chmod(path, 0o600)
    finally:
        Path(temporary).unlink(missing_ok=True)


config = read_private(target)
ai, speech = config.setdefault('ai', {}), config.setdefault('speech', {})
if not isinstance(ai, dict) or not isinstance(speech, dict):
    raise SystemExit('掌控当前配置格式不正确，未覆盖。')
changed = {'模型服务': False, '语音服务': False}
for source in sources:
    previous = read_private(source)
    provider = previous.get('provider', 'deepseek')
    candidate = previous.get(provider, {}) if provider in ('deepseek', 'qwen') else {}
    if isinstance(candidate, dict) and isinstance(candidate.get('apiKey'), str) and candidate['apiKey'].strip() and not ai.get('apiKey'):
        endpoint = candidate.get('baseURL') or ('https://api.deepseek.com/v1' if provider == 'deepseek' else 'https://dashscope.aliyuncs.com/compatible-mode/v1')
        parsed = urlsplit(endpoint)
        if parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password or parsed.query:
            raise SystemExit('此前模型服务地址格式不符合预期，未导入。')
        ai.update(provider=provider, apiKey=candidate['apiKey'], baseURL=endpoint, model=candidate.get('model') or ('deepseek-flash' if provider == 'deepseek' else 'qwen-flash'))
        changed['模型服务'] = True
    candidate = previous.get('speech', {})
    if isinstance(candidate, dict) and isinstance(candidate.get('apiKey'), str) and candidate['apiKey'].strip() and not speech.get('apiKey'):
        speech.update(provider='aliyun', apiKey=candidate['apiKey'], model=candidate.get('model') or 'qwen3-asr-flash-realtime', workspace=candidate.get('workspace', ''), endpoint=candidate.get('endpoint', ''))
        changed['语音服务'] = True
if any(changed.values()):
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(target.parent, 0o700)
    if target.exists():
        atomic(target.with_name('config.before-provider-import.json'), read_private(target))
    config['allowShell'] = False
    atomic(target, config)
for label, did_change in changed.items():
    has_key = bool(config['ai' if label == '模型服务' else 'speech'].get('apiKey'))
    print(label + ('：已在本机迁移' if did_change else '：保留当前已填写配置' if has_key else '：未找到可用配置'))
print('未输出任何密钥。请退出掌控后重新打开，让界面和服务读取本机配置。')
