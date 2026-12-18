"""Compile the native Android text editor into a private copy of Zan's APK shell."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
from zipfile import ZipFile
import tempfile
from PIL import Image


def latest(folder, suffix):
    versions = [p for p in folder.iterdir() if (p / suffix).is_file() and
                p.name.removeprefix('android-').replace('.', '').isdigit()]
    if not versions:
        raise SystemExit(f'No {suffix} under {folder}. Check ANDROID_HOME.')
    version = max(versions, key=lambda p: tuple(map(int, p.name.removeprefix('android-').split('.'))))
    return version / suffix


def sdk_tools():
    home = os.getenv('ANDROID_HOME') or os.getenv('ANDROID_SDK_ROOT')
    sdk = Path(home) if home else Path(os.environ.get('LOCALAPPDATA', '')) / 'Android/Sdk'
    if os.getenv('ZANDESK_BUILD_TOOLS'):
        return (sdk / 'platforms' / os.environ['ZANDESK_PLATFORM'] / 'android.jar',
                sdk / 'build-tools' / os.environ['ZANDESK_BUILD_TOOLS'])
    return latest(sdk / 'platforms', 'android.jar'), latest(sdk / 'build-tools', 'lib/d8.jar').parents[1]


def build(compiler, output):
    android, tools = sdk_tools()
    d8 = tools / 'lib/d8.jar'
    base = Path(shutil.which(compiler) or compiler).resolve().parent
    shell = os.getenv('ZAN_APK_SHELL')
    candidates = [Path(shell)] if shell else [base / 'apk-shell', base.parent / 'toolchain/apk-shell',
                                             base.parent.parent / 'toolchain/apk-shell']
    template = next((p for p in candidates if (p / 'classes.dex').is_file()), None)
    if not template or template.resolve() == output.resolve():
        raise SystemExit('Set ZAN_APK_SHELL to the original Zan APK shell directory.')
    shutil.copytree(template, output, dirs_exist_ok=True, ignore=shutil.ignore_patterns('java', 'classes.dex'))
    with tempfile.TemporaryDirectory() as temp:
        # Compile an app-specific manifest so unused SDK storage/media grants are absent.
        version = Path('VERSION').read_text().strip()
        major, minor, patch = map(int, version.split('.'))
        code = major * 1000000 + minor * 1000 + patch
        if not (0 <= minor < 1000 and 0 <= patch < 1000 and 1 <= code <= 2100000000):
            raise ValueError('Version outside Android versionCode range')
        manifest = Path(temp) / 'AndroidManifest.xml'
        text = Path('tools/AndroidManifest.xml.in').read_text()
        manifest.write_text(text.replace('@CODE@', str(code)).replace('@VERSION@', version))
        aapt = tools / ('aapt.exe' if os.name == 'nt' else 'aapt')
        archive = Path(temp) / 'shell.apk'
        with Image.open('icons/ZanDesk.png') as logo:
            for dpi, size in zip(['mdpi', 'hdpi', 'xhdpi', 'xxhdpi', 'xxxhdpi'], [48, 72, 96, 144, 192]):
                logo.convert('RGBA').resize((size, size), Image.Resampling.LANCZOS).save(
                    output / f'res/mipmap-{dpi}/ic_launcher.png')
        subprocess.run([aapt, 'package', '-f', '-M', manifest, '-I', android, '-S', output / 'res', '-F', archive], check=True)
        with ZipFile(archive) as z:
            (output / 'AndroidManifest.xml.bin').write_bytes(z.read('AndroidManifest.xml'))
            (output / 'resources.arsc').write_bytes(z.read('resources.arsc'))
        jdk = Path(os.environ['JAVA_HOME']) / 'bin' if os.getenv('ZANDESK_BUILD_TOOLS') else Path()
        subprocess.run([jdk / 'javac', '--release', '8', '-encoding', 'UTF-8', '-classpath', android,
                        '-d', temp, 'client/DeskAndroidEditor.java'], check=True)
        subprocess.run([jdk / 'java', '-cp', d8, 'com.android.tools.r8.D8', '--min-api', '28',
                        '--lib', android, '--output', output, template / 'classes.dex',
                        *Path(temp).rglob('*.class')], check=True)


if __name__ == '__main__':
    build(sys.argv[1], Path(sys.argv[2]))
