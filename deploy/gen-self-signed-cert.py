#!/usr/bin/env python3
"""生成自签名证书（适用于没有 openssl 的 Windows 环境，依赖 cryptography）。

用法：
    python deploy/gen-self-signed-cert.py --domain localhost \
        --ip 127.0.0.1 --ip 10.220.69.128
"""
from __future__ import annotations

import argparse
import datetime
import ipaddress
import os

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--domain", action="append", default=[], help="DNS SAN，可重复")
    parser.add_argument("--ip", action="append", default=[], help="IP SAN，可重复")
    parser.add_argument("--days", type=int, default=365)
    parser.add_argument("--cn", default="blinklab")
    parser.add_argument("--out", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "certs"))
    args = parser.parse_args()

    domains = args.domain or ([] if args.ip else ["localhost"])
    ips = args.ip
    if not domains and not ips:
        domains = ["localhost"]

    os.makedirs(args.out, exist_ok=True)

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, args.cn)])
    now = datetime.datetime.now(datetime.timezone.utc)

    sans: list[x509.GeneralName] = [x509.DNSName(d) for d in domains]
    sans += [x509.IPAddress(ipaddress.ip_address(i)) for i in ips]

    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(days=args.days))
        .add_extension(x509.SubjectAlternativeName(sans), critical=False)
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )

    cert_path = os.path.join(args.out, "fullchain.pem")
    key_path = os.path.join(args.out, "privkey.pem")
    with open(cert_path, "wb") as f:
        f.write(cert.public_bytes(serialization.Encoding.PEM))
    with open(key_path, "wb") as f:
        f.write(
            key.private_bytes(
                encoding=serialization.Encoding.PEM,
                format=serialization.PrivateFormat.PKCS8,
                encryption_algorithm=serialization.NoEncryption(),
            )
        )

    print(f"证书: {cert_path}")
    print(f"私钥: {key_path}")
    print(f"有效期: {args.days} 天")
    print("SAN: " + ", ".join([f"DNS:{d}" for d in domains] + [f"IP:{i}" for i in ips]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
