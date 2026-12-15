"""Private, resumable TapeShift audit state. Media hashes are always recomputed."""
from contextlib import contextmanager
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import subprocess
import threading
import zlib

DB_NAME = ".tapeshift.sqlite3"
FORMAT = "tapeshift.audit/1"


def fingerprint(*values):
    return sha256(json.dumps(values, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def engine_version():
    # An FFmpeg upgrade or changes to scan/QC code invalidate old evidence.
    h = sha256()
    for module in ("cache", "verify", "dv"):
        source = Path(__file__).with_name(f"tapeshift_{module}.py").read_bytes()
        # Inventory, provenance and recommendations are rebuilt on every run.
        h.update(source.partition(b"\ndef inventory(root):")[0] if module == "verify" else source)
    for tool in ("ffmpeg", "ffprobe"):
        h.update(subprocess.check_output([tool, "-version"], timeout=15))
    return h.hexdigest()


class Cache:
    def __init__(self, db):
        self.db = db
        self.version = engine_version() if db else None
        self.lock = threading.Lock()
        self.stats = dict(persistent=bool(db), hits=0, misses=0, pair_hits=0,
                          pair_misses=0, errors=0, previews_reused=False)

    def get(self, kind, key):
        if not self.db:
            return None
        with self.lock:
            row = self.db.execute("SELECT payload, digest FROM entries WHERE id=?",
                                  (fingerprint(self.version, kind, key),)).fetchone()
        if row:
            payload, checksum = row
            try:
                if sha256(fingerprint(self.version, kind, key).encode() + payload).digest() == checksum:
                    return json.loads(zlib.decompress(payload))
            except (ValueError, TypeError, zlib.error):
                pass
            self.stats["errors"] += 1  # Damaged row: recompute from the originals.
        return None

    def put(self, kind, key, data):
        if self.db:
            payload = zlib.compress(json.dumps(data, separators=(",", ":")).encode(), level=1)
            entry = fingerprint(self.version, kind, key)
            row = (entry, payload, sha256(entry.encode() + payload).digest())
            with self.lock, self.db:
                self.db.execute("INSERT OR REPLACE INTO entries VALUES (?,?,?)", row)


@contextmanager
def workspace(root, output, resume, persistent):
    """Reserve a fresh workspace, or validate an existing audit before reuse."""
    # Case variants on macOS and aliases on mounted shares can foil string checks.
    from tapeshift_pilot import outside
    roots = [root] if isinstance(root, Path) else root
    output = outside(roots, output)
    root = roots[0] if len(roots) == 1 else json.dumps(list(map(str, roots)))
    db_path = output / DB_NAME
    if resume:
        if (not persistent or not db_path.is_file() or db_path.is_symlink()
                or db_path.stat().st_nlink != 1):
            raise ValueError("--resume requires the original local TapeShift audit directory")
        for suffix in ("-journal", "-wal", "-shm"):
            other = output / (DB_NAME + suffix)
            if other.is_symlink() or (other.exists() and other.stat().st_nlink != 1):
                raise ValueError("unsafe SQLite auxiliary file")
    else:
        output.mkdir(mode=0o700, exist_ok=False)
    if not persistent:
        yield Cache(None)
        return
    db = sqlite3.connect(db_path, check_same_thread=False)
    try:
        db.execute("PRAGMA trusted_schema = OFF")
        if resume:
            if db.execute("SELECT format, root FROM audit").fetchall() != [(FORMAT, str(root))]:
                raise ValueError("audit format or original archive root does not match")
        else:
            with db:
                db.execute("CREATE TABLE audit (format TEXT, root TEXT)")
                db.execute("INSERT INTO audit VALUES (?, ?)", (FORMAT, str(root)))
                db.execute("CREATE TABLE entries (id TEXT PRIMARY KEY, payload BLOB, digest BLOB)")
        yield Cache(db)
    finally:
        db.close()
