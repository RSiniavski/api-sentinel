"""Shared test helper: a self-signed TLS certificate and private key, made in-process.

It replaces calls to an external `openssl` executable, so the TLS tests run the same way on
Windows and Linux. The files are written to the directory the caller gives (a pytest temporary
directory); nothing is stored in the repository.

The certificate has the properties the tests were written against: RSA 2048, SHA-256, self-signed
(subject and issuer are the same name), a CA basic constraint (so it can be used as a custom CA
bundle by itself), subject and authority key identifiers, and a Subject Alternative Name that is
set by the caller. By default: CN=localhost, DNS:localhost and IP:127.0.0.1.
"""

from __future__ import annotations

import datetime
import ipaddress
from collections.abc import Sequence
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

KEY_FILE = "key.pem"
CERT_FILE = "cert.pem"


def generate_self_signed_certificate(
    directory: Path,
    common_name: str = "localhost",
    dns_names: Sequence[str] = ("localhost",),
    ip_addresses: Sequence[str] = ("127.0.0.1",),
    valid_days: int = 2,
) -> tuple[Path, Path]:
    """Write `key.pem` (PKCS#8, unencrypted) and `cert.pem` into `directory`; return (key, cert)."""
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, common_name)])
    alternative_names: list[x509.GeneralName] = [x509.DNSName(value) for value in dns_names]
    alternative_names += [x509.IPAddress(ipaddress.ip_address(value)) for value in ip_addresses]
    now = datetime.datetime.now(datetime.timezone.utc)
    builder = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))  # a little slack for clock differences
        .not_valid_after(now + datetime.timedelta(days=valid_days))
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
        .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(key.public_key()), critical=False)
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
    )
    if alternative_names:
        builder = builder.add_extension(x509.SubjectAlternativeName(alternative_names), critical=False)
    certificate = builder.sign(key, hashes.SHA256())

    key_path, cert_path = directory / KEY_FILE, directory / CERT_FILE
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        )
    )
    cert_path.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    return key_path, cert_path
