"""Build the newly written, self-contained Mac homework app."""
import argparse
import os
from pathlib import Path
import plistlib
import re
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--sdk', default='/Library/Developer/CommandLineTools/SDKs/MacOSX26.5.sdk')
parser.add_argument('--skip-server', action='store_true', help='reuse this project\'s previously built server')
parser.add_argument('--app-output', type=Path, default=ROOT / 'build/掌控.app')
args = parser.parse_args()
build = ROOT / 'build'
build.mkdir(exist_ok=True)
env = os.environ.copy()
env['PYINSTALLER_CONFIG_DIR'] = str(ROOT / 'local-cache/pyinstaller')
python = ROOT / '.venv/bin/python'
if not python.exists():
    raise SystemExit('请先按README中的构建说明创建本工程的隔离开发环境。')


def run(command):
    print('构建步骤：' + ' '.join(map(str, command[:3])), flush=True)
    subprocess.run(list(map(str, command)), cwd=ROOT, env=env, check=True)


if not args.skip_server:
    run([python, '-m', 'PyInstaller', '--noconfirm', '--onedir', '--name', 'PhoneMacServer',
         '--distpath', build / 'server', '--workpath', build / 'pyinstaller',
         '--specpath', build / 'packaging', '--collect-data', 'certifi',
         '--hidden-import', 'backend.server', '--hidden-import', 'backend.planner',
         '--hidden-import', 'backend.speech', ROOT / 'scripts/server-entry.py'])
server = build / 'server/PhoneMacServer'
if not (server / 'PhoneMacServer').is_file():
    raise SystemExit('缺少本工程的服务程序，请先执行完整构建。')
run([server / 'PhoneMacServer', '--help'])
run([sys.executable, ROOT / 'scripts/branding.py'])

app = args.app_output.resolve()
if (ROOT / 'build').resolve() not in app.parents or app.suffix != '.app':
    raise SystemExit('应用输出必须是本工程build目录里的.app文件夹。')
if app.exists():
    active = subprocess.run(['lsof', '-t', str(app / 'Contents/MacOS/PhoneMacRebuild')], capture_output=True, text=True)
    if active.stdout.strip():
        raise SystemExit('请先退出当前掌控，或用 --app-output build/candidate/掌控.app 构建候选版。')
    shutil.rmtree(app)
contents = app / 'Contents'
resources = contents / 'Resources'
(contents / 'MacOS').mkdir(parents=True)
resources.mkdir()
run(['xcrun', 'swiftc', '-swift-version', '6', '-parse-as-library', '-O',
     '-module-cache-path', build / 'swift-module-cache', '-target', 'arm64-apple-macos15.0',
     '-sdk', args.sdk, *sorted((ROOT / 'native').glob('*.swift')),
     '-o', contents / 'MacOS/PhoneMacRebuild'])
with (ROOT / 'native/Info.plist').open('rb') as file:
    info = plistlib.load(file)
if not re.fullmatch(r'\d+\.\d+\.\d+', info.get('CFBundleShortVersionString', '')) or not info.get('CFBundleVersion', '').isdecimal():
    raise SystemExit('请在 native/Info.plist 中填写有效版本号和构建号。')
source_commit = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip()
source_dirty = bool(subprocess.check_output(['git', 'status', '--porcelain'], cwd=ROOT, text=True).strip())
info.update(CFBundleIdentifier='dev.iphonecomputer.zhangkong', CFBundleExecutable='PhoneMacRebuild',
            CFBundleName='掌控', CFBundleDisplayName='掌控',
            ZhangKongSourceCommit=source_commit, ZhangKongSourceDirty=source_dirty,
            CFBundleIconFile='AppIcon', LSUIElement=True)
with (contents / 'Info.plist').open('wb') as file:
    plistlib.dump(info, file)
(contents / 'PkgInfo').write_bytes(b'APPL????')
shutil.copytree(server, resources / 'server', symlinks=True)
shutil.copytree(ROOT / 'phone', resources / 'phone')

# All brand surfaces derive from the same user-supplied artwork.
shutil.copy2(ROOT / 'branding/AppIcon.icns', resources / 'AppIcon.icns')
shutil.copy2(ROOT / 'branding/MenuBarIcon.png', resources / 'MenuBarIcon.png')
shutil.copy2(ROOT / 'branding/BrandLockup.png', resources / 'BrandLockup.png')

notice = resources / '第三方组件说明.txt'
notice.write_text('掌控 1.3 通过本机组件接入 OpenSkydive（Apache-2.0）。第三方组件使用各自许可。\n'
                  'Python (PSF License)、aiohttp (Apache-2.0)、certifi (MPL-2.0)、PyInstaller (GPL with bootloader exception)。\n'
                  '完整版本见源码requirements.lock.txt。功能图标采用Apple系统SF Symbols；品牌图形及中英文标识由用户提供。\n'
                  '页面内拼音词库衍生自 Android Open Source Project PinyinIME（Apache-2.0），来源、修改说明及许可全文见 phone/pinyin-data/source.json 和 NOTICE。\n', encoding='utf-8')
run(['codesign', '--force', '--timestamp=none', '--sign', '-', app])
run(['codesign', '--verify', '--deep', '--strict', app])
print('已生成全新开发版：' + str(app))
