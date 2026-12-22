"""Reproduce the local keyboard dictionary from pinned, hash-checked AOSP data."""
import base64
import hashlib
import json
from pathlib import Path
import re
import ssl
import urllib.request
import certifi

ROOT = Path(__file__).resolve().parents[1]
COMMIT = '49aebad1c1cfbbcaa9288ffed5161e79e57c3679'
BASE = 'https://android.googlesource.com/platform/packages/inputmethods/PinyinIME/+/' + COMMIT + '/'
FILES = {
    'jni/data/rawdict_utf16_65105_freq.txt': '408700f28a56091fa07f3b849a0f134fbfc71e6b2ae9b3f52973a5b076f599ff',
    'NOTICE': 'b5830d96fb5a7e7e7ebcc295f352846b4b998e78fdc8f9aa68e134d2e4b39986',
}


def source(name, checksum):
    target = ROOT / 'local-cache/pinyin-source' / COMMIT / Path(name).name
    if not target.exists():
        context = ssl.create_default_context(cafile=certifi.where())
        with urllib.request.urlopen(BASE + name + '?format=TEXT', context=context, timeout=30) as response:
            value = base64.b64decode(response.read())
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(value)
    value = target.read_bytes()
    if hashlib.sha256(value).hexdigest() != checksum:
        raise ValueError('Source checksum mismatch: ' + name)
    return value


def main():
    raw = {name: source(name, digest) for name, digest in FILES.items()}
    entries = {}
    for line in raw['jni/data/rawdict_utf16_65105_freq.txt'].decode('utf-16').splitlines():
        word, frequency, _, *syllables = line.split()
        if not syllables or not all(re.fullmatch('[a-z]+', s) for s in syllables):
            raise ValueError('Unexpected source spelling')
        key = ("'".join(syllables), word)
        entries[key] = max(entries.get(key, 0), round(float(frequency), 3))
    # Project-authored everyday computer vocabulary, separate from the upstream data.
    extra = [('wei xin', '微信', 30000), ('zhang kong', '掌控', 10000),
             ('liu lan qi', '浏览器', 10000), ('shu ru fa', '输入法', 12000),
             ('chu kong ban', '触控板', 8000), ('jie ping', '截屏', 8000),
             ('er wei ma', '二维码', 8000), ('wang ye', '网页', 16000)]
    for spelling, word, frequency in extra:
        key = (spelling.replace(' ', "'"), word)
        entries[key] = max(entries.get(key, 0), frequency)
    rows = [[spelling, word, frequency] for (spelling, word), frequency in entries.items()]
    rows.sort(key=lambda row: (-row[2], row[0], row[1]))
    output = ROOT / 'phone/pinyin-data'
    output.mkdir(parents=True, exist_ok=True)
    generated = json.dumps({'version': 1, 'entries': rows}, ensure_ascii=False, separators=(',', ':')).encode()
    (output / 'dict.json').write_bytes(generated)
    (output / 'NOTICE').write_bytes(raw['NOTICE'])
    manifest = {'upstream': BASE, 'commit': COMMIT, 'license': 'Apache-2.0', 'sourceSHA256': FILES,
                'modifications': 'Decoded UTF-16, normalized syllables, rounded frequencies, sorted, added project-authored computer vocabulary.',
                'entries': len(rows), 'dictionarySHA256': hashlib.sha256(generated).hexdigest(), 'dictionaryBytes': len(generated)}
    (output / 'source.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    license_dir = ROOT / 'third_party_licenses/aosp-pinyin'
    license_dir.mkdir(parents=True, exist_ok=True)
    (license_dir / 'NOTICE').write_bytes(raw['NOTICE'])
    print(json.dumps(manifest, ensure_ascii=False))


if __name__ == '__main__':
    main()
