# DoujinVault

A private, offline archive for galleries, videos and images with a Firefox addon (`extension/`) for saving.
`server/vault.py` is the vault engine (Python 3.13, standard library plus `cryptography`), `server/web/` the library
page. On the owner's PC it runs on 127.0.0.1:8765, spawned and kept alive by NewsMap, which also serves it as
vault.spherein.space. The archive is usually encrypted and locked. Machine-specific facts (paths, tasks, the
unlock flow) are in the owner's private notes (SPHERE.md).

## Checks

- There is no automated test suite. The pre-push hook (`.githooks/pre-push`) byte-compiles every tracked `.py`
  file with Python 3.13 (`$LOCALAPPDATA/Programs/Python/Python313/python.exe`; Python is not on PATH):
  `sh .githooks/pre-push`. Enable once per clone: `git config privacy-guard.localhooks .githooks`.
  `SPHERE_CHECKS=off git push` skips it.
- Trying a change: only on a throwaway vault, with its own data folder, a spare port and no short-name alias:
  `VAULT_DATA=<empty temp folder> VAULT_PORT=<spare port> VAULT_ALIAS= "$LOCALAPPDATA/Programs/Python/Python313/python.exe" server/vault.py`
  Stop it afterwards (kill the process tree) and delete the temp folder.

## Deploy and roll back (pointers only)

- Deploy: commit, then restart the engine the way the notes describe (NewsMap restarts it about 15 s after it
  exits; `npm run restart` in NewsMap restarts it too). A restart locks an encrypted vault until the owner unlocks it.
- Roll back: `git checkout` the previous commit of `server/` and restart the same way.
- `GET /healthz` is the liveness check for Nova's monitor: `{"ok": true, "build": {...}}` only.

## Never

- Never unlock the live vault, enter or ask for its passphrase, or start anything on 8765 or with the live
  `data/` folder. Test only on a throwaway vault as above.
- `/healthz` must never say whether the vault is locked or what it holds, and must not count as use (auto-lock).
- Never edit `server/sphere_kit.py`: it is generated from the gateway repo's `clients/` and checked for drift.
- Encrypted data stays encrypted at rest: no plaintext copies of the index, names or pages on disk or in logs.
- The vault's index is deliberately not in PostgreSQL (it would leak sizes and times and keep old ciphertexts in the
  dumps); don't move it.
- No personal data, machine paths, archive contents or secret locations in the repo (a privacy guard checks every
  commit). `data/` and `tls/` are never committed.

## Bugs and regressions
- Before fixing a bug, write a test that fails because of it, then fix it and watch the test pass. Keep the test.
- For a production incident, reproduce it locally from the live state (a copy of the data, never the live store) before changing code, and call it fixed only when that same reproduction is clean.
