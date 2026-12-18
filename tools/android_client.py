"""Use pinned Android tools and verify the final preview APKs without installing them."""
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import re
import subprocess
from zipfile import ZipFile


ARCHES = {'ZanDesk': ('arm64-v8a', 183), 'ZanDesk-x64': ('x86_64', 62)}


def check_tools(env, lock):
    from PIL import __version__ as pillow
    if pillow != lock['pillow']:
        raise ValueError('Pillow version drift')
    sdk, jdk = Path(env['ANDROID_HOME']), Path(env['JAVA_HOME'])
    tools = sdk / 'build-tools' / lock['buildTools']
    for base, entries in ((tools, lock['sdk']), (jdk, lock['jdk']),
                          (sdk / 'platforms' / lock['platform'], {'android.jar': lock['android.jar']})):
        for name, digest in entries.items():
            if sha256((base / name).read_bytes()).hexdigest() != digest:
                raise ValueError('Android input mismatch: ' + name)
    return tools, jdk / 'bin/java.exe'


def prepare(temp, env, lock, revision, repo):
    home = env.get('ANDROID_HOME') or env.get('ANDROID_SDK_ROOT') or Path(env['LOCALAPPDATA']) / 'Android/Sdk'
    env.update(ANDROID_HOME=str(Path(home).resolve()), JAVA_HOME=str(Path(env['JAVA_HOME']).resolve()),
               ZANDESK_BUILD_TOOLS=lock['buildTools'], ZANDESK_PLATFORM=lock['platform'])
    for key in ('JAVA_TOOL_OPTIONS', '_JAVA_OPTIONS', 'JDK_JAVA_OPTIONS', 'JDK_JAVAC_OPTIONS', 'CLASSPATH'):
        env.pop(key, None)
    check_tools(env, lock)
    # Extract only the target sysroots and template from the SDK revision, never its working tree.
    archive = subprocess.check_output(['git', '-c', 'core.autocrlf=false', 'archive', '--format=zip',
                                       revision, '--', 'toolchain/android-arm64', 'toolchain/android-x64',
                                       'toolchain/apk-shell'], cwd=repo)
    with ZipFile(BytesIO(archive)) as z:
        z.extractall(temp)
    toolchain = temp / 'toolchain'
    env.update(ZAN_TOOLCHAIN_DIR=str(toolchain), ZAN_APK_SHELL=str(toolchain / 'apk-shell'),
               ZAN_ANDROID_SIGNING_KEY=str(temp / 'preview-only.pem'))


def check_manifest(badging, permissions, xml, abi, version):
    major, minor, patch = map(int, version.split('.'))
    code = major * 1000000 + minor * 1000 + patch
    package = f"package: name='dev.zan.zandesk' versionCode='{code}' versionName='{version}'"
    if not badging.startswith(package + ' ') or not {
            "sdkVersion:'28'", "targetSdkVersion:'35'", "application-label:'ZanDesk'",
            f"native-code: '{abi}'"}.issubset(badging.splitlines()):
        raise ValueError('APK version, label, ABI or SDK mismatch')
    if permissions.splitlines() != ['package: dev.zan.zandesk', "uses-permission: name='android.permission.INTERNET'"]:
        raise ValueError('unexpected APK permissions')
    for field in ('allowBackup', 'usesCleartextTraffic'):
        if not re.search(rf'android:{field}\(0x\w+\)=\(type 0x12\)0x0$', xml, re.M):
            raise ValueError('missing disabled Android setting: ' + field)


def check_apks(build, env, lock, version):
    tools, java = check_tools(env, lock)
    for name, (abi, machine) in ARCHES.items():
        apk = build / (name + '.apk')
        library = f'lib/{abi}/libmain.so'
        expected = {'AndroidManifest.xml', 'classes.dex', 'resources.arsc', library}
        expected.update(f'res/mipmap-{dpi}-v4/ic_launcher.png'
                        for dpi in ('mdpi', 'hdpi', 'xhdpi', 'xxhdpi', 'xxxhdpi'))
        with ZipFile(apk) as z:
            if sorted(z.namelist()) != sorted(expected) or z.testzip():
                raise ValueError('unexpected APK contents')
            data = z.read(library)
            # zanc2 removes the intermediate .so after packaging. Check the signed payload.
            dex = z.read('classes.dex')
            shell = build / ('apk-shell-arm64' if abi == 'arm64-v8a' else 'apk-shell-x64')
            if (data[:6] != b'\x7fELF\x02\x01' or data[16:18] != b'\x03\x00'
                    or int.from_bytes(data[18:20], 'little') != machine
                    or any(item not in data for item in (b'ANativeActivity_onCreate', b'desk-window.html',
                           b'desk-version.txt', b'client-defaults.json', b'assistance.svg', b'desk-logo.png'))
                    or dex != (shell / 'classes.dex').read_bytes()
                    or b'Ldev/zan/zandesk/DeskAndroidEditor;' not in dex):
                raise ValueError('incorrect APK binary or editor')

        def dump(kind, *args):
            return subprocess.check_output([tools / 'aapt.exe', 'dump', kind, apk, *args],
                                           env=env, encoding='utf-8')

        check_manifest(dump('badging'), dump('permissions'), dump('xmltree', 'AndroidManifest.xml'),
                       abi, version)
        signature = subprocess.check_output([java, '-jar', tools / 'lib/apksigner.jar', 'verify',
                                             '--verbose', apk], env=env, encoding='utf-8')
        if 'Verified using v2 scheme (APK Signature Scheme v2): true' not in signature.splitlines():
            raise ValueError('missing APK v2 signature')
        print('PASS', abi, version, 'APK identity, network-only permission and v2 debug signature')
