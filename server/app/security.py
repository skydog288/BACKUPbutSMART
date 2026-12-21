"""Passwörter, Tokens und Verschlüsselung der Geheimnisse."""
import base64
import hashlib
import hmac
import os
import secrets

from cryptography.fernet import Fernet, InvalidToken

from . import db

_fernet = None


def _key_file():
    return os.path.join(db.DATA_DIR, "secret.key")


def master_key() -> bytes:
    """Schlüssel aus BBS_SECRET_KEY oder aus /data/secret.key (wird beim ersten Start erzeugt)."""
    env = os.environ.get("BBS_SECRET_KEY")
    if env:
        return base64.urlsafe_b64encode(hashlib.sha256(env.encode()).digest())
    path = _key_file()
    if not os.path.exists(path):
        os.makedirs(db.DATA_DIR, exist_ok=True)
        with open(path, "wb") as f:
            f.write(Fernet.generate_key())
        os.chmod(path, 0o600)
    with open(path, "rb") as f:
        return f.read().strip()


def fernet() -> Fernet:
    global _fernet
    if _fernet is None:
        _fernet = Fernet(master_key())
    return _fernet


def encrypt(value: str) -> str:
    if value is None or value == "":
        return ""
    return "enc:" + fernet().encrypt(value.encode()).decode()


def decrypt(value: str) -> str:
    if not value:
        return ""
    if not value.startswith("enc:"):
        return value
    try:
        return fernet().decrypt(value[4:].encode()).decode()
    except InvalidToken:
        return ""


def session_secret() -> str:
    return hashlib.sha256(master_key() + b"session").hexdigest()


def hash_password(pw: str) -> str:
    salt = os.urandom(16)
    h = hashlib.scrypt(pw.encode(), salt=salt, n=2 ** 14, r=8, p=1)
    return "scrypt$" + salt.hex() + "$" + h.hex()


def verify_password(pw: str, stored: str) -> bool:
    try:
        _, salt, h = stored.split("$")
        calc = hashlib.scrypt(pw.encode(), salt=bytes.fromhex(salt), n=2 ** 14, r=8, p=1)
        return hmac.compare_digest(calc.hex(), h)
    except Exception:
        return False


def new_token(n=32) -> str:
    return secrets.token_urlsafe(n)


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()
