"""Emit ephemeral shell-quoted CI values to a capture pipe, never a job log/file."""

import base64
import json
import secrets
import shlex

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa


def environment() -> dict[str, str]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    private = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()
    public = (
        key.public_key()
        .public_bytes(
            serialization.Encoding.PEM,
            serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        .decode()
    )
    return {
        "API_AUTH_JWT_PRIVATE_KEY": private,
        "API_AUTH_JWT_PUBLIC_KEYS": json.dumps({"ci-ephemeral": public}),
        "API_AUTH_JWT_ACTIVE_KID": "ci-ephemeral",
        "API_AUTH_JWT_ISSUER": "ci-only",
        "API_AUTH_JWT_AUDIENCE": "ci-only",
        "API_AUTH_CSRF_KEY": base64.urlsafe_b64encode(secrets.token_bytes(32)).decode(),
        "API_AUTH_ALLOWED_ORIGINS": '["https://ci.invalid"]',
        "API_AUTH_DEVELOPMENT_COOKIE_INSECURE": "false",
    }


if __name__ == "__main__":
    for name, value in environment().items():
        print(f"export {name}={shlex.quote(value)}")
