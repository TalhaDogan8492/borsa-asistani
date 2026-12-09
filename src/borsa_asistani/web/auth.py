"""Web paneli için tek kullanıcılı parola koruması.

Parola düz metin olarak saklanmaz: `.env` dosyasında PBKDF2-SHA256 özeti
(`pbkdf2_sha256:<tekrar>:<tuz>:<özet>`) durur. Biçimde `$` kullanılmaz; böylece
Docker Compose gibi araçlar değeri değişken sanıp bozmaz.
"""

import base64
import hashlib
import hmac
import secrets
import time
from collections import defaultdict, deque

ALGORITHM = "pbkdf2_sha256"
ITERATIONS = 600_000
MIN_PASSWORD_LENGTH = 8


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def hash_password(password: str, iterations: int = ITERATIONS) -> str:
    if len(password) < MIN_PASSWORD_LENGTH:
        raise ValueError(f"Parola en az {MIN_PASSWORD_LENGTH} karakter olmalı")
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return f"{ALGORITHM}:{iterations}:{_b64(salt)}:{_b64(digest)}"


def verify_password(password: str, encoded: str) -> bool:
    """Parola özetle eşleşiyor mu? Bozuk özet için False (hata fırlatmaz)."""
    try:
        algorithm, iterations, salt, digest = encoded.split(":")
        if algorithm != ALGORITHM:
            return False
        expected = _unb64(digest)
        actual = hashlib.pbkdf2_hmac(
            "sha256", password.encode("utf-8"), _unb64(salt), int(iterations)
        )
    except ValueError:
        return False
    return hmac.compare_digest(actual, expected)


def fingerprint(encoded: str) -> str:
    """Oturumda tutulan kısa iz: parola değişince eski oturumlar geçersiz olur."""
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()[:16]


class LoginLimiter:
    """Aynı adresten kısa sürede çok sayıda hatalı girişi engeller (bellekte tutulur)."""

    def __init__(self, max_failures: int = 5, window: float = 15 * 60, clock=time.monotonic):
        self.max_failures = max_failures
        self.window = window
        self.clock = clock
        self._failures: dict[str, deque[float]] = defaultdict(deque)

    def _prune(self, key: str) -> deque[float]:
        attempts = self._failures[key]
        limit = self.clock() - self.window
        while attempts and attempts[0] < limit:
            attempts.popleft()
        return attempts

    def blocked(self, key: str) -> bool:
        return len(self._prune(key)) >= self.max_failures

    def failed(self, key: str) -> None:
        self._prune(key).append(self.clock())

    def succeeded(self, key: str) -> None:
        self._failures.pop(key, None)
