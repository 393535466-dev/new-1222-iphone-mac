"""Build the local helper with OpenSkydive’s own macOS launcher."""
from pathlib import Path
import os
import plistlib
import shutil
import subprocess
import sys
from open_skydive import bundle as b

UPSTREAM = "abb3c50525afcb234c7387a5ac45c18e8ad8f332"
home = Path.home() / ".palm-skydive"
checkout = home / "upstream"
os.umask(0o077)
sdk = Path("/Library/Developer/CommandLineTools/SDKs/MacOSX26.5.sdk")
if sdk.exists():
    os.environ.setdefault("SDKROOT", str(sdk))
if subprocess.check_output(["git", "-C", str(checkout), "rev-parse", "HEAD"], text=True).strip() != UPSTREAM:
    raise SystemExit("需要文档指定的 OpenSkydive 版本")
if Path(sys.prefix).resolve() != (checkout / ".venv").resolve():
    raise SystemExit("请使用 OpenSkydive 自己的 Python 环境")
b.APP_NAME = "ZhangKongDesktop"
b.BUNDLE_IDENTIFIER = "dev.iphonecomputer.zhangkong.desktop"
b.LOG_NAME = ".palm-skydive/zhangkong-desktop.log"
root = Path.home() / "Applications/ZhangKongDesktop.app"
contents = root / "Contents"
for folder in ["MacOS", "Resources"]:
    (contents / folder).mkdir(parents=True, exist_ok=True)
bridge = contents / "Resources/sky_bridge.py"
shutil.copyfile(Path(__file__).with_name("sky_bridge.py"), bridge)
shutil.copyfile(Path(__file__).with_name("sky_coordinates.py"), bridge.with_name("sky_coordinates.py"))
shutil.copyfile(Path(__file__).resolve().parents[1] / "third_party_licenses/open-skydive/LICENSE",
                contents / "Resources/OpenSkydive-LICENSE.txt")
b.write_info_plist(contents / "Info.plist")
info = contents / "Info.plist"
metadata = plistlib.loads(info.read_bytes())
metadata["LSUIElement"] = True
info.write_bytes(plistlib.dumps(metadata))
b.write_launcher(contents / "MacOS/ZhangKongDesktop", checkout, Path(sys.executable), bridge)
b.write_icon(contents / "Resources/ZhangKongDesktop.icns")
subprocess.run(["codesign", "--force", "--sign", "-", str(root)], check=True)
subprocess.run(["codesign", "--verify", "--deep", "--strict", str(root)], check=True)
subprocess.run([str(contents / "MacOS/ZhangKongDesktop")], check=True, timeout=25,
               env=dict(os.environ, ZHANGKONG_DESKTOP_CHECK="1"))
print(root)
