"""Sealing: a secret kept in the database in a form that only this program can open.

The key is a setting. `purpose` keeps a value sealed for one use from being opened for another.
"""

import base64
import hashlib

from cryptography.fernet import Fernet


def _fernet(key: str, purpose: str) -> Fernet:
    digest = hashlib.sha256(f"{purpose}:".encode() + key.encode())
    return Fernet(base64.urlsafe_b64encode(digest.digest()))


def seal(key: str, purpose: str, text: str) -> str:
    return _fernet(key, purpose).encrypt(text.encode()).decode()


def unseal(key: str, purpose: str, sealed: str) -> str:
    return _fernet(key, purpose).decrypt(sealed.encode()).decode()
