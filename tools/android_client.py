"""Use pinned Android tools and verify the final preview APKs without installing them."""
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import re
import subprocess
from zipfile import ZipFile

from zan_sdk import encoded, files


ARCHES = {'ZanDesk': ('arm64-v8a', 183), 'ZanDesk-x64': ('x86_64', 62)}
LOOKUP_IMPORTS = ('dladdr@LIBC', 'dlopen@LIBC', 'dlsym@LIBC')
ENTRY_EXPORTS = ('ANativeActivity_onCreate', 'android_main', 'main')
PROJECT = ('VERSION', 'build.sh', 'icons/ZanDesk.png', 'client/DeskAndroidEditor.java',
           'client/DeskAndroidInput.zan', 'tools/AndroidManifest.xml.in', 'tools/android_shell.py')
TOOL_FILES = {
    'jdk': {'bin/java.exe', 'bin/javac.exe', 'bin/java.dll', 'bin/jli.dll', 'bin/zip.dll',
            'bin/server/jvm.dll', 'lib/ct.sym', 'lib/modules', 'release'},
    'sdk': {'aapt.exe', 'lib/apksigner.jar', 'lib/d8.jar', 'source.properties', 'NOTICE.txt'},
    'platformFiles': {'android.jar', 'source.properties', 'data/NOTICE.txt', 'skins/NOTICE.txt',
                      'templates/NOTICE.txt'},
}


def input_record(lock, revision, source):
    """Comparable with the build Git snapshot, even without a local Android SDK."""
    return dict(sdkRevision=revision, lockSHA256=sha256(encoded(lock)).hexdigest(),
                buildTools=lock['buildTools'], platform=lock['platform'], versions=lock['versions'],
                toolchainFiles=len(lock['toolchainSHA256']),
                templateDexSHA256=lock['toolchainSHA256']['apk-shell/classes.dex'],
                projectSHA256={name: sha256(source[name]).hexdigest() for name in PROJECT})


def check_versions(tools, platform, jdk, lock):
    versions = lock['versions']
    if (set(versions['jdk']) != {'IMPLEMENTOR', 'JAVA_VERSION', 'JAVA_RUNTIME_VERSION', 'OS_ARCH', 'OS_NAME'}
            or set(versions['platform']) != {'AndroidVersion.ApiLevel', 'AndroidVersion.ExtensionLevel',
                                            'Platform.Version', 'Pkg.Revision'}
            or 'android-' + versions['platform']['AndroidVersion.ApiLevel'] != lock['platform']):
        raise ValueError('inconsistent Android version lock')
    for path, expected in ((tools / 'source.properties', {'Pkg.Revision': lock['buildTools']}),
                           (platform / 'source.properties', versions['platform']),
                           (jdk / 'release', versions['jdk'])):
        found = {}
        for line in path.read_text(encoding='utf8').splitlines():
            key, sep, value = line.partition('=')
            if sep and key in expected:
                if key in found:
                    raise ValueError('duplicate Android version field: ' + key)
                found[key] = value[1:-1] if value.startswith('"') and value.endswith('"') else value
        if found != expected:
            raise ValueError('Android version mismatch: ' + path.name)


def check_tools(env, lock):
    from PIL import __version__ as pillow
    if pillow != lock['pillow']:
        raise ValueError('Pillow version drift')
    sdk, jdk = Path(env['ANDROID_HOME']), Path(env['JAVA_HOME'])
    tools = sdk / 'build-tools' / lock['buildTools']
    platform = sdk / 'platforms' / lock['platform']
    for group, base in (('sdk', tools), ('jdk', jdk), ('platformFiles', platform)):
        if set(lock[group]) != TOOL_FILES[group]:
            raise ValueError('unexpected Android tool lock: ' + group)
        for name, digest in lock[group].items():
            if sha256((base / name).read_bytes()).hexdigest() != digest:
                raise ValueError('Android input mismatch: ' + name)
    check_versions(tools, platform, jdk, lock)
    return tools, jdk / 'bin/java.exe'


def extract_toolchain(archive, root, expected):
    # Git's Windows archives use zero mode bits. Materialize only pinned regular files.
    for key in expected:
        if not re.fullmatch(r'(?:android-arm64|android-x64|apk-shell)(?:/[\w+_-][\w+.-]*)+', key):
            raise ValueError('invalid Android toolchain path: ' + key)
    with ZipFile(BytesIO(archive)) as z:
        entries = [item for item in z.infolist() if not item.is_dir()]
        if (not expected or sorted(i.filename for i in entries) != sorted('toolchain/' + k for k in expected)
                or len({k.casefold() for k in expected}) != len(expected)):
            raise ValueError('unexpected or duplicate Android toolchain files')
        for item in entries:
            key = item.filename.removeprefix('toolchain/')
            if (item.orig_filename != item.filename or (item.external_attr >> 16 & 0o170000) not in (0, 0o100000)
                    or not item.file_size or sha256(z.read(item)).hexdigest() != expected[key]):
                raise ValueError('invalid Android toolchain file: ' + key)
        root.mkdir()
        for key in expected:
            path = root / key
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open('xb') as output:
                output.write(z.read('toolchain/' + key))


def recheck_toolchain(root, expected):
    actual = {p.relative_to(root).as_posix(): sha256(p.read_bytes()).hexdigest() for p in files(root)}
    if actual != expected:
        raise ValueError('Android toolchain changed during build')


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
    toolchain = temp / 'toolchain'
    extract_toolchain(archive, toolchain, lock['toolchainSHA256'])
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


def lookup_record(data, sources):
    """Offline packages bind the build-time symbol review to the actual native image."""
    return dict(sourceSHA256=sources, nativeSHA256=sha256(data).hexdigest(), soname='libmain.so',
                imports=list(LOOKUP_IMPORTS), exports=list(ENTRY_EXPORTS), flags=['RTLD_NOW', 'RTLD_NOLOAD'])


def inspect_lookup(reader, data, fmt, sources):
    result = subprocess.run([reader, '--dyn-symbols', '--elf-output-style=JSON', '-'],
                            input=data, capture_output=True, check=True, timeout=30)
    images = json.loads(result.stdout)
    if result.stderr or len(images) != 1:
        raise ValueError('unexpected Android symbol reader output')
    image = images[0]
    summary = image['FileSummary']
    if summary['Format'] != fmt or summary['LoadName'] != 'libmain.so':
        raise ValueError('unexpected Android self lookup image')
    required = {name.partition('@')[0]: name for name in LOOKUP_IMPORTS + ENTRY_EXPORTS}
    found = set()
    for item in image['DynamicSymbols']:
        symbol = item['Symbol']
        name = symbol['Name']['Name']
        base = name.partition('@')[0]
        if base not in required:
            continue
        section = 'Undefined' if name in LOOKUP_IMPORTS else '.text'
        if (name != required[base] or name in found or symbol['Binding']['Name'] != 'Global'
                or symbol['Type']['Name'] != 'Function' or symbol['Other']['Value'] != 0
                or symbol['Section']['Name'] != section):
            raise ValueError('unexpected Android entry symbol: ' + base)
        found.add(name)
    if found != set(required.values()):
        raise ValueError('missing Android entry symbol')
    return lookup_record(data, sources)


def check_controller_binary(data):
    # Android also defines LINUX. Catch desktop backends in the packaged native code.
    for marker in (b'libxcb.so', b'libxcb-randr.so', b'xcb_connect', b'xcb_randr_',
                   b'xcb_get_image', b'libXtst.so', b'libX11.so'):
        if marker in data:
            raise ValueError('unexpected X11 backend in Android controller: ' + marker.decode())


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
            check_controller_binary(data)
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
