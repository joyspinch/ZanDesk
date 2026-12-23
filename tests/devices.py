"""Run the native client against a temporary loopback HTTPS service."""
from base64 import b64encode
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from pathlib import Path
import ipaddress
import json
import os
import socket
import subprocess
import sys
import tempfile
import time

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
from loopback import service_address


def _der_tlv(tag, body):
    n = len(body)
    if n < 128:
        hdr = bytes([tag, n])
    elif n < 256:
        hdr = bytes([tag, 0x81, n])
    else:
        hdr = bytes([tag, 0x82, (n >> 8) & 0xFF, n & 0xFF])
    return hdr + body


def _asn1_time(dt):
    y = dt.year
    if 1950 <= y <= 2049:
        return _der_tlv(0x17, dt.strftime('%y%m%d%H%M%SZ').encode('ascii'))
    return _der_tlv(0x18, dt.strftime('%Y%m%d%H%M%SZ').encode('ascii'))


def _openssl_manual_certificate(folder, expired, ip_cert):
    key_path = folder / 'privkey.pem'
    ec_raw = subprocess.check_output(['openssl', 'ecparam', '-name', 'prime256v1', '-genkey', '-noout'],
                                     stderr=subprocess.DEVNULL)
    subprocess.run(['openssl', 'pkcs8', '-topk8', '-nocrypt', '-out', str(key_path)],
                   input=ec_raw, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    spki_der = subprocess.check_output(['openssl', 'pkey', '-in', str(key_path), '-pubout', '-outform', 'DER'],
                                       stderr=subprocess.DEVNULL)
    (folder / 'pin').write_bytes(b64encode(sha256(spki_der).digest()))

    now = datetime.now(timezone.utc)
    if expired:
        now -= timedelta(days=2)
    not_before = now - timedelta(hours=1)
    not_after = now + timedelta(days=1)

    serial_raw = bytearray(os.urandom(16))
    serial_raw[0] = (serial_raw[0] & 0x7F) | 0x01
    ver = bytes([0xA0, 0x03, 0x02, 0x01, 0x02])
    serial = _der_tlv(0x02, bytes(serial_raw))
    sig_alg = bytes([0x30, 0x0A, 0x06, 0x08, 0x2A, 0x86, 0x48, 0xCE, 0x3D, 0x04, 0x03, 0x02])
    cn_atv = _der_tlv(0x30, bytes([0x06, 0x03, 0x55, 0x04, 0x03]) + _der_tlv(0x0C, b'localhost'))
    name = _der_tlv(0x30, _der_tlv(0x31, cn_atv))
    validity = _der_tlv(0x30, _asn1_time(not_before) + _asn1_time(not_after))
    san_entry = _der_tlv(0x87, socket.inet_aton('127.0.0.1')) if ip_cert else _der_tlv(0x82, b'localhost')
    san_ext = _der_tlv(0x30, bytes([0x06, 0x03, 0x55, 0x1D, 0x11]) + _der_tlv(0x04, _der_tlv(0x30, san_entry)))
    exts = _der_tlv(0xA3, _der_tlv(0x30, san_ext))
    tbs = _der_tlv(0x30, ver + serial + sig_alg + name + validity + name + spki_der + exts)

    sig = subprocess.check_output(['openssl', 'dgst', '-sha256', '-sign', str(key_path)],
                                  input=tbs, stderr=subprocess.DEVNULL)
    cert_der = _der_tlv(0x30, tbs + sig_alg + _der_tlv(0x03, b'\x00' + sig))
    b64 = b64encode(cert_der).decode('ascii')
    lines = [b64[i:i + 64] for i in range(0, len(b64), 64)]
    pem = '-----BEGIN CERTIFICATE-----\n' + '\n'.join(lines) + '\n-----END CERTIFICATE-----\n'
    (folder / 'fullchain.pem').write_text(pem, encoding='ascii')


def manual_certificate(folder, expired, ip_cert):
    try:
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization as ser
        from cryptography.hazmat.primitives.asymmetric import rsa
        from cryptography.x509.oid import NameOID
    except ImportError:
        _openssl_manual_certificate(folder, expired, ip_cert)
        return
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
