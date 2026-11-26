"""Encryption at rest for DoujinVault.

Key:   a random 256-bit data key, kept on disk only wrapped (AES-GCM) by a key derived from your passphrase
       with scrypt (data/vault.key.json). Changing the passphrase only rewraps the key.
Files: AES-256-GCM in 64 KiB chunks (the STREAM construction: nonce = random file prefix + last-chunk flag +
       chunk counter), so any byte range - a video seek - decrypts without reading the rest of the file, and a
       reordered, swapped or cut-short file fails to decrypt instead of returning wrong data.
Names: folders and file names are HMACs of the real ones, so the disk shows neither gallery numbers nor titles.
"""
import base64
import hashlib
import hmac
import json
import os
import secrets
import struct
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

MAGIC = b"DVE1"
PREFIX = 7
HEADER = len(MAGIC) + PREFIX          # 11 bytes
CHUNK = 64 * 1024                     # plaintext bytes per chunk
TAG = 16
SCRYPT = {"n": 2 ** 17, "r": 8, "p": 1}


class WrongPassphrase(Exception):
    pass


b64 = lambda b: base64.b64encode(b).decode()
unb64 = base64.b64decode


def _kek(passphrase, salt, n, r, p):
    return hashlib.scrypt(passphrase.encode("utf-8"), salt=salt, n=n, r=r, p=p, maxmem=256 * 1024 * 1024, dklen=32)


def write_atomic(path, data):
    tmp = path.with_name(path.name + ".part")
    with open(tmp, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def create_keyfile(path, passphrase):
    """New random data key, wrapped with the passphrase. Returns the data key."""
    key, salt, nonce = secrets.token_bytes(32), secrets.token_bytes(16), secrets.token_bytes(12)
    wrapped = AESGCM(_kek(passphrase, salt, **SCRYPT)).encrypt(nonce, key, b"doujinvault key")
    doc = {"v": 1, "kdf": {"name": "scrypt", **SCRYPT, "salt": b64(salt)}, "key": b64(nonce + wrapped)}
    write_atomic(Path(path), json.dumps(doc, indent=1).encode())
    return key


def open_keyfile(path, passphrase):
    doc = json.loads(Path(path).read_text())
    k = doc["kdf"]
    blob = unb64(doc["key"])
    try:
        return AESGCM(_kek(passphrase, unb64(k["salt"]), k["n"], k["r"], k["p"])).decrypt(
            blob[:12], blob[12:], b"doujinvault key")
    except InvalidTag:
        raise WrongPassphrase from None


def rewrap_keyfile(path, old, new):
    key = open_keyfile(path, old)
    salt, nonce = secrets.token_bytes(16), secrets.token_bytes(12)
    wrapped = AESGCM(_kek(new, salt, **SCRYPT)).encrypt(nonce, key, b"doujinvault key")
    doc = {"v": 1, "kdf": {"name": "scrypt", **SCRYPT, "salt": b64(salt)}, "key": b64(nonce + wrapped)}
    write_atomic(Path(path), json.dumps(doc, indent=1).encode())


class Cipher:
    def __init__(self, key):
        sub = lambda label: hmac.new(key, label, hashlib.sha256).digest()
        self._aead = AESGCM(sub(b"files"))
        self._names = sub(b"names")

    # -- names
    def name(self, text):
        return hmac.new(self._names, text.encode("utf-8"), hashlib.sha256).hexdigest()[:32]

    # -- whole blobs / streams
    def _nonce(self, prefix, i, last):
        return prefix + (b"\x01" if last else b"\x00") + struct.pack(">I", i)

    def encrypt_chunks(self, chunks):
        """chunks: iterable of plaintext pieces (any sizes). Yields the encrypted file, piece by piece."""
        prefix = secrets.token_bytes(PREFIX)
        yield MAGIC + prefix
        buf, i = b"", 0
        for piece in chunks:
            buf += piece
            while len(buf) > CHUNK:           # strictly more: the final chunk must be held back for its flag
                yield self._aead.encrypt(self._nonce(prefix, i, False), buf[:CHUNK], None)
                buf, i = buf[CHUNK:], i + 1
        yield self._aead.encrypt(self._nonce(prefix, i, True), buf, None)

    def seal(self, data):
        return b"".join(self.encrypt_chunks([data]))

    def open_blob(self, blob):
        size = plain_size(len(blob))
        return b"".join(self._chunks(lambda off, n: blob[off:off + n], len(blob), 0, size))

    # -- files
    def write_file(self, path, chunks):
        """Encrypt to path atomically (a half-written file never takes the real name)."""
        path = Path(path)
        tmp = path.with_name(path.name + ".part")
        with open(tmp, "wb") as f:
            for piece in self.encrypt_chunks(chunks):
                f.write(piece)
        os.replace(tmp, path)

    def read_file(self, path, start=0, length=None):
        """Yields decrypted bytes [start, start+length) of an encrypted file."""
        with open(path, "rb") as f:
            total = os.fstat(f.fileno()).st_size
            size = plain_size(total)
            if length is None:
                length = size - start

            def read(off, n):
                f.seek(off)
                return f.read(n)
            yield from self._chunks(read, total, start, length)

    def _chunks(self, read, total, start, length):
        if total < HEADER + TAG:
            raise ValueError("not an encrypted vault file")
        head = read(0, HEADER)
        if head[:4] != MAGIC:
            raise ValueError("not an encrypted vault file")
        prefix = head[4:]
        count = -(-(total - HEADER) // (CHUNK + TAG))
        end = start + length
        i = start // CHUNK
        while i < count and i * CHUNK < end or (length == 0 and i == 0 and i < count):
            ct = read(HEADER + i * (CHUNK + TAG), CHUNK + TAG)
            pt = self._aead.decrypt(self._nonce(prefix, i, i == count - 1), ct, None)
            lo = max(start - i * CHUNK, 0)
            hi = min(end - i * CHUNK, len(pt))
            if hi > lo:
                yield pt[lo:hi]
            if length == 0:
                break
            i += 1


def plain_size(cipher_size):
    body = cipher_size - HEADER
    count = -(-body // (CHUNK + TAG))
    return body - count * TAG


def file_chunks(path, size=1024 * 1024):
    with open(path, "rb") as f:
        while True:
            b = f.read(size)
            if not b:
                return
            yield b
