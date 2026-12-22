"""Package a verified Git snapshot as a versioned Mac DMG and source archive."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import plistlib
import shutil
import subprocess
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]


def run(command, **kwargs):
    return subprocess.run(list(map(str, command)), cwd=ROOT, check=True, **kwargs)


def sha256(path):
    digest = hashlib.sha256()
    with path.open('rb') as source:
        for block in iter(lambda: source.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--app', type=Path, required=True)
    parser.add_argument('--verification', type=Path, required=True,
                        help='JSON containing sourceCommit and successful release checks')
    parser.add_argument('--include-build-number', action='store_true',
                        help='include the build number in the new archive name')
    args = parser.parse_args()
    app = args.app.resolve()
    with (app / 'Contents/Info.plist').open('rb') as source:
        info = plistlib.load(source)
    with (ROOT / 'native/Info.plist').open('rb') as source:
        expected = plistlib.load(source)
    commit = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip()
    if subprocess.check_output(['git', 'status', '--porcelain'], cwd=ROOT, text=True).strip():
        raise SystemExit('请先提交本次源码，再生成版本存档。不会打包未提交文件。')
    if info.get('ZhangKongSourceCommit') != commit or info.get('ZhangKongSourceDirty') is not False:
        raise SystemExit('应用必须由当前已提交源码构建。')
    version = expected['CFBundleShortVersionString']
    if any(info.get(key) != expected[key] for key in ('CFBundleShortVersionString', 'CFBundleVersion')):
        raise SystemExit('应用版本与源码版本不一致。')
    verification = json.loads(args.verification.read_text(encoding='utf-8'))
    required = {'python', 'phone', 'codesign', 'packaged_smoke'}
    checks = verification.get('checks', {})
    if verification.get('sourceCommit') != commit or not required.issubset(checks) or any(checks[key].get('exitCode') != 0 for key in required):
        raise SystemExit('缺少本次源码的成功验证记录。')
    run(['codesign', '--verify', '--deep', '--strict', app])
    release = f"{version}-{info['CFBundleVersion']}" if args.include_build_number else version
    prefix = '掌控-' + release
    destination = ROOT / 'dist' / prefix
    if destination.exists():
        raise SystemExit('该版本交付目录已经存在；请保留原存档，另起版本后再打包。')
    destination.mkdir(parents=True)
    app_zip = destination / (prefix + '-Mac-AppleSilicon.zip')
    source_zip = destination / (prefix + '-完整源码.zip')
    dmg = destination / (prefix + '-Mac-AppleSilicon.dmg')
    run(['ditto', '-c', '-k', '--sequesterRsrc', '--keepParent', app, app_zip])
    run(['git', 'archive', '--format=zip', '--prefix=掌控源码/', '--output', source_zip, commit])
    shutil.copy2(ROOT / 'docs/releases' / (version + '-安装说明.txt'), destination / '安装与使用说明.txt')
    shutil.copy2(ROOT / 'docs/releases' / (version + '-版本说明.md'), destination / '版本说明.md')
    shutil.copy2(args.verification, destination / '自动验证记录.json')
    with tempfile.TemporaryDirectory(prefix='zhangkong-dmg-') as temporary:
        stage = Path(temporary) / prefix
        stage.mkdir()
        run(['ditto', app, stage / '掌控.app'])
        (stage / 'Applications').symlink_to('/Applications', target_is_directory=True)
        shutil.copy2(destination / '安装与使用说明.txt', stage / '先读我.txt')
        run(['hdiutil', 'create', '-volname', prefix, '-srcfolder', stage,
             '-format', 'UDZO', '-ov', dmg])
    run(['hdiutil', 'verify', dmg])
    files = sorted(path for path in destination.iterdir() if path.is_file())
    manifest = {
        'product': '掌控', 'version': version, 'build': info['CFBundleVersion'],
        'sourceCommit': commit, 'gitTag': 'v' + release,
        'createdUTC': datetime.now(timezone.utc).isoformat(),
        'architecture': 'arm64', 'minimumMacOS': info['LSMinimumSystemVersion'],
        'signing': 'ad-hoc development signature', 'notarized': False,
        'runtimeSettingsIncluded': False,
        'files': [{'name': path.name, 'bytes': path.stat().st_size, 'sha256': sha256(path)} for path in files],
    }
    manifest_path = destination / '版本清单.json'
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    checksum_paths = files + [manifest_path]
    (destination / 'SHA256SUMS.txt').write_text(''.join(sha256(path) + '  ' + path.name + '\n' for path in checksum_paths), encoding='utf-8')
    delivery = destination / (prefix + '-完整交付包.zip')
    with zipfile.ZipFile(delivery, 'w', zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(destination.iterdir()):
            if path.is_file() and path != delivery:
                archive.write(path, prefix + '/' + path.name)
    print(json.dumps({'directory': str(destination), 'installer': str(dmg), 'sourceCommit': commit,
                      'delivery': str(delivery), 'deliverySHA256': sha256(delivery)}, ensure_ascii=False))


if __name__ == '__main__':
    main()
