"""Who may use the dashboard from another device (M3 slice 2).

Passwords are never stored: only a salted scrypt hash (Python's standard library, no extra
dependency), in a users file that only its owner may read. Sessions are Flask's signed cookies,
keyed by a random secret in a file of its own; replacing that secret ends every session. A wrong
name and a wrong password look the same, and repeated failures lock the login for a while.

Nothing here prints, logs or returns a password or a hash.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import stat
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass
from getpass import getpass  # noqa: F401  (re-exported so the CLI's prompts can be faked in tests)
from pathlib import Path
from typing import Any

PASSWORD_MIN = 12
SCRYPT_N, SCRYPT_R, SCRYPT_P = 2**15, 8, 1  # about 32 MB and a tenth of a second per check
NAME = re.compile(r"[a-z][a-z0-9_-]{0,31}")
ROLES = ("owner",)  # a read-only "viewer" comes when someone besides the owner needs access


class AuthFileError(ValueError):
    """A users or secret file that cannot be used. Names the file, never its contents."""


@dataclass(frozen=True)
class User:
    name: str
    role: str
    stamp: str  # a fingerprint of the stored hash: a new password ends the sessions of the old


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    key = _scrypt(password, salt, SCRYPT_N, SCRYPT_R, SCRYPT_P)
    return f"scrypt${SCRYPT_N}${SCRYPT_R}${SCRYPT_P}${salt.hex()}${key.hex()}"


def verify_password(password: str, stored: str) -> bool:
    """True only for the right password; a damaged or foreign hash is simply False."""
    try:
        scheme, n, r, p, salt, key = stored.split("$")
        if scheme != "scrypt":
            return False
        expected = bytes.fromhex(key)
        actual = _scrypt(password, bytes.fromhex(salt), int(n), int(r), int(p))
    except (ValueError, TypeError, OverflowError, MemoryError):
        return False
    return hmac.compare_digest(actual, expected)


def _scrypt(password: str, salt: bytes, n: int, r: int, p: int) -> bytes:
    return hashlib.scrypt(
        password.encode(), salt=salt, n=n, r=r, p=p, maxmem=128 * 1024 * 1024, dklen=32
    )


def _stamp(stored: str) -> str:
    return hashlib.sha256(stored.encode()).hexdigest()[:16]


def loose_permissions(path: Path) -> bool:
    """The file can be read or written by someone other than its owner."""
    return bool(stat.S_IMODE(path.stat().st_mode) & 0o077)


def _write_private(path: Path, text: str) -> None:
    """Write a file only its owner can read, replacing any old one in one step."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(4)}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, path)
    path.chmod(0o600)


def _valid_record(record: Any) -> bool:
    return (
        isinstance(record, dict)
        and isinstance(record.get("hash"), str)
        and record.get("role") in ROLES
    )


class UsersFile:
    """The accounts, as ``{"version": 1, "users": {name: {"role": ..., "hash": ...}}}``.

    Read again whenever the file changes, so a new password takes effect without a restart."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self._cache: tuple[tuple[int, int, int], dict[str, dict[str, str]]] | None = None
        self._lock = threading.Lock()
        self._dummy = ""  # a hash to check unknown names against, so they take as long

    def _users(self) -> dict[str, dict[str, str]]:
        if not self.path.exists():
            return {}
        st = self.path.stat()
        version = (st.st_ino, st.st_mtime_ns, st.st_size)  # a replaced file is a new inode
        with self._lock:
            if self._cache and self._cache[0] == version:
                return self._cache[1]
            try:
                raw: Any = json.loads(self.path.read_text(encoding="utf-8"))
                users = raw["users"]
                ok = isinstance(users, dict) and all(_valid_record(u) for u in users.values())
            except (OSError, ValueError, KeyError, TypeError):
                ok = False
            if not ok:
                raise AuthFileError(f"{self.path.name}: not a users file this version can read")
            self._cache = (version, users)
            return users

    def names(self) -> list[tuple[str, str]]:
        return sorted((name, u["role"]) for name, u in self._users().items())

    def has_owner(self) -> bool:
        return any(u["role"] == "owner" for u in self._users().values())

    def add(self, name: str, password: str, role: str = "owner") -> None:
        if not NAME.fullmatch(name):
            raise ValueError(
                "the name must be 1-32 lowercase letters, digits, - or _, starting with a letter"
            )
        if len(password) < PASSWORD_MIN:
            raise ValueError(f"the password must be at least {PASSWORD_MIN} characters")
        if role not in ROLES:
            raise ValueError(f"unknown role; known: {list(ROLES)}")
        users = dict(self._users())
        users[name] = {"role": role, "hash": hash_password(password)}
        _write_private(self.path, json.dumps({"version": 1, "users": users}, indent=1) + "\n")
        self._cache = None

    def user(self, name: str) -> User | None:
        record = self._users().get(name)
        return User(name, record["role"], _stamp(record["hash"])) if record else None

    def check(self, name: str, password: str) -> User | None:
        record = self._users().get(name)
        if record is None:
            self._dummy = self._dummy or hash_password(secrets.token_hex(8))
            verify_password(password, self._dummy)  # same work, same answer: no
            return None
        if not verify_password(password, record["hash"]):
            return None
        return User(name, record["role"], _stamp(record["hash"]))


def write_secret(path: Path) -> None:
    """A new random session key. Replacing it ends every session."""
    _write_private(Path(path), secrets.token_hex(32) + "\n")


def read_secret(path: Path) -> bytes | None:
    path = Path(path)
    if not path.exists():
        return None
    value = path.read_text(encoding="utf-8").strip()
    if len(value) < 64:
        raise AuthFileError(f"{path.name}: too short to be a session secret")
    return value.encode()


class LoginLimiter:
    """After ``max_failures`` wrong logins for a name within ``window_s`` seconds, that name is
    locked until ``window_s`` after the last of them. Kept in memory: a restart clears it."""

    def __init__(self, max_failures: int = 5, window_s: float = 15 * 60, keep: int = 1000):
        self.max_failures, self.window_s, self.keep = max_failures, window_s, keep
        self._failures: OrderedDict[str, list[float]] = OrderedDict()
        self._lock = threading.Lock()

    def _recent(self, name: str, now: float) -> list[float]:
        return [t for t in self._failures.get(name, []) if now - t < self.window_s]

    def locked(self, name: str) -> bool:
        with self._lock:
            return len(self._recent(name, time.monotonic())) >= self.max_failures

    def failed(self, name: str) -> None:
        with self._lock:
            now = time.monotonic()
            self._failures[name] = [*self._recent(name, now), now]
            self._failures.move_to_end(name)
            while len(self._failures) > self.keep:  # names nobody has are tracked too, bounded
                self._failures.popitem(last=False)

    def succeeded(self, name: str) -> None:
        with self._lock:
            self._failures.pop(name, None)
