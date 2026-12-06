# -*- coding: utf-8 -*-
"""生成反代用的本地 CA 与服务器证书（SAN 覆盖 inutan.com 相关域名）。"""
import datetime
import ipaddress
import os
import sys

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

OUT = os.path.dirname(os.path.abspath(__file__))

DOMAINS = [
    "dsp-prod-of.inutan.com",
    "sdkapi-of.inutan.com",
    "sdkapi-sz.inutan.com",
    "cdn-of.inutan.com",
    "cdn3-of.inutan.com",
    "cdn-photo-of.inutan.com",
    "api-callback-of.inutan.com",
    "te-of.inutan.com",
    "inutan.com",
    "*.inutan.com",
]


def _write(path, data):
    if isinstance(data, str):
        data = data.encode("utf-8")
    with open(path, "wb") as f:
        f.write(data)


def main():
    now = datetime.datetime.now(datetime.timezone.utc)

    ca_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    ca_name = x509.Name([
        x509.NameAttribute(NameOID.COUNTRY_NAME, "CN"),
        x509.NameAttribute(NameOID.ORGANIZATION_NAME, "of-ps local"),
        x509.NameAttribute(NameOID.COMMON_NAME, "of-ps Local CA"),
    ])
    ca_cert = (
        x509.CertificateBuilder()
        .subject_name(ca_name)
        .issuer_name(ca_name)
        .public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=3650))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True, content_commitment=False,
                key_encipherment=False, data_encipherment=False,
                key_agreement=False, key_cert_sign=True, crl_sign=True,
                encipher_only=False, decipher_only=False,
            ),
            critical=True,
        )
        .sign(ca_key, hashes.SHA256())
    )

    srv_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    srv_name = x509.Name([
        x509.NameAttribute(NameOID.COUNTRY_NAME, "CN"),
        x509.NameAttribute(NameOID.ORGANIZATION_NAME, "of-ps local"),
        x509.NameAttribute(NameOID.COMMON_NAME, "sdkapi-of.inutan.com"),
    ])
    san = [x509.DNSName(d) for d in DOMAINS]
    san.append(x509.IPAddress(ipaddress.ip_address("127.0.0.1")))
    srv_cert = (
        x509.CertificateBuilder()
        .subject_name(srv_name)
        .issuer_name(ca_name)
        .public_key(srv_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=3650))
        .add_extension(x509.SubjectAlternativeName(san), critical=False)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True, content_commitment=False,
                key_encipherment=True, data_encipherment=False,
                key_agreement=False, key_cert_sign=False, crl_sign=False,
                encipher_only=False, decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(x509.ExtendedKeyUsage([x509.oid.ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .sign(ca_key, hashes.SHA256())
    )

    _write(os.path.join(OUT, "ca.crt"), ca_cert.public_bytes(serialization.Encoding.PEM))
    _write(os.path.join(OUT, "ca.key"),
           ca_key.private_bytes(serialization.Encoding.PEM,
                                serialization.PrivateFormat.TraditionalOpenSSL,
                                serialization.NoEncryption()))
    _write(os.path.join(OUT, "server.crt"), srv_cert.public_bytes(serialization.Encoding.PEM))
    _write(os.path.join(OUT, "server.key"),
           srv_key.private_bytes(serialization.Encoding.PEM,
                                 serialization.PrivateFormat.TraditionalOpenSSL,
                                 serialization.NoEncryption()))
    _write(os.path.join(OUT, "server.pem"),
           srv_cert.public_bytes(serialization.Encoding.PEM)
           + srv_key.private_bytes(serialization.Encoding.PEM,
                                   serialization.PrivateFormat.TraditionalOpenSSL,
                                   serialization.NoEncryption()))

    print("ca.crt  :", os.path.join(OUT, "ca.crt"))
    print("server  :", os.path.join(OUT, "server.crt"))
    print("subject :", srv_cert.subject.rfc4514_string())
    print("issuer  :", srv_cert.issuer.rfc4514_string())
    print("sha256  :", srv_cert.fingerprint(hashes.SHA256()).hex())


if __name__ == "__main__":
    sys.exit(main())
