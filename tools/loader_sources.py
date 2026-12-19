"""Textual loader call sites in compiled Zan inputs, including inactive branches."""
from hashlib import sha256
import re


# Recognize common Zan string/comment forms before looking for calls. Never
# treat the first literal of a dynamic expression as the complete argument.
STRING = r'"(?:\\.|[^"\\\n])*"'
TOKEN = re.compile(
    r'//[^\n]*|/\*[\s\S]*?\*/|@"(?:[^"]|"")*"|' + STRING + r"|'(?:\\.|[^'\\\n])*'|"
    r'(?m:^[ \t]*#[ \t]*(?P<directive>if|elif|else|endif)\b)|'
    r'\b(?P<api>Interop\.(?:Load|Entry|PosixLoad|WinLoad|LoadLibrarySafe|MapLibraryName)'
    r'|Pal\.Library\.(?:LoadLibrary|MapLibraryName)|WinLoadLibrary[AW]|PosixDlopen'
    r'|AndroidNative\s*\.\s*Dlopen)\s*\('
    r'|\bprivate\s+const\s+string\s+Quartz\s*=\s*(?P<quartz>' + STRING + r')\s*;')
PART = r'"[a-zA-Z0-9_./+-]+"'
ARGUMENT = re.compile(r'\s*(?:\(nint\)\s*)?(' + PART + r'(?:\s*\+\s*' + PART +
                      r')*|Frames\.Quartz|\w+)\s*(?=[,)])')
FORWARDS = {
    'sdk/stdlib/System/Interop/Interop.zan': 'name',
    'sdk/stdlib/System/Platform/Windows/WindowsLibraryLoader.zan': 'wname',
    'sdk/stdlib/System/Platform/Posix/PosixLibraryLoader.zan': 'name',
}
ANDROID_GUI = 'sdk/packages/Zan.Gui/src/Zan/Gui/Platform/Android/'
GLUE = ANDROID_GUI + 'AndroidGlue.zan'
NATIVE = ANDROID_GUI + 'AndroidNative.zan'
SELF_LOOKUP = 'AndroidNative.Dlopen'


# TargetSpec.DefaultDefines for the release steps in build.sh (no test defines).
X64 = {'X86_64', 'ARCH_X86_64'}
ARM = {'ARM64', 'ARCH_ARM64'}
TARGETS = {
    'desktop': {'WINDOWS'} | X64,
    'linux-objects': {'LINUX', 'UNIX'} | X64,
    'macos-arm64': {'MACOS', 'APPLE', 'UNIX'} | ARM,
    'macos-x64': {'MACOS', 'APPLE', 'UNIX'} | X64,
    'ios': {'IOS', 'APPLE', 'UNIX'} | ARM,
    'android': {'ANDROID', 'LINUX', 'UNIX'} | ARM,
    'android-x64': {'ANDROID', 'LINUX', 'UNIX'} | X64,
}
COMMON = {'ZAN', 'PTR64'}
KNOWN = COMMON.union(*TARGETS.values(), {'OHOS', 'WASM32', 'ZANDESK_INPUT_TEST',
                                       'ZAN_FRAME_TRACE', 'ZAN_GUI_D3D12_ONLY', 'ZAN_GUI_CPU_ONLY'})
# RuntimeLocator.CollectRuntimeSources passes a file-local define to the IO
# scheduler. Keep it unknown for other files and for unreviewed SDK revisions.
FILE_DEFINES = {
    ('sdk/src/runtime/io/rt_io_sched_worker.zan',
     'cf4363ac33efb287ddd27abe7606ad03f5c56c8e51a1741367e6d422359c9d8e'): {'ZAN_CO_DRIVER'},
}


def condition(expression, defines):
    """Return None if this expression cannot be verified for the release target."""
    tokens = re.findall(r'\w+|&&|\|\||\S', expression.partition('//')[0])
    cursor = 0

    def take(value):
        nonlocal cursor
        if cursor < len(tokens) and tokens[cursor] == value:
            cursor += 1
            return True
        return False

    def atom():
        nonlocal cursor
        if take('!'):
            return not atom()
        if take('('):
            value = disjunction()
            if not take(')'):
                raise ValueError
            return value
        if cursor >= len(tokens) or (tokens[cursor] not in KNOWN and tokens[cursor] not in defines):
            raise ValueError
        cursor += 1
        return tokens[cursor - 1] in defines

    def conjunction():
        value = atom()
        while take('&&'):
            value &= atom()
        return value

    def disjunction():
        value = conjunction()
        while take('||'):
            value |= conjunction()
        return value

    try:
        value = disjunction()
        return value if cursor == len(tokens) else None
    except ValueError:
        return None


def branch_tokens(text, target, file_defines):
    # Keep the enclosing state and whether an earlier sibling left this branch open.
    # None means uncertain. An inactive parent stays inactive even for unknown tests.
    active, stack = True, []
    target = {'windows': 'desktop', 'linux': 'linux-objects'}.get(target, target)
    defines = TARGETS[target] | COMMON | file_defines if target else None
    for token in TOKEN.finditer(text):
        if not token.lastgroup:
            continue
        op = token['directive']
        if not op:
            yield token, active
            continue
        if op == 'if':
            parent = remaining = active
        else:
            parent, remaining = stack.pop()
        if op == 'endif':
            active = parent
        elif op == 'else':
            active = remaining
            stack.append((parent, False))
        else:
            end = text.find('\n', token.end())
            expr = text[token.end():end if end != -1 else len(text)]
            test = condition(expr, defines) if defines else None
            if test is True:
                active, remaining = remaining, False
            elif test is False or remaining is False:
                active = False
            else:
                active = remaining = None
            stack.append((parent, remaining))
    if stack:
        raise ValueError('unterminated Zan conditional')


def calls(relative, text, reviewed, target, file_defines):
    tokens = list(branch_tokens(text, target, file_defines))
    quartz = [m['quartz'][1:-1] for m, active in tokens if active and m['quartz']]
    for token, active in tokens:
        api = token['api']
        if not api:
            continue
        api = re.sub(r'\s+', '', api)
        start = token.end()
        if api in ('WinLoadLibraryA', 'WinLoadLibraryW', 'PosixDlopen') and re.match(
                r'\s*(?:nint|string)\s+\w+', text[start:start+80]):
            continue  # native declaration
        match = ARGUMENT.match(text, start)
        arg = match[1] if match else None
        kind, names = 'unresolved', []
        if active is False:
            kind = 'inactiveBranch'
        elif active is None:
            kind = 'unknownBranch'
        elif arg and arg.startswith('"'):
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


def verify_android_lookup(paths, sources, expected):
    """Classify the one reviewed dladdr -> dlopen(RTLD_NOLOAD) call, never a library name."""
    if set(expected) != {GLUE, NATIVE} or any(
            key not in paths or sha256(paths[key].read_bytes()).hexdigest() != digest
            for key, digest in expected.items()):
        raise ValueError('Android self lookup source missing or changed')
    sites = [(key, site) for key, source in sources.items() for site in source['calls']
             if site['api'] == SELF_LOOKUP and site['kind'] != 'inactiveBranch']
    if (len(sites) != 1 or sites[0][0] != GLUE or sites[0][1]['kind'] != 'unresolved'
            or sources[GLUE]['sha256'] != expected[GLUE]):
        raise ValueError('unexpected Android self lookup call')
    site = sites[0][1]
    line = paths[GLUE].read_text(encoding='utf-8-sig').splitlines()[site['line'] - 1]
    if 'AndroidNative.Dlopen(Marshal.ReadIntPtr(block, 48), 6);' not in line:
        raise ValueError('unexpected Android self lookup arguments')
    site.update(kind='selfLookup', flags=['RTLD_NOW', 'RTLD_NOLOAD'])


def review(paths, literals, windows_sources=None, *, target=None, android_lookup=None):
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
    inactive = 0
    for relative, path in sorted(paths.items()):
        data = path.read_bytes()
        if not any(tag in data for tag in (b'Interop.', b'Pal.Library.', b'WinLoadLibrary', b'Dlopen')):
            continue
        sites = []
        digest = sha256(data).hexdigest()
        file_defines = FILE_DEFINES.get((relative, digest), set())
        for site, names in calls(relative, data.decode('utf-8-sig'), reviewed, target, file_defines):
            if site['kind'] == 'inactiveBranch':
                inactive += 1
            if names and names[0] in known and not site['api'].endswith('MapLibraryName'):
                site['candidate'] = names[0]
                matched.add(names[0])
            sites.append(site)
        if sites:
            files[relative] = dict(sha256=digest, calls=sites)
    if android_lookup is not None:
        if target not in ('android', 'android-x64'):
            raise ValueError('unexpected Android self lookup target')
        verify_android_lookup(paths, files, android_lookup)
    unresolved = sum(site['kind'] in ('unresolved', 'unknownBranch')
                     for source in files.values() for site in source['calls'])
    return dict(inputCount=len(paths), matched=sorted(matched), unmatched=sorted(known - matched),
                unresolvedCount=unresolved, inactiveCount=inactive, sources=files)
