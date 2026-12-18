"""Use the exact Go release from the snapshot, installed or already cached."""
import re
import subprocess


def select_go(source, env):
    version = (source / '.go-version').read_text(encoding='ascii').strip()
    if not re.fullmatch(r'1\.[0-9]+\.[0-9]+', version):
        raise ValueError('expected Go major.minor.patch')
    required = 'go' + version
    for key in list(env):
        if key.upper() in ('GOROOT', 'GOCACHEPROG', 'GOOS', 'GOARCH', 'GOEXPERIMENT',
                           'GODEBUG', 'GOFIPS140', 'GOAUTH', 'GOPRIVATE', 'GONOSUMDB'):
            del env[key]
    # GOPROXY=off alone still allows direct checksum database requests on
    # cache misses. Keep the official verifier and limit fallback to a file URL.
    env.update(GOENV='off', GOFLAGS='-mod=readonly', GOTOOLCHAIN=required, GOWORK='off',
               GOPROXY='off', GONOPROXY='none', GOVCS='*:off', GOTELEMETRY='off',
               GOSUMDB='sum.golang.org ' + (source.resolve() / '.offline-sumdb').as_uri(),
               GOAMD64='v1', CGO_ENABLED='0')
    try:
        actual = subprocess.check_output(['go', 'env', 'GOVERSION'], cwd=source, env=env,
                                         encoding='ascii').strip()
    except (FileNotFoundError, subprocess.CalledProcessError) as error:
        raise ValueError(f'expected {required} and its verification data locally') from error
    if actual != required:
        raise ValueError(f'expected {required}, got {actual}')
    return actual
