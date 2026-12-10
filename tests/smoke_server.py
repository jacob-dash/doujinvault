"""End-to-end check of the engine on a throwaway vault (never the real one):

    python tests/smoke_server.py <port> [--url http://127.0.0.1:<port>]

Without --url it starts server/vault.py itself on a temporary VAULT_DATA with a temporary device key and gate
secret, and restarts it after Lock (exit 75) the way start.bat / systemd do. With --url it only probes a running
engine (/healthz and /api/vault/state), for checking an installed service.

Path: /healthz -> plain vault -> foreign Host refused -> encrypt -> lock
(exit 75) -> locked -> GitHub unlock with a wrong secret 403 -> right secret opens (device copy made at encrypt)
-> lock -> passphrase unlock.
"""
import json
import os
import secrets
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def call(base, method, path, body=None, headers=None):
    h = {"Host": base.split("//", 1)[1], "X-DoujinVault": "1", **(headers or {})}
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        h["Content-Type"] = "application/json"
    req = urllib.request.Request(base + path, data=data, method=method, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def wait_up(base, proc=None, seconds=30):
    end = time.time() + seconds
    while time.time() < end:
        if proc is not None and proc.poll() is not None:
            raise SystemExit(f"engine exited early ({proc.returncode})")
        try:
            if call(base, "GET", "/healthz")[0] == 200:
                return
        except OSError:
            pass
        time.sleep(0.2)
    raise SystemExit("engine did not answer /healthz")


def check(cond, what):
    print(("ok   " if cond else "FAIL ") + what, flush=True)
    if not cond:
        raise SystemExit(1)


def main():
    port = int(sys.argv[1])
    if "--url" in sys.argv:
        base = sys.argv[sys.argv.index("--url") + 1].rstrip("/")
        wait_up(base)
        code, st = call(base, "GET", "/api/vault/state")
        check(code == 200 and st.get("mode") in ("plain", "locked", "unlocked"), f"/api/vault/state: {st.get('mode')}")
        return
    base = f"http://127.0.0.1:{port}"
    tmp = tempfile.TemporaryDirectory()
    keyfile = Path(tmp.name) / "device.key"
    keyfile.write_text(secrets.token_hex(32))
    gate = secrets.token_hex(32)
    env = {**os.environ, "VAULT_DATA": str(Path(tmp.name) / "data"), "VAULT_PORT": str(port), "VAULT_ALIAS": "",
           "VAULT_GATE_SECRET": gate, "VAULT_DEVICE_KEY_FILE": str(keyfile), "VAULT_IDLE_LOCK_MINUTES": "0",
           "PYTHONUNBUFFERED": "1"}
    log = open(Path(tmp.name) / "engine.log", "w")

    def start():
        p = subprocess.Popen([sys.executable, str(ROOT / "server" / "vault.py")], env=env, stdout=log,
                             stderr=subprocess.STDOUT, cwd=str(ROOT))
        wait_up(base, p)
        return p

    proc = start()
    try:
        check(call(base, "GET", "/healthz") == (200, {"ok": True}), "/healthz")
        code, st = call(base, "GET", "/api/vault/state")
        check(code == 200 and st["mode"] == "plain", "fresh vault is plain")
        code, _ = call(base, "GET", "/healthz", headers={"Host": "evil.example"})
        check(code == 403, "foreign Host refused")
        pw = "smoke-" + secrets.token_hex(8)
        code, st = call(base, "POST", "/api/vault/encrypt", {"passphrase": pw})
        check(code == 200, f"encrypt ({code})")
        code, st = call(base, "GET", "/api/vault/state")
        check(st["mode"] == "unlocked" and st["github_unlock"], f"unlocked, GitHub unlock set up ({st})")
        devcopy = Path(env["VAULT_DATA"]) / ("vault.key.dpapi" if os.name == "nt" else "vault.key.device")
        check(devcopy.exists(), f"device copy {devcopy.name} written")
        for round_ in ("github", "passphrase"):
            call(base, "POST", "/api/vault/lock", {})
            check(proc.wait(timeout=30) == 75, "Lock exits with 75")
            proc = start()
            code, st = call(base, "GET", "/api/vault/state")
            check(st["mode"] == "locked", "back locked after restart")
            if round_ == "github":
                code, _ = call(base, "POST", "/api/vault/github-unlock", {}, {"X-Vault-Gate": "wrong"})
                check(code == 403, "GitHub unlock with a wrong gate secret refused")
                code, _ = call(base, "POST", "/api/vault/github-unlock", {}, {"X-Vault-Gate": gate})
                check(code == 200, f"GitHub unlock with the gate secret ({code})")
            else:
                code, _ = call(base, "POST", "/api/vault/unlock", {"passphrase": "wrong-pass"})
                check(code != 200, "wrong passphrase refused")
                code, _ = call(base, "POST", "/api/vault/unlock", {"passphrase": pw})
                check(code == 200, "passphrase unlock")
            code, st = call(base, "GET", "/api/vault/state")
            check(st["mode"] == "unlocked", f"unlocked by {round_}")
        code, st = call(base, "GET", "/api/galleries")
        check(code == 200, "gallery list answers while unlocked")
        if os.name != "nt":
            proc.terminate()
            check(proc.wait(timeout=15) == 0, "SIGTERM saves and exits 0")
        print("all smoke checks passed")
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
        log.close()
        if os.environ.get("SMOKE_SHOW_LOG"):
            print((Path(tmp.name) / "engine.log").read_text())
        tmp.cleanup()


if __name__ == "__main__":
    main()
