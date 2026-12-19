import base64
import hashlib
import json
import os
import tempfile
import threading
from contextlib import contextmanager
from typing import Any, Dict, Optional

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from app.config import get_settings

try:
    import fcntl
    HAS_FCNTL = True
except ImportError:
    HAS_FCNTL = False


class CryptoStorageError(Exception):
    """Raised when encrypted storage read/write fails."""


class CryptoStorage:
    """
    Encrypted JSON storage using AES-256-GCM with atomic writes and file locking.
    File format (JSON envelope):
      {
        "v": 1,
        "alg": "AES-256-GCM",
        "nonce": "<base64>",
        "ciphertext": "<base64>"
      }
    """

    def __init__(self, key_str: Optional[str] = None) -> None:
        settings = get_settings()
        raw_key = (key_str or settings.ENCRYPTION_KEY or "").strip()
        if not raw_key or raw_key.startswith("REPLACE_WITH"):
            # Fallback for dev/testing only; production should always set ENCRYPTION_KEY
            raw_key = settings.APP_SECRET_KEY or "default-insecure-dev-key"

        self._key = self._derive_key(raw_key)
        self._aesgcm = AESGCM(self._key)
        self._locks: Dict[str, threading.Lock] = {}
        self._locks_guard = threading.Lock()

    @staticmethod
    def _derive_key(raw_key: str) -> bytes:
        """Decode 32-byte urlsafe base64 key, or derive 32-byte key via SHA-256."""
        try:
            decoded = base64.urlsafe_b64decode(raw_key.encode("utf-8"))
            if len(decoded) == 32:
                return decoded
        except Exception:
            pass
        return hashlib.sha256(raw_key.encode("utf-8")).digest()

    def _get_thread_lock(self, path: str) -> threading.Lock:
        abs_path = os.path.abspath(path)
        with self._locks_guard:
            if abs_path not in self._locks:
                self._locks[abs_path] = threading.Lock()
            return self._locks[abs_path]

    @contextmanager
    def _file_lock(self, path: str):
        """Acquire in-process thread lock and OS-level advisory lock (Linux)."""
        tlock = self._get_thread_lock(path)
        lock_file_path = f"{path}.lock"
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        with tlock:
            if HAS_FCNTL:
                with open(lock_file_path, "a+") as lf:
                    fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
                    try:
                        yield
                    finally:
                        fcntl.flock(lf.fileno(), fcntl.LOCK_UN)
            else:
                yield

    def encrypt_data(self, data: Any) -> Dict[str, Any]:
        plaintext = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        nonce = os.urandom(12)  # 96-bit nonce for AES-GCM
        ciphertext = self._aesgcm.encrypt(nonce, plaintext, None)
        return {
            "v": 1,
            "alg": "AES-256-GCM",
            "nonce": base64.b64encode(nonce).decode("ascii"),
            "ciphertext": base64.b64encode(ciphertext).decode("ascii"),
        }

    def decrypt_data(self, envelope: Dict[str, Any]) -> Any:
        try:
            nonce = base64.b64decode(envelope["nonce"])
            ciphertext = base64.b64decode(envelope["ciphertext"])
            plaintext = self._aesgcm.decrypt(nonce, ciphertext, None)
            return json.loads(plaintext.decode("utf-8"))
        except Exception as exc:
            raise CryptoStorageError(f"Failed to decrypt data: {exc}") from exc

    def read_json(self, path: str, default: Any = None) -> Any:
        """Read and decrypt a JSON file. Returns `default` if file does not exist."""
        if not os.path.exists(path):
            return default
        with self._file_lock(path):
            if not os.path.exists(path):
                return default
            try:
                with open(path, "r", encoding="utf-8") as f:
                    envelope = json.load(f)
                return self.decrypt_data(envelope)
            except CryptoStorageError:
                raise
            except Exception as exc:
                raise CryptoStorageError(f"Failed to read {path}: {exc}") from exc

    def write_json(self, path: str, data: Any) -> None:
        """Encrypt and atomically write JSON data to `path`."""
        abs_path = os.path.abspath(path)
        parent_dir = os.path.dirname(abs_path)
        os.makedirs(parent_dir, exist_ok=True)
        envelope = self.encrypt_data(data)

        with self._file_lock(abs_path):
            fd, tmp_path = tempfile.mkstemp(prefix=".tmp_", suffix=".json", dir=parent_dir)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as tmp_file:
                    json.dump(envelope, tmp_file, ensure_ascii=False)
                    tmp_file.flush()
                    os.fsync(tmp_file.fileno())
                os.replace(tmp_path, abs_path)
            except Exception as exc:
                if os.path.exists(tmp_path):
                    try:
                        os.remove(tmp_path)
                    except OSError:
                        pass
                raise CryptoStorageError(f"Failed to write {abs_path}: {exc}") from exc

    def delete_file(self, path: str) -> None:
        if os.path.exists(path):
            with self._file_lock(path):
                if os.path.exists(path):
                    os.remove(path)


_storage_instance: Optional[CryptoStorage] = None


def get_storage() -> CryptoStorage:
    global _storage_instance
    if _storage_instance is None:
        _storage_instance = CryptoStorage()
    return _storage_instance
