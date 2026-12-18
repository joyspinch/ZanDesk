"""Compile the native Android text editor into a private copy of Zan's APK shell."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile


def latest(folder, suffix):
    versions = [p for p in folder.iterdir() if (p / suffix).is_file() and
                p.name.removeprefix('android-').replace('.', '').isdigit()]
    if not versions:
        raise SystemExit(f'No {suffix} under {folder}. Check ANDROID_HOME.')
    version = max(versions, key=lambda p: tuple(map(int, p.name.removeprefix('android-').split('.'))))
    return version / suffix


def build(compiler, output):
    home = os.getenv('ANDROID_HOME') or os.getenv('ANDROID_SDK_ROOT')
    sdk = Path(home) if home else Path(os.environ.get('LOCALAPPDATA', '')) / 'Android/Sdk'
    android = latest(sdk / 'platforms', 'android.jar')
    d8 = latest(sdk / 'build-tools', 'lib/d8.jar')
    base = Path(shutil.which(compiler) or compiler).resolve().parent
    shell = os.getenv('ZAN_APK_SHELL')
    candidates = [Path(shell)] if shell else [base / 'apk-shell', base.parent / 'toolchain/apk-shell',
                                             base.parent.parent / 'toolchain/apk-shell']
    template = next((p for p in candidates if (p / 'classes.dex').is_file()), None)
    if not template or template.resolve() == output.resolve():
        raise SystemExit('Set ZAN_APK_SHELL to the original Zan APK shell directory.')
    shutil.copytree(template, output, dirs_exist_ok=True, ignore=shutil.ignore_patterns('java', 'classes.dex'))
    with tempfile.TemporaryDirectory() as temp:
        subprocess.run(['javac', '--release', '8', '-encoding', 'UTF-8', '-classpath', android,
                        '-d', temp, 'client/DeskAndroidEditor.java'], check=True)
        subprocess.run(['java', '-cp', d8, 'com.android.tools.r8.D8', '--min-api', '24',
                        '--lib', android, '--output', output, template / 'classes.dex',
                        *Path(temp).rglob('*.class')], check=True)


if __name__ == '__main__':
    build(sys.argv[1], Path(sys.argv[2]))
