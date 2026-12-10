# DoujinVault engine on Linux (systemd)

The engine (`server/vault.py`) runs as its own service, `sphere-vault`, on `127.0.0.1:8765`. On Windows NewsMap
starts it and restarts it; on Linux systemd does that, and NewsMap only talks to it (NewsMap: `VAULT_KEEPALIVE=false`,
`VAULT_ENGINE_URL=http://127.0.0.1:8765`; see NewsMap's own Linux notes).

Tested on Ubuntu 24.04 (Python 3.12). Windows runs Python 3.13; the code needs 3.11 or newer.

## Install

    sudo deploy/linux/install.sh                 # install or update, do not start
    sudo deploy/linux/install.sh --with-video    # also yt-dlp (venv) + ffmpeg and nodejs (apt)
    sudo systemctl enable --now sphere-vault     # or add --start to the install line

What it does (safe to run again):

| Where | What |
| --- | --- |
| `/opt/sphere/vault/server` | the code and `web/` (replaced on every run) |
| `/opt/sphere/vault/venv` | Python venv with `requirements.txt` (cryptography, pillow) and, with `--with-video`, yt-dlp |
| `/var/lib/sphere/vault` | `VAULT_DATA`, owner `sphere-vault`, mode 700 |
| `/etc/sphere/vault.env` | settings, mode 600, made from `vault.env.example` only if missing |
| `/etc/sphere/vault-device.key` | 32 random bytes (hex) for GitHub unlock, root only, made only if missing |
| `/etc/systemd/system/sphere-vault.service` | the unit |

The service runs as its own system user `sphere-vault` (not the shared `sphere` user), so no other app can read
the archive. Logs go to journald: `journalctl -u sphere-vault -f`.

Videos need `--with-video`: yt-dlp runs as `python -m yt_dlp` from the venv, ffmpeg/ffprobe must be on PATH, and
Node is used for YouTube's player script when present. Without them galleries and images still work and the page
says ffmpeg / yt-dlp is missing. The unit leaves `MemoryDenyWriteExecute` off for Node's JIT. yt-dlp should be
kept fresh: re-run `install.sh --with-video` (it upgrades yt-dlp) when YouTube downloads start failing.

## Settings (`/etc/sphere/vault.env`)

| Key | Default | Meaning |
| --- | --- | --- |
| `VAULT_DATA` | `/var/lib/sphere/vault` | the archive |
| `VAULT_PORT` | `8765` | port on 127.0.0.1 |
| `VAULT_ALIAS` | empty | the desktop short name (`https://vault/` on 127.0.0.2:80/443); keep empty on the server |
| `VAULT_PUBLIC_URL` | empty | `https://vault.spherein.space`: direct browser visits are sent there |
| `VAULT_GATE_SECRET` | empty | lets NewsMap ask for a GitHub unlock; must equal NewsMap's value (below) |
| `VAULT_DEVICE_KEY_FILE` | the systemd credential | key file that wraps the GitHub-unlock copy of the data key |
| `VAULT_IDLE_LOCK_MINUTES` | `60` | auto-lock after this long without use, `0` = off |
| `VAULT_VIDEO_SITES` | YouTube, xvideos | extra sites videos may be saved from |

`VAULT_GATE_SECRET` is what NewsMap derives from its `SESSION_SECRET` (NewsMap `server/config.js`):

    node -e 'const c=require("crypto");console.log(c.createHmac("sha256",process.argv[1].trim()).update("doujinvault-gate").digest("hex"))' "$SESSION_SECRET"

Run that where NewsMap's `.env` is, and put the output in `vault.env`. Never copy `SESSION_SECRET` itself here.

## GitHub unlock on Linux

On Windows the vault keeps a second copy of its data key wrapped by DPAPI (`vault.key.dpapi`), which only that
Windows account can open. Linux has no DPAPI, so the copy is wrapped (AES-256-GCM) by a separate device key that
lives outside the data folder, `/etc/sphere/vault-device.key`, handed to the service as the systemd credential
`vault-device-key` (`LoadCredential=`). The copy is stored as `vault.key.device`. As on Windows, a copied data folder
alone still needs the passphrase; root on the box can open it (as the Windows account could).

Stronger option: encrypt the key file to this machine (TPM2 if present, else the host key) and use
`LoadCredentialEncrypted=` instead:

    sudo systemd-creds encrypt --name=vault-device-key /etc/sphere/vault-device.key /etc/sphere/vault-device.key.cred
    sudo shred -u /etc/sphere/vault-device.key
    # in the unit (systemctl edit sphere-vault): LoadCredential= (empty) then
    #   LoadCredentialEncrypted=vault-device-key:/etc/sphere/vault-device.key.cred

The DPAPI copy from Windows cannot be opened on Linux and is ignored. After the move, **unlock once with the
passphrase** (the lock screen on vault.spherein.space): that writes `vault.key.device`, and GitHub unlock works from
then on. Without `VAULT_GATE_SECRET` or without a device key the journal says "GitHub unlock is off" and only the
passphrase opens the vault.

## What to carry over from the Windows PC

Stop the Windows engine first (it runs under NewsMap; with the vault locked nothing is open in memory). Then copy
the **whole data folder** (`Infrastructure\data\doujinvault`, which `doujinvault\data` points at) into
`/var/lib/sphere/vault`, and `chown -R sphere-vault:sphere-vault /var/lib/sphere/vault`. It is all ciphertext when
the vault is encrypted:

- `vault.key.json` (data key wrapped by the passphrase), `vault.db.enc` (the index), `store/` (every file),
  `inbox.key.json` + `inbox.enc` (links added while locked). These must come together.
- plain `galleries/`, `videos/`, `images/`, `vault.db*` only if any are still there (a vault not yet encrypted, or
  conversion unfinished).
- Not needed: `tmp/` (emptied on every start), `vault.key.dpapi` (Windows-only, harmless if copied).

Copy with something that keeps the files byte for byte (rsync, tar, robocopy to a disk). Keep the Windows copy until
the Linux vault has been unlocked and browsed. Without the passphrase the data cannot be opened anywhere.

Secrets: the passphrase (only in the owner's head), and `VAULT_GATE_SECRET` (derived as above). Nothing else.

## How peers reach it

- **NewsMap** (vault.spherein.space and `/vault`) talks to `http://127.0.0.1:8765` with Host `127.0.0.1:8765` and
  the `X-DoujinVault` header. The engine accepts only loopback Host names and listens on 127.0.0.1 only, on purpose:
  the addon header is trusted as the owner, so it must never be reachable from the network.
  So NewsMap and the engine must share a loopback: same machine, or (NewsMap on another machine) a tunnel that ends
  on the engine's loopback with the same port on both sides, e.g. `ssh -N -L 127.0.0.1:8765:127.0.0.1:8765 linuxbox`.
- **Nova's monitor** checks `GET /healthz` (`{"ok": true}`, no sign-in, says nothing else) through the same address.
- **Firefox addon**: only works on the machine the engine runs on (it talks to 127.0.0.1:8765). On a headless server
  save links through the site's Add page instead.

## Differences from Windows

| Windows | Linux |
| --- | --- |
| NewsMap starts it, restarts it after Lock (exit 75) | systemd: exit 75 counts as success and is restarted at once (`RestartForceExitStatus=75`) |
| killed by NewsMap | SIGTERM saves the index and stops yt-dlp/ffmpeg, exit 0 |
| `taskkill /T` stops a helper's tree | helpers run in their own process group; Lock kills the group |
| ffmpeg at below-normal priority | ffmpeg at nice 10 |
| idle lock counts keyboard/mouse idle (when not gated) | counts use of the vault only (no desktop) |
| GitHub unlock key copy: DPAPI | device key file / systemd credential |
| `https://vault/` short name | off (`VAULT_ALIAS=`), needs port 80/443 |

Key in memory: while unlocked the data key is in the process's memory. The unit sets `LimitCORE=0`; use encrypted
swap (or none) on the server so it cannot reach the disk.

## Check it

    curl -s -H 'Host: 127.0.0.1:8765' http://127.0.0.1:8765/healthz        # {"ok": true}
    /opt/sphere/vault/venv/bin/python tests/smoke_server.py 8765 --url http://127.0.0.1:8765

Tests (from the repo): `python -m unittest discover -s tests` and `python tests/smoke_server.py <free port>` (a
throwaway vault in a temporary folder: encrypt, Lock, GitHub unlock, passphrase unlock, SIGTERM).
