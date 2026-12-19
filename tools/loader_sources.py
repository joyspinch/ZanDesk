"""Textual loader call sites in compiled Zan inputs, including inactive branches."""
from hashlib import sha256
import re


# Recognize common Zan string/comment forms before looking for calls. Never
# treat the first literal of a dynamic expression as the complete argument.
STRING = r'"(?:\\.|[^"\\\n])*"'
TOKEN = re.compile(
    r'//[^\n]*|/\*[\s\S]*?\*/|@"(?:[^"]|"")*"|' + STRING + r"|'(?:\\.|[^'\\\n])*'|"
    r'\b(?P<api>Interop\.(?:Load|Entry|PosixLoad|WinLoad|LoadLibrarySafe|MapLibraryName)'
    r'|Pal\.Library\.(?:LoadLibrary|MapLibraryName)|WinLoadLibrary[AW]|PosixDlopen)\s*\('
    r'|\bprivate\s+const\s+string\s+Quartz\s*=\s*(?P<quartz>' + STRING + r')\s*;')
PART = r'"[a-zA-Z0-9_./+-]+"'
ARGUMENT = re.compile(r'\s*(?:\(nint\)\s*)?(' + PART + r'(?:\s*\+\s*' + PART +
                      r')*|Frames\.Quartz|\w+)\s*(?=[,)])')
FORWARDS = {
    'sdk/stdlib/System/Interop/Interop.zan': 'name',
    'sdk/stdlib/System/Platform/Windows/WindowsLibraryLoader.zan': 'wname',
    'sdk/stdlib/System/Platform/Posix/PosixLibraryLoader.zan': 'name',
}


def calls(relative, text, reviewed):
    tokens = [m for m in TOKEN.finditer(text) if m.lastgroup]
    quartz = [m['quartz'][1:-1] for m in tokens if m.lastgroup == 'quartz']
    for token in tokens:
        api = token['api']
        if not api:
            continue
        start = token.end()
        if api in ('WinLoadLibraryA', 'WinLoadLibraryW', 'PosixDlopen') and re.match(
                r'\s*(?:nint|string)\s+\w+', text[start:start+80]):
            continue  # native declaration
        match = ARGUMENT.match(text, start)
        arg = match[1] if match else None
        kind, names = 'unresolved', []
        if arg and arg.startswith('"'):
            parts = re.findall(PART, arg)
            kind = 'literal' if len(parts) == 1 else 'joinedLiterals'
            names = [''.join(part[1:-1] for part in parts)]
        elif (relative == 'source/client/Frames.Mac.zan' and arg == 'Frames.Quartz'
              and len(quartz) == 1):
            kind, names = 'constant', quartz
        elif arg and arg == FORWARDS.get(relative):
            kind = 'forwarded'
        elif arg and (relative, api, arg) in reviewed:
            kind, names = 'reviewedBuffer', [reviewed[relative, api, arg]]
        yield dict(line=text.count('\n', 0, token.start()) + 1, api=api, kind=kind), names


def review(paths, literals, windows_sources=None, *, target=None):
    """Report only relative source locations and names already in the inventory."""
    reviewed = {}
    if windows_sources:
        # Only the two reviewed buffer arguments in the locked Windows SDK.
        for file, api, arg, name in (
                ('src/runtime/io/rt_io_addr.zan', 'WinLoadLibraryW', 'lnp', 'crypt32.dll'),
                ('src/runtime/mem/rt_mem_slab.zan', 'WinLoadLibraryA', 'pU', 'ucrtbase.dll')):
            if file in windows_sources and name in windows_sources[file]['candidates']:
                reviewed['sdk/' + file, api, arg] = name
    known = set(literals)
    matched, files = set(), {}
    unresolved = 0
    inactive = 0
    for relative, path in sorted(paths.items()):
        data = path.read_bytes()
        if not any(tag in data for tag in (b'Interop.', b'Pal.Library.', b'WinLoadLibrary', b'PosixDlopen')):
            continue
        sites = []
        for site, names in calls(relative, data.decode('utf-8-sig'), reviewed):
            if ((site['api'].startswith('Win') and target not in (None, 'windows')) or
                    (site['api'] == 'PosixDlopen' and target == 'windows')):
                site['kind'] = 'inactiveBranch'
                inactive += 1
            if site['kind'] == 'unresolved':
                unresolved += 1
            if names and names[0] in known and not site['api'].endswith('MapLibraryName'):
                site['candidate'] = names[0]
                matched.add(names[0])
            sites.append(site)
        if sites:
            files[relative] = dict(sha256=sha256(data).hexdigest(), calls=sites)
    return dict(inputCount=len(paths), matched=sorted(matched), unmatched=sorted(known - matched),
                unresolvedCount=unresolved, inactiveCount=inactive, sources=files)
