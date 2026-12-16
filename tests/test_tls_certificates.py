"""The shared TLS test certificate helper: its properties, its files, and that it needs no openssl."""

from __future__ import annotations

import datetime
import ipaddress
import socket
import ssl
import subprocess
import threading
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

from tests.tls_certificates import CERT_FILE, KEY_FILE, generate_self_signed_certificate


def load(directory: Path) -> tuple[rsa.RSAPrivateKey, x509.Certificate]:
    key = serialization.load_pem_private_key((directory / KEY_FILE).read_bytes(), password=None)
    assert isinstance(key, rsa.RSAPrivateKey)
    return key, x509.load_pem_x509_certificate((directory / CERT_FILE).read_bytes())


def test_the_default_certificate_has_the_properties_the_tls_tests_rely_on(tmp_path: Path) -> None:
    key_path, cert_path = generate_self_signed_certificate(tmp_path)
    assert (key_path, cert_path) == (tmp_path / "key.pem", tmp_path / "cert.pem")
    key, certificate = load(tmp_path)
    assert key.key_size == 2048 and key.public_key().public_numbers().e == 65537
    assert certificate.subject == certificate.issuer  # self-signed
    assert certificate.subject.get_attributes_for_oid(NameOID.COMMON_NAME)[0].value == "localhost"
    assert isinstance(certificate.signature_hash_algorithm, hashes.SHA256)
    names = certificate.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    assert names.get_values_for_type(x509.DNSName) == ["localhost"]
    assert names.get_values_for_type(x509.IPAddress) == [ipaddress.ip_address("127.0.0.1")]
    constraints = certificate.extensions.get_extension_for_class(x509.BasicConstraints)
    assert constraints.critical and constraints.value.ca
    assert certificate.public_key().public_numbers() == key.public_key().public_numbers()  # the key matches


def test_the_validity_is_short_and_already_started(tmp_path: Path) -> None:
    generate_self_signed_certificate(tmp_path)
    _, certificate = load(tmp_path)
    now = datetime.datetime.now(datetime.timezone.utc)
    assert certificate.not_valid_before_utc < now < certificate.not_valid_after_utc
    assert certificate.not_valid_after_utc - now < datetime.timedelta(days=3)


def test_the_name_and_san_can_be_chosen_and_the_ip_san_can_be_left_out(tmp_path: Path) -> None:
    generate_self_signed_certificate(tmp_path, common_name="pinned.test", dns_names=("pinned.test",), ip_addresses=())
    _, certificate = load(tmp_path)
    assert certificate.subject.get_attributes_for_oid(NameOID.COMMON_NAME)[0].value == "pinned.test"
    names = certificate.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    assert names.get_values_for_type(x509.DNSName) == ["pinned.test"]
    assert names.get_values_for_type(x509.IPAddress) == []


def test_every_call_makes_a_new_key_and_serial(tmp_path: Path) -> None:
    first, second = tmp_path / "a", tmp_path / "b"
    first.mkdir()
    second.mkdir()
    generate_self_signed_certificate(first)
    generate_self_signed_certificate(second)
    (key_a, cert_a), (key_b, cert_b) = load(first), load(second)
    assert key_a.public_key().public_numbers() != key_b.public_key().public_numbers()
    assert cert_a.serial_number != cert_b.serial_number


def test_it_only_writes_the_two_files_into_the_given_directory(tmp_path: Path) -> None:
    generate_self_signed_certificate(tmp_path)
    assert sorted(path.name for path in tmp_path.iterdir()) == [CERT_FILE, KEY_FILE]


def test_no_external_program_is_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*args: object, **kwargs: object) -> None:
        raise AssertionError("an external program must not be started")

    monkeypatch.setattr(subprocess, "run", refuse)
    monkeypatch.setattr(subprocess, "Popen", refuse)
    monkeypatch.setenv("PATH", str(tmp_path))  # no openssl can be found
    generate_self_signed_certificate(tmp_path)


def test_the_files_work_in_a_real_tls_handshake(tmp_path: Path) -> None:
    key_path, cert_path = generate_self_signed_certificate(tmp_path)
    server_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_context.load_cert_chain(str(cert_path), str(key_path))
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(4)
    listener.settimeout(5)
    port = listener.getsockname()[1]

    def serve() -> None:
        for _ in range(3):
            try:
                connection, _ = listener.accept()
            except OSError:
                return
            try:
                server_context.wrap_socket(connection, server_side=True).close()
            except (OSError, ssl.SSLError):
                connection.close()

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()

    def connect(name: str, cafile: str | None) -> None:
        context = ssl.create_default_context(cafile=cafile)
        with socket.create_connection(("127.0.0.1", port), timeout=3) as raw:
            context.wrap_socket(raw, server_hostname=name).close()

    try:
        connect("localhost", str(cert_path))
        connect("127.0.0.1", str(cert_path))
        with pytest.raises(ssl.SSLCertVerificationError):
            connect("other.test", str(cert_path))
    finally:
        thread.join(timeout=5)
        listener.close()
