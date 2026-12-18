"""Add Windows VERSIONINFO to freshly built, unsigned executables before signing."""
import ctypes as c
from pathlib import Path
import struct
import sys

root = Path(__file__).resolve().parents[1]
version = (root / 'VERSION').read_text().strip()
parts = [int(x) for x in version.split('.')]
if len(parts) != 3 or not all(0 <= p <= 65535 for p in parts):
    raise ValueError('expected major.minor.patch')


def wide(text):
    return (text + '\0').encode('utf-16le')


def align(data):
    return data + bytes(-len(data) % 4)


def block(key, value=b'', children=(), text=True):
    data = align(bytes(6) + wide(key)) + value
    for child in children:
        data = align(data) + child
    return struct.pack('<HHH', len(data), len(value) // (2 if text else 1), text) + data[6:]


def resource(file):
    major, minor, patch = parts
    pair = (major << 16 | minor, patch << 16)
    fixed = struct.pack('<13I', 0xfeef04bd, 65536, *pair, *pair, 63, 0, 0x40004, 1, 0, 0, 0)
    strings = dict(FileDescription=file.stem, InternalName=file.stem, ProductName='ZanDesk',
                   OriginalFilename=file.name, FileVersion=version, ProductVersion=version)
    table = block('040904B0', children=[block(k, wide(v)) for k, v in strings.items()])
    lang = block('Translation', struct.pack('<HH', 0x409, 1200), text=False)
    return block('VS_VERSION_INFO', fixed, [block('StringFileInfo', children=[table]),
                 block('VarFileInfo', children=[lang])], text=False)


def stamp(file):
    api = c.WinDLL('kernel32', use_last_error=True)
    api.BeginUpdateResourceW.restype = c.c_void_p
    handle = c.c_void_p(api.BeginUpdateResourceW(str(file), False))
    if not handle:
        raise c.WinError(c.get_last_error())
    data = resource(file)
    if not api.UpdateResourceW(handle, c.c_void_p(16), c.c_void_p(1), 0x409, data, len(data)):
        error = c.get_last_error()
        api.EndUpdateResourceW(handle, True)
        raise c.WinError(error)
    if not api.EndUpdateResourceW(handle, False):
        raise c.WinError(c.get_last_error())


if __name__ == '__main__':
    for name in sys.argv[1:]:
        stamp(Path(name).resolve())
