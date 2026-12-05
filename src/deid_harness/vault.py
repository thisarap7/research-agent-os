"""Encrypted local token<->value vault (SQLite + Fernet). Never given to the agent/LLM."""
from __future__ import annotations
import hashlib, hmac, os, sqlite3, threading
from cryptography.fernet import Fernet
from .detectors import canon_bht

KEY_ENV = "DEID_VAULT_KEY"


def new_key() -> str:
    return Fernet.generate_key().decode()


def _norm(v: str) -> str:
    return " ".join(v.split()).casefold()


class Vault:
    def __init__(self, path: str, key: str | None = None):
        key = key or os.environ.get(KEY_ENV)
        if not key:
            raise RuntimeError(f"Set {KEY_ENV} (generate with deid_harness.vault.new_key()); "
                               "store it in Windows Credential Manager, never beside the vault.")
        self._f = Fernet(key.encode())
        self._hk = hashlib.sha256(b"hmac|" + key.encode()).digest()
        self._lock = threading.RLock()
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.execute("CREATE TABLE IF NOT EXISTS map(token TEXT PRIMARY KEY, kind TEXT, "
                        "h TEXT UNIQUE, value_enc BLOB)")
        self.db.execute("CREATE TABLE IF NOT EXISTS counters(kind TEXT PRIMARY KEY, n INTEGER)")
        self.db.commit()

    def close(self) -> None:
        """Release the SQLite handle (Windows cannot delete an open DB file)."""
        with self._lock:
            self.db.close()

    def __enter__(self) -> "Vault":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def _h(self, kind: str, value: str) -> str:
        norm = (canon_bht(value) if kind == "BHT" else None) or _norm(value)   # all written forms of a BHT -> one code
        return hmac.new(self._hk, f"{kind}|{norm}".encode(), hashlib.sha256).hexdigest()

    def token_if_known(self, kind: str, value: str) -> str | None:
        """Read-only lookup (never mints a token)."""
        with self._lock:
            row = self.db.execute("SELECT token FROM map WHERE h=?", (self._h(kind, value),)).fetchone()
            return row[0] if row else None

    def token_for(self, kind: str, value: str) -> str:
        with self._lock:
            return self._token_for(kind, value)

    def _token_for(self, kind: str, value: str) -> str:
        h = self._h(kind, value)
        row = self.db.execute("SELECT token FROM map WHERE h=?", (h,)).fetchone()
        if row:
            return row[0]
        n = (self.db.execute("SELECT n FROM counters WHERE kind=?", (kind,)).fetchone() or (0,))[0] + 1
        tok = f"[{kind}_{n:04d}]"
        self.db.execute("INSERT OR REPLACE INTO counters VALUES(?,?)", (kind, n))
        self.db.execute("INSERT INTO map VALUES(?,?,?,?)", (tok, kind, h, self._f.encrypt(value.encode())))
        self.db.commit()
        return tok

    def value_for(self, token: str) -> str | None:
        with self._lock:
            row = self.db.execute("SELECT value_enc FROM map WHERE token=?", (token,)).fetchone()
            return self._f.decrypt(row[0]).decode() if row else None

    def all_values(self) -> list[str]:
        with self._lock:
            return [self._f.decrypt(r[0]).decode() for r in self.db.execute("SELECT value_enc FROM map")]
