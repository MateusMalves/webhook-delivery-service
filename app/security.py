import hashlib
import hmac
import ipaddress
import secrets
from urllib.parse import urlparse


def generate_secret() -> str:
    return "whsec_" + secrets.token_urlsafe(32)


def sign(secret: str, timestamp: int, body: bytes) -> str:
    signed = f"{timestamp}.".encode() + body
    digest = hmac.new(secret.encode(), signed, hashlib.sha256).hexdigest()
    return f"t={timestamp},v1={digest}"


def verify(secret: str, header: str, body: bytes, tolerance_seconds: int = 300,
           now: int | None = None) -> bool:
    """Reference verifier receivers can copy; used by the test suite."""
    import time

    parts = dict(p.split("=", 1) for p in header.split(",") if "=" in p)
    try:
        timestamp = int(parts["t"])
    except (KeyError, ValueError):
        return False
    current = now if now is not None else int(time.time())
    if abs(current - timestamp) > tolerance_seconds:
        return False
    expected = sign(secret, timestamp, body).split("v1=", 1)[1]
    return hmac.compare_digest(expected, parts.get("v1", ""))


class UnsafeTargetError(ValueError):
    pass


def validate_target_url(url: str, allow_private: bool = False) -> str:
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"}:
        raise UnsafeTargetError("url scheme must be http or https")
    if not parsed.hostname:
        raise UnsafeTargetError("url must have a hostname")
    if parsed.username or parsed.password:
        raise UnsafeTargetError("url must not embed credentials")
    host = parsed.hostname.lower()
    if not allow_private:
        if host in {"localhost"} or host.endswith(".local"):
            raise UnsafeTargetError("private/loopback targets are not allowed")
        try:
            ip = ipaddress.ip_address(host)
        except ValueError:
            ip = None
        if ip is not None and (
            ip.is_private or ip.is_loopback or ip.is_link_local
            or ip.is_multicast or ip.is_reserved or ip.is_unspecified
        ):
            raise UnsafeTargetError("private/loopback targets are not allowed")
    return url
