"""Build the isolated test app so macOS grants it its own input permission."""
from pathlib import Path
import argparse
import plistlib
import shutil
import subprocess


ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / "build/agent-preview/掌控思考测试.app"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--sdk", type=Path, help="与本机 Swift 编译器配套的 macOS SDK")
    args = parser.parse_args()
    contents = APP / "Contents"
    (contents / "MacOS").mkdir(parents=True, exist_ok=True)
    (contents / "Resources").mkdir(exist_ok=True)
    cache = ROOT / "build/swift-module-cache"
    cache.mkdir(parents=True, exist_ok=True)
    sdk = str(args.sdk) if args.sdk else subprocess.check_output(["xcrun", "--show-sdk-path"], text=True).strip()
    subprocess.run([
        "xcrun", "swiftc", "-swift-version", "6", "-parse-as-library", "-O",
        "-module-cache-path", str(cache), "-target", "arm64-apple-macos15.0", "-sdk", sdk,
        str(ROOT / "native/NativeActions.swift"), str(ROOT / "native/Configuration.swift"),
        str(Path(__file__).with_name("NativeTaskHost.swift")),
        "-o", str(contents / "MacOS/PalmTaskHelper")], check=True)
    shutil.copy2(ROOT / "phone/icon-512.png", contents / "Resources/AppIcon.png")
    info = {
        "CFBundleIdentifier": "dev.iphonecomputer.zhangkong.agenttest",
        "CFBundleName": "掌控思考测试", "CFBundleDisplayName": "掌控思考测试",
        "CFBundleExecutable": "PalmTaskHelper", "CFBundlePackageType": "APPL",
        "CFBundleShortVersionString": "0.1.0", "CFBundleVersion": "1",
        "LSUIElement": True, "LSMinimumSystemVersion": "15.0",
        "CFBundleIconFile": "AppIcon.png",
    }
    (contents / "Info.plist").write_bytes(plistlib.dumps(info))
    subprocess.run(["/usr/bin/codesign", "--force", "--sign", "-", str(APP)], check=True)
    print(APP)


if __name__ == "__main__":
    main()
