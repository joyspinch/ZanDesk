"""Run the native client against a temporary loopback HTTPS service."""
from base64 import b64encode
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from pathlib import Path
import ipaddress
import json
import socket
import subprocess
import sys
import tempfile
import time

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
from loopback import service_address


def manual_certificate(folder, expired, ip_cert):
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization as ser
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'localhost')])
    now = datetime.now(timezone.utc)
    if expired:
        now -= timedelta(days=2)
    san = x509.IPAddress(ipaddress.ip_address('127.0.0.1')) if ip_cert else x509.DNSName('localhost')
    cert = (x509.CertificateBuilder().subject_name(subject).issuer_name(subject)
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(hours=1)).not_valid_after(now + timedelta(days=1))
            .add_extension(x509.SubjectAlternativeName([san]), False)
            .sign(key, hashes.SHA256()))
    der = key.public_key().public_bytes(ser.Encoding.DER, ser.PublicFormat.SubjectPublicKeyInfo)
    (folder / 'pin').write_bytes(b64encode(sha256(der).digest()))
    (folder / 'fullchain.pem').write_bytes(cert.public_bytes(ser.Encoding.PEM))
    (folder / 'privkey.pem').write_bytes(key.private_bytes(ser.Encoding.PEM, ser.PrivateFormat.PKCS8, ser.NoEncryption()))


def serve(folder, program, expired=False, ip_cert=False, managed=False):
    if not managed:
        manual_certificate(folder, expired, ip_cert)
    port = service_address()[1]
    (folder / 'endpoint').write_text(f'localhost:{port}')
    config = json.loads((Path(__file__).resolve().parents[1] / 'config/server.json').read_text())
    config.update(host='127.0.0.1', port=port, tlsIP='127.0.0.1')
    if managed:
        (folder / 'endpoint').write_text(f'127.0.0.1:{port}')
    (folder / 'config').mkdir(exist_ok=True)
    (folder / 'config/app.json').write_text(json.dumps(config))
    server = subprocess.Popen([program], cwd=folder)
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as udp:
            udp.settimeout(.25)
            tag = bytes(range(16))
            for _ in range(20):
                if server.poll() is not None:
                    raise RuntimeError('Unified server stopped')
                udp.sendto(b'ZD\x01\x01' + tag, ('127.0.0.1', port))
                try:
                    assert udp.recv(64) == b'ZD\x01\x03' + tag
                    if managed:
                        code = (folder / 'data/connection.txt').read_text().strip()
                        address, pin = code.split('#')
                        assert address == (folder / 'endpoint').read_text()
                        (folder / 'pin').write_text(pin)
                    break
                except (TimeoutError, ConnectionResetError):
                    time.sleep(.05)
            else:
                raise RuntimeError('No UDP reply on the HTTPS port')
    except BaseException:
        server.terminate()
        server.wait(timeout=5)
        raise
    return server


if __name__ == '__main__':
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        server = serve(work, Path(sys.argv[2]).resolve(), managed=True) if len(sys.argv)>2 else None
        try:
            expired = None
            if server:
                old = work / 'expired'
                old.mkdir()
                expired = serve(old, Path(sys.argv[2]).resolve(), expired=True)
            subprocess.run([Path(sys.argv[1]).resolve()], cwd=work, check=True, timeout=120)
            if server:
                assert (work / 'data/ZanDesk.db').is_file()
                print('PASS single server for UDP and HTTPS on the same port')
        finally:
            if expired:
                expired.terminate()
                expired.wait(timeout=5)
            if server:
                server.terminate()
                server.wait(timeout=5)
