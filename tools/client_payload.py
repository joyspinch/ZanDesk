"""Evidence from the shipped client and verified inputs, without loading any code."""
from hashlib import sha256
from io import BytesIO
import re
import struct
import sys
from zipfile import ZipFile
import zlib

import apple_client
import lld_trace


EMBEDS = {
    'desk-version.txt': 'VERSION', 'client-defaults.json': 'config/app.json',
    'desk-window.html': 'client/DeskWindow.html', 'assistance.svg': 'client/assistance.svg',
    'desk-logo.png': 'icons/ZanDesk.png',
}
SOURCE_FILES = {*EMBEDS.values(), 'icons/ZanDesk.icns', 'icons/ZanDesk.ico', 'build.sh'}
GUI = 'packages/Zan.Gui/'
EMBED_TAG = b'\xff\xff\xff\xffSNAZ'
LIBRARY = re.compile(rb'(?:/System/Library/Frameworks/(\w+)\.framework/\1|'
                     rb'(?:/usr/lib/)?[\w][\w.+-]*\.(?:dll|dylib|so(?:\.\d+)*))', re.I)


def check_tools(lock, with_pillow):
    versions = dict(python=sys.version.split()[0], zlib=zlib.ZLIB_RUNTIME_VERSION)
    if with_pillow:
        from PIL import __version__ as pillow
        versions['pillow'] = pillow
    if any(lock['tools'][key] != value for key, value in versions.items()):
        raise ValueError('client packaging tool version drift')
    return versions


def digest(data):
    if not data:
        raise ValueError('empty client resource')
    return sha256(data).hexdigest()


def gui_sources(sdk):
    root = sdk / GUI
    paths = {'icons/tabler.json': 'src/Zan/Gui/icons/tabler.json'}
    for file in (root / 'skins').rglob('*.css'):
        relative = file.relative_to(root).as_posix()
        paths[relative] = relative
    return {alias: digest((root / path).read_bytes()) for alias, path in paths.items()}


def tagged_strings(binary, tag):
    # Zan 0.2.22 stores a little-endian byte length before the tag. Ignore
    # unrelated instruction bytes, diagnostic text and ordinary import tables.
    for match in re.finditer(re.escape(tag), binary):
        if match.start() < 4:
            continue
        length, = struct.unpack_from('<I', binary, match.start() - 4)
        end = match.end() + length
        if length and end < len(binary) and binary[end] == 0:
            yield binary[match.end():end]


def library_literals(binary):
    return sorted({value.decode('ascii') for value in tagged_strings(binary, b'SNA\xda')
                   if LIBRARY.fullmatch(value)})


def check_embed_arguments(script):
    specs = re.findall(r'--embed\s+(\S+)', script.decode())
    if sorted(specs) != sorted(f'{path}={alias}' for alias, path in EMBEDS.items()):
        raise ValueError('changed client embed arguments')


def embedded(binary, source, gui):
    check_embed_arguments(source['build.sh'])
    records = {alias: dict(source=path, sourceSHA256=digest(source[path]), licenseReview='pending')
               for alias, path in EMBEDS.items()}
    for alias, checksum in gui.items():
        if alias == 'icons/tabler.json':
            path = 'src/Zan/Gui/' + alias
        elif re.fullmatch(r'skins/(?:base|[\w-]+/skin)\.css', alias):
            path = alias
        else:
            raise ValueError('unexpected Zan.Gui resource')
        records[alias] = dict(source='sdk/' + GUI + path, sourceSHA256=checksum,
                              licenseReview='pending', packageNotice=GUI + 'LICENSE')
    # Compare the whole multiset. Resources may be compressed or filtered, so
    # sourceSHA256 intentionally describes the input file before compilation.
    aliases = tagged_strings(binary, EMBED_TAG)
    if sorted(aliases) != sorted(alias.encode() for alias in records):
        raise ValueError('missing, extra or duplicate embedded resource')
    return records


def packed_resources(binary, records):
    """Fingerprint the opaque published bytes, including alignment before the name table."""
    # Zan 0.2.22 Emit lays out an empty tagged string, resource bytes, then
    # sorted 8-byte aligned tagged names. No target-specific absolute offsets.
    empty = bytes(8) + EMBED_TAG + b'\0'
    start = binary.find(empty)
    if start < 0 or start % 8 or binary.find(empty, start + 1) != -1:
        raise ValueError('missing or ambiguous embedded resource boundary')
    start += len(empty)
    names = sorted(alias.encode() for alias in records)
    if not names or list(tagged_strings(binary, EMBED_TAG)) != names:
        raise ValueError('unexpected embedded resource names or order')
    table = bytearray()
    for name in names:
        table.extend(bytes(-len(table) % 8))
        table.extend(struct.pack('<II', 0, len(name)) + EMBED_TAG + name + b'\0')
    end = binary.find(table)
    if end <= start or end % 8:
        raise ValueError('invalid embedded resource layout')
    sources = {name: entry['sourceSHA256'] for name, entry in records.items()}
    return dict(bytes=end - start, sha256=digest(binary[start:end]), inputsSHA256=lld_trace.digest(sources))


def check_packed_resources(binary, records, policy):
    actual = packed_resources(binary, records)
    if actual != policy['packedResources']:
        raise ValueError(f'packed resource content or source mismatch: {actual}')
    return actual


def resource_hashes(records, css):
    # Zan 0.2.22 minifies CSS on publish. Keep the source hashes independently
    # pinned, and do not allow a CSS override for any other type of resource.
    if (set(css) != {name for name in records if name.endswith('.css')} or
            any(not re.fullmatch('[0-9a-f]{64}', value) for value in css.values())):
        raise ValueError('invalid published CSS inventory')
    return {alias: css.get(alias, record['sourceSHA256']) for alias, record in records.items()}


def verify_runtime_resources(output, records, css):
    """Compare the exact set of runtime reads, including multiplicity, with locked inputs."""
    expected = resource_hashes(records, css)
    lines = output.decode('ascii').splitlines()
    if not lines or sorted(lines) != sorted(f'{checksum}  {name}' for name, checksum in expected.items()):
        raise ValueError('runtime resource content mismatch')
    return expected


def windows_icons(binary, ico):
    if len(ico) < 6:
        raise ValueError('short ICO')
    reserved, kind, count = struct.unpack_from('<HHH', ico)
    offset = 6 + 16 * count
    if (reserved, kind) != (0, 1) or not 1 <= count <= 256 or offset > len(ico):
        raise ValueError('invalid ICO directory')
    images = {}
    for index in range(count):
        size, start = struct.unpack_from('<II', ico, 6 + index * 16 + 8)
        if start != offset or not size or start + size > len(ico):
            raise ValueError('invalid ICO image bounds')
        offset += size
        image = ico[start:offset]
        if binary.count(image) != 1:
            raise ValueError('missing or duplicate Windows icon image')
        images[str(index)] = digest(image)
    if offset != len(ico):
        raise ValueError('unexpected ICO data')
    return images


def icons(name, data, source):
    if name == 'ZanDesk.exe':
        path = 'icons/ZanDesk.ico'
        images = windows_icons(data, source[path])
    elif name == 'ZanDesk':
        return None
    else:
        path = 'icons/ZanDesk.icns' if name.endswith('.zip') else 'icons/ZanDesk.png'
        images = {}
        with ZipFile(BytesIO(data)) as archive:
            for item in archive.infolist():
                if not item.filename.lower().endswith(('.png', '.icns')):
                    continue
                key = item.filename
                if (not re.fullmatch(r'(?:[\w-][\w.+-]*/)*[\w-][\w.@~+-]*', key) or key in images
                        or item.file_size > 4 * 1024 * 1024 or len(images) >= 32):
                    raise ValueError('invalid packaged icon')
                images[key] = digest(archive.read(item))
        if not images or (path.endswith('.icns') and list(images.values()) != [digest(source[path])]):
            raise ValueError('missing or changed packaged icons')
    return dict(source=path, sourceSHA256=digest(source[path]), imagesSHA256=images, licenseReview='pending')


def archive_files(kind, data, member, images, expected):
    """Account for every file alongside the separately checked native image and icons."""
    required = {
        'apk': {'AndroidManifest.xml', 'classes.dex', 'resources.arsc'},
        'ipa': {'Payload/ZanDesk.app/Info.plist', 'Payload/ZanDesk.app/PkgInfo'},
        'zip': {'ZanDesk.app/Contents/Info.plist'},
    }[kind]
    if not member or set(expected) != required:
        raise ValueError('incomplete archive file lock')
    with ZipFile(BytesIO(data)) as archive:
        if sorted(archive.namelist()) != sorted([member, *images, *required]):
            raise ValueError('unexpected or duplicate packaged files')
        for entry in archive.infolist():
            if kind != 'apk':
                mode = 0o100755 if entry.filename == member else 0o100644
                if entry.create_system != 3 or entry.external_attr >> 16 != mode:
                    raise ValueError('unexpected Apple file mode')
            if entry.filename in required and entry.file_size > 16 * 1024 * 1024:
                raise ValueError('oversized packaged file')
        actual = {path: digest(archive.read(path)) for path in sorted(required)}
        if actual != expected:
            raise ValueError('packaged file content mismatch')
        return actual


def evidence(name, binary, data, source, lock, startup=None, *, member=''):
    candidates = library_literals(binary)
    if candidates != lock['libraryLiterals'][name]:
        raise ValueError('client library literal drift for ' + name)
    result = dict(libraryLiterals=candidates, embedded=embedded(binary, source, lock['guiSources']),
                  icons=icons(name, data, source))
    if 'packedResources' in lock:
        result['packedResources'] = check_packed_resources(binary, result['embedded'], lock)
    if result['icons']:
        kind = name.rsplit('.', 1)[-1]
        if lld_trace.digest(result['icons']) != lock['iconSHA256'][kind]:
            raise ValueError('client icon drift for ' + name)
        # Earlier release snapshots only locked the native program and images.
        if kind != 'exe' and 'archiveFilesSHA256' in lock:
            result['archiveFilesSHA256'] = archive_files(
                kind, data, member, result['icons']['imagesSHA256'], lock['archiveFilesSHA256'][kind])
            if name in apple_client.TARGETS and 'appleBuild' in lock:
                plist = next(path for path in result['archiveFilesSHA256'] if path.endswith('/Info.plist'))
                with ZipFile(BytesIO(data)) as z:
                    result['appleBuild'] = apple_client.evidence(name, binary, z.read(plist), lock['appleBuild'])
    if name == 'ZanDesk':
        if not startup or startup != lock['linuxXvfbStartup']:
            raise ValueError('Linux startup evidence mismatch')
        result['linuxXvfbStartup'] = startup
    return result
