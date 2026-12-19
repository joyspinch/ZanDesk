"""Read the release Mach-O load commands without running Apple code or Xcode."""
import plistlib
import struct


# The preview uses thin 64-bit images. Other load commands (including LC_RPATH,
# weak/re-exported libraries and loader environment overrides) require review.
METADATA = {
    0x19, 0x2, 0xb, 0x1b, 0x1d, 0x26, 0x29, 0x2c,
    0x80000022, 0x80000028, 0x80000033, 0x80000034,
}
TARGETS = {
    'ZanDesk.ipa': ('ios', 0x0100000c),
    'ZanDesk-macos-arm64.zip': ('macos', 0x0100000c),
    'ZanDesk-macos-x64.zip': ('macos', 0x01000007),
}


def version(value):
    major, minor, patch = value >> 16, (value >> 8) & 255, value & 255
    return f'{major}.{minor}' + (f'.{patch}' if patch else '')


def load_path(command, start):
    if len(command) <= start or struct.unpack_from('<I', command, 8)[0] != start:
        raise ValueError('invalid Mach-O load path offset')
    path, end, padding = command[start:].partition(b'\0')
    if not end or not path.startswith(b'/') or any(padding):
        raise ValueError('invalid Mach-O load path')
    return path.decode('ascii')


def commands(binary, cpu):
    if len(binary) < 32:
        raise ValueError('missing Mach-O header')
    magic, arch, _, kind, count, length = struct.unpack_from('<6I', binary)
    pos, limit = 32, 32 + length
    if ((magic, arch, kind) != (0xfeedfacf, cpu, 2) or limit > len(binary)
            or not 1 <= count <= 128):
        raise ValueError('unexpected Mach-O header')
    for _ in range(count):
        if pos + 8 > limit:
            raise ValueError('truncated Mach-O load command')
        cmd, size = struct.unpack_from('<II', binary, pos)
        if size < 8 or size % 8 or pos + size > limit:
            raise ValueError('invalid Mach-O load command size')
        if cmd not in METADATA:
            yield cmd, binary[pos:pos + size]
        pos += size
    if pos != limit:
        raise ValueError('unexpected Mach-O command table length')


def evidence(name, binary, plist, lock):
    system, cpu = TARGETS[name]
    build, loader, libraries = None, None, []
    for cmd, data in commands(binary, cpu):
        if cmd == 0x32 and build is None and len(data) == 32:  # LC_BUILD_VERSION
            platform, minimum, sdk, count, tool, linker = struct.unpack_from('<6I', data, 8)
            if platform != (2 if system == 'ios' else 1) or (count, tool) != (1, 4):  # TOOL_LLD
                raise ValueError('unexpected Apple platform or linker')
            build = dict(minimumOS=version(minimum), sdk=version(sdk), lld=version(linker))
        elif cmd == 0xe and loader is None:  # LC_LOAD_DYLINKER
            loader = load_path(data, 12)
        elif cmd == 0xc:  # LC_LOAD_DYLIB
            path = load_path(data, 24)
            current, compatibility = struct.unpack_from('<II', data, 16)
            libraries.append(dict(path=path, current=version(current), compatibility=version(compatibility)))
        else:
            raise ValueError(f'unexpected or duplicate Mach-O command {cmd:#x}')
    if (not build or not loader or not libraries or loader != lock['loader'] or libraries != lock['libraries']
            or build != dict(**lock[system], lld=lock['lld'])):
        raise ValueError('Apple build or dynamic library drift for ' + name)
    info = plistlib.loads(plist)
    key = 'MinimumOSVersion' if system == 'ios' else 'LSMinimumSystemVersion'
    if info.get(key) != build['minimumOS'] or info.get('CFBundleExecutable') != 'ZanDesk':
        raise ValueError('Apple executable or minimum OS mismatch')
    return dict(system=system, loader=loader, libraries=libraries, **build)
