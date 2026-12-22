"""Package the approved transparent artwork into product icon sizes."""
import base64
from pathlib import Path
import shutil
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
BRANDING = ROOT / 'branding'
PHONE = ROOT / 'phone'


def run(*args):
    subprocess.run(list(map(str, args)), check=True, stdout=subprocess.DEVNULL)


def main():
    mark = BRANDING / 'source/mark-transparent.png'
    lockup = BRANDING / 'source/lockup-transparent.png'
    if not mark.is_file() or not lockup.is_file():
        raise SystemExit('缺少透明品牌资源：branding/source/mark-transparent.png 与 lockup-transparent.png。')
    # The mark source is square. Keep alpha throughout; never add a background tile.
    encoded = base64.b64encode(mark.read_bytes()).decode('ascii')
    svg = ('<svg xmlns="http://www.w3.org/2000/svg" width="1024" height="1024" viewBox="0 0 1024 1024">'
           '<title>掌控 · Palm Control</title>'
           '<image width="1024" height="1024" href="data:image/png;base64,' + encoded + '"/></svg>\n')
    (PHONE / 'icon.svg').write_text(svg, encoding='utf-8')
    (BRANDING / '掌控-Logo.svg').write_text(svg, encoding='utf-8')
    # sips preserves PNG alpha; Quick Look would flatten the source onto white.
    with tempfile.TemporaryDirectory(prefix='zhangkong-brand-') as temporary:
        work = Path(temporary)
        rendered = BRANDING / 'AppIcon-1024.png'
        run('sips', '-z', 1024, 1024, mark, '--out', rendered)
        for name, size in (('icon-192.png', 192), ('icon-512.png', 512), ('apple-touch-icon.png', 180)):
            run('sips', '-z', size, size, rendered, '--out', PHONE / name)
        run('sips', '-z', 36, 36, rendered, '--out', BRANDING / 'MenuBarIcon.png')
        run('sips', '-Z', '1200', lockup, '--out', BRANDING / 'BrandLockup.png')
        iconset = work / 'AppIcon.iconset'
        iconset.mkdir()
        for size in (16, 32, 128, 256, 512):
            for scale in (1, 2):
                suffix = '@2x' if scale == 2 else ''
                run('sips', '-z', size * scale, size * scale, rendered,
                    '--out', iconset / f'icon_{size}x{size}{suffix}.png')
        run('iconutil', '-c', 'icns', iconset, '-o', BRANDING / 'AppIcon.icns')
        # Keep the build folder's icon previews in sync with the packaged icon.
        build = ROOT / 'build'
        build.mkdir(exist_ok=True)
        shutil.copytree(iconset, build / iconset.name, dirs_exist_ok=True)
        for name in ('icon-source.png', 'icon.svg.png'):
            shutil.copyfile(rendered, build / name)
    print('已生成透明底的应用、菜单栏、手机主屏幕及中英文组合标识。')


if __name__ == '__main__':
    main()
