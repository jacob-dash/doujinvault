"""Encryption at rest for DoujinVault.

Key:   a random 256-bit data key, kept on disk only wrapped (AES-GCM) by a key derived from your passphrase
       with scrypt (data/vault.key.json). Changing the passphrase only rewraps the key.
Files: AES-256-GCM in 64 KiB chunks (the STREAM construction: nonce = last-chunk flag + chunk counter), so any
       byte range - a video seek - decrypts without reading the rest of the file, and a reordered or cut-short file
       fails to decrypt instead of returning wrong data. Each file has its own key, derived from the data key and
       a random 128-bit salt in its header, so nonces never repeat across files. Each file is also bound to its
       place in the vault (gallery or video, number, file name), so files cannot be swapped with one another.
       Files written before this (header "DVE1": one shared key, a 56-bit random nonce prefix, no binding) are
       still read.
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
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

MAGIC = b"DVE2"                       # current format: magic + per-file salt
SALT = 16
HEADER = len(MAGIC) + SALT            # 20 bytes
OLD_MAGIC = b"DVE1"                   # earlier format: magic + 7-byte nonce prefix, shared key
OLD_HEADER = 11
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


# ---- inbox: links added while the vault is locked. They are sealed to a public key (X25519 + HKDF + AES-GCM),
# so a locked vault can take new links without the passphrase, and the disk never holds them readable. Only the
# matching private key opens them, and that is kept sealed with the data key.
def _inbox_key(shared, epub, pub):
    return HKDF(hashes.SHA256(), 32, None, b"doujinvault inbox" + epub + pub).derive(shared)


def inbox_public(priv):
    return X25519PrivateKey.from_private_bytes(priv).public_key().public_bytes_raw()


def new_inbox_keypair():
    """(private, public) as raw 32-byte keys."""
    priv = X25519PrivateKey.generate()
    return priv.private_bytes_raw(), priv.public_key().public_bytes_raw()


def seal_to(pub, data):
    eph = X25519PrivateKey.generate()
    epub = eph.public_key().public_bytes_raw()
    nonce = secrets.token_bytes(12)
    key = _inbox_key(eph.exchange(X25519PublicKey.from_public_bytes(pub)), epub, pub)
    return epub + nonce + AESGCM(key).encrypt(nonce, data, None)


def open_sealed(priv, blob):
    sk = X25519PrivateKey.from_private_bytes(priv)
    pub = sk.public_key().public_bytes_raw()
    epub, nonce, body = blob[:32], blob[32:44], blob[44:]
    key = _inbox_key(sk.exchange(X25519PublicKey.from_public_bytes(epub)), epub, pub)
    return AESGCM(key).decrypt(nonce, body, None)


class Cipher:
    def __init__(self, key):
        sub = lambda label: hmac.new(key, label, hashlib.sha256).digest()
        self._files = sub(b"files")
        self._aead = AESGCM(self._files)       # DVE1 files only
        self._names = sub(b"names")

    # -- names
    def name(self, text):
        return hmac.new(self._names, text.encode("utf-8"), hashlib.sha256).hexdigest()[:32]

    # -- whole blobs / streams
    @staticmethod
    def _nonce(prefix, i, last):
        return prefix + (b"\x01" if last else b"\x00") + struct.pack(">I", i)

    def _file_aead(self, salt):
        return AESGCM(hmac.new(self._files, b"file key" + salt, hashlib.sha256).digest())

    def encrypt_chunks(self, chunks, aad=b""):
        """chunks: iterable of plaintext pieces (any sizes). Yields the encrypted file, piece by piece.
        aad names the file's place in the vault; reading it back needs the same value."""
        salt = secrets.token_bytes(SALT)
        aead, prefix = self._file_aead(salt), bytes(7)
        yield MAGIC + salt
        buf, i = b"", 0
        for piece in chunks:
            buf += piece
            while len(buf) > CHUNK:           # strictly more: the final chunk must be held back for its flag
                yield aead.encrypt(self._nonce(prefix, i, False), buf[:CHUNK], aad)
                buf, i = buf[CHUNK:], i + 1
        yield aead.encrypt(self._nonce(prefix, i, True), buf, aad)

    def seal(self, data, aad=b""):
        return b"".join(self.encrypt_chunks([data], aad))

    def open_blob(self, blob, aad=b""):
        size = plain_size(len(blob), header_size(blob[:4]))
        return b"".join(self._chunks(lambda off, n: blob[off:off + n], len(blob), 0, size, aad))

    # -- files
    def write_file(self, path, chunks, aad=b""):
        """Encrypt to path atomically (a half-written file never takes the real name)."""
        path = Path(path)
        tmp = path.with_name(path.name + ".part")
        with open(tmp, "wb") as f:
            for piece in self.encrypt_chunks(chunks, aad):
                f.write(piece)
        os.replace(tmp, path)

    def read_file(self, path, start=0, length=None, aad=b""):
        """Yields decrypted bytes [start, start+length) of an encrypted file."""
        with open(path, "rb") as f:
            total = os.fstat(f.fileno()).st_size
            if length is None:
                length = plain_size(total, header_size(f.read(4))) - start

            def read(off, n):
                f.seek(off)
                return f.read(n)
            yield from self._chunks(read, total, start, length, aad)

    def _chunks(self, read, total, start, length, aad=b""):
        hsize = header_size(read(0, 4))
        if total < hsize + TAG:
            raise ValueError("not an encrypted vault file")
        head = read(0, hsize)
        if head[:4] == MAGIC:
            aead, prefix = self._file_aead(head[4:]), bytes(7)
        else:                                   # DVE1: shared key, prefix from the header, no binding
            aead, prefix, aad = self._aead, head[4:], None
        count = -(-(total - hsize) // (CHUNK + TAG))
        end = start + length
        i = start // CHUNK
        while i < count and i * CHUNK < end or (length == 0 and i == 0 and i < count):
            ct = read(hsize + i * (CHUNK + TAG), CHUNK + TAG)
            pt = aead.decrypt(self._nonce(prefix, i, i == count - 1), ct, aad)
            lo = max(start - i * CHUNK, 0)
            hi = min(end - i * CHUNK, len(pt))
            if hi > lo:
                yield pt[lo:hi]
            if length == 0:
                break
            i += 1


def header_size(magic):
    if magic == MAGIC:
        return HEADER
    if magic == OLD_MAGIC:
        return OLD_HEADER
    raise ValueError("not an encrypted vault file")


def file_plain_size(path):
    with open(path, "rb") as f:
        return plain_size(os.fstat(f.fileno()).st_size, header_size(f.read(4)))


def plain_size(cipher_size, header=HEADER):
    body = cipher_size - header
    count = -(-body // (CHUNK + TAG))
    return body - count * TAG


def file_chunks(path, size=1024 * 1024):
    with open(path, "rb") as f:
        while True:
            b = f.read(size)
            if not b:
                return
            yield b


# ---- this Windows account's own key store (DPAPI): lets a signed-in GitHub session open the vault without the
# passphrase. Only this Windows user on this PC can unwrap it, so a copied data folder still needs the passphrase.
def _dpapi(data, entropy, protect):
    import ctypes
    from ctypes import wintypes

    class Blob(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    def blob(b):
        buf = ctypes.create_string_buffer(b, len(b))
        return Blob(len(b), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), buf

    crypt32, kernel32 = ctypes.windll.crypt32, ctypes.windll.kernel32
    src, _keep1 = blob(data)
    ent, _keep2 = blob(entropy)
    out = Blob()
    fn = crypt32.CryptProtectData if protect else crypt32.CryptUnprotectData
    # CRYPTPROTECT_UI_FORBIDDEN: never show a prompt (the vault runs without a window).
    if not fn(ctypes.byref(src), None, ctypes.byref(ent), None, None, 0x1, ctypes.byref(out)):
        raise OSError(f"DPAPI failed ({ctypes.GetLastError()})")
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        kernel32.LocalFree(out.pbData)


DPAPI_ENTROPY = b"doujinvault github unlock v1"
dpapi_available = os.name == "nt"


def dpapi_protect(data):
    return _dpapi(data, DPAPI_ENTROPY, True)


def dpapi_unprotect(data):
    return _dpapi(data, DPAPI_ENTROPY, False)


# ---- the same feature off Windows: there is no DPAPI, so the copy of the data key is wrapped (AES-256-GCM) by a
# separate 32-byte device key that lives outside the data folder: VAULT_DEVICE_KEY_FILE, or the systemd credential
# "vault-device-key" (LoadCredential= / LoadCredentialEncrypted=, read from $CREDENTIALS_DIRECTORY). As with DPAPI,
# a copied data folder alone still needs the passphrase. No device key file: GitHub unlock stays off.
DEVICE_MAGIC = b"DVDK1"


def device_key_file():
    p = os.environ.get("VAULT_DEVICE_KEY_FILE", "").strip()
    if not p and os.environ.get("CREDENTIALS_DIRECTORY"):
        p = os.path.join(os.environ["CREDENTIALS_DIRECTORY"], "vault-device-key")
    return Path(p) if p and os.path.isfile(p) else None


def _device_key():
    path = device_key_file()
    if path is None:
        raise OSError("no device key file")
    raw = path.read_bytes().strip()
    if len(raw) == 64:          # written as hex (openssl rand -hex 32)
        try:
            raw = bytes.fromhex(raw.decode("ascii"))
        except (UnicodeDecodeError, ValueError):
            pass
    if len(raw) != 32:
        raise OSError("device key file must hold 32 bytes (or 64 hex characters)")
    return raw


def device_available():
    if os.name == "nt":
        return True
    try:
        _device_key()
        return True
    except OSError:
        return False


def device_protect(data):
    if os.name == "nt":
        return dpapi_protect(data)
    nonce = secrets.token_bytes(12)
    return DEVICE_MAGIC + nonce + AESGCM(_device_key()).encrypt(nonce, data, DPAPI_ENTROPY)


def device_unprotect(blob):
    if os.name == "nt":
        return dpapi_unprotect(blob)
    if not blob.startswith(DEVICE_MAGIC):
        raise OSError("not a device-wrapped key")
    n = len(DEVICE_MAGIC)
    try:
        return AESGCM(_device_key()).decrypt(blob[n:n + 12], blob[n + 12:], DPAPI_ENTROPY)
    except InvalidTag:
        raise OSError("device key does not open this copy (a different device key?)") from None
