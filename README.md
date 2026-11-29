# DoujinVault

A local, offline archive for doujinshi (nhentai) and videos (YouTube, xvideos, anything yt-dlp
supports), with an nhentai-style library UI and a Mullvad Browser / Firefox addon for one-click saving.

```
start.bat            start the server  ->  http://127.0.0.1:8765/
server/vault.py      the server (Python standard library only)
server/web/          library UI
extension/           browser addon source
dist/doujinvault.xpi packaged addon (rebuild with build-xpi.ps1)
data/                YOUR ARCHIVE - created on first run; back this folder up
```

## Run

Double-click `start.bat` and leave the window open. The library is at <http://127.0.0.1:8765/>.
Requirements: Python 3.11+ with `python -m pip install cryptography`, and for videos `python -m pip install -U "yt-dlp[default]"` plus ffmpeg.

## Install the addon in Mullvad Browser

The addon is unsigned, so once:

1. Open `about:config`, set `xpinstall.signatures.required` to `false`.
2. Open `about:addons` -> gear icon -> **Install Add-on From File...** -> pick `dist\doujinvault.xpi`.
3. In the install prompt tick **Allow this extension to run in Private Windows** (Mullvad Browser is
   always private, the addon does nothing without it). You can also set it later under
   `about:addons` -> DoujinVault -> Run in Private Windows -> Allow.

To try it without changing the setting: `about:debugging` -> This Mullvad Browser -> Load Temporary
Add-on -> `extension\manifest.json` (removed again when the browser closes).

## Use

- **nhentai**: a `Save to Vault` button appears next to Favorite/Download on gallery pages, and a small
  save button on every thumbnail when you hover it. Green = already in your vault (click to open the local copy).
- **YouTube / xvideos**: a `Save to Vault` button floats in the bottom-right corner of video pages.
- **Anything else**: right-click a link or page -> *Save to DoujinVault*, or paste links / gallery IDs
  on the library's **Add** page (works without the addon).
- Library: search like nhentai (`artist:name`, `tag:"full color"`, `-excluded`, or a gallery number),
  browse Tags / Artists / Characters / Parodies / Groups, mark Favorites, read with click or arrow keys.

## Notes

- Downloads are made by the server, not the browser, so they use your normal system connection
  (they go through Mullvad VPN only if the VPN app is connected).
- Gallery data comes from nhentai's official API (`/api/v2`), no account needed.
- Videos are stored as MP4, up to 1080p. Change the `-S` line in `archive_video` for other quality.
- `VAULT_DATA` and `VAULT_PORT` environment variables move the archive folder / port. If you change
  the port, also change `BASE` in `extension/background.js`.

## Security

- An encrypted vault locks itself after an hour away from the PC: no keyboard or mouse input
  anywhere in Windows (a long video watched hands-off counts as away). Set
  `VAULT_IDLE_LOCK_MINUTES` to change the time, or `0` to turn it off.
- The server listens on `127.0.0.1` only. Nothing on your network or the internet can reach it,
  whatever ports your router or firewall has open.
- Only the vault's own pages and the addon may use it. Requests started by any other website
  (or another local web app) are refused, so a site cannot add downloads, delete things, embed
  the vault, or test which galleries you have saved.
- Video links are only accepted from YouTube and xvideos. To allow another site, set
  `VAULT_VIDEO_SITES` before starting, e.g. `set VAULT_VIDEO_SITES=vimeo.com`.
- The vault's pages are served with a content-security policy that stops them loading anything
  from outside the vault.

## Short address

The library also answers at `https://vault/` (`http://vault/` redirects there). This needs the line `127.0.0.2 vault` in
`C:\Windows\System32\drivers\etc\hosts`. The name still points at this machine only.
Set `VAULT_ALIAS` to change the name, or to an empty value to turn it off.

HTTPS uses the certificate in `tls/` (`cert.pem`, `key.pem`). For the browser to accept it, import `tls/vault-ca.crt`
once: Settings > Privacy & Security > Certificates > View Certificates > Authorities > Import, and tick
"Trust this CA to identify websites". That authority can only vouch for the name `vault`, and its signing key was
deleted after use, so it cannot be used to impersonate any other site. Delete the `tls` folder to go back to plain HTTP.
`localhost:8765` stays plain HTTP: the addon uses it, and it never leaves this machine.

## Moving to a new PC

Copy this whole folder (including `data` and `tls`), then run once:

    powershell -ExecutionPolicy Bypass -File setup-vault-name.ps1

It adds the `vault` name to the hosts file and creates the certificate if `tls` did not come along, then tells
you the one browser step that is left. An encrypted vault moves the same way and opens with the same
passphrase.

## Encryption

On the Add page, **Encrypt vault** asks for a passphrase. After that, every page, video and the index are stored
encrypted (AES-256-GCM, key from the passphrase via scrypt; even folder and file names are hidden). Files that
were already there are converted in the background, and the vault stays usable meanwhile.

While the vault runs it decrypts in memory only. Each time it starts (after a reboot)
it shows a lock screen until the passphrase is entered. **Lock** in the menu does the same at once: it saves,
stops the downloads and restarts the vault locked. The passphrase can be changed on the Add page.
**There is no recovery: without the passphrase the data cannot be opened.**

Limits: a video is plain on disk while yt-dlp downloads it (in `data/tmp`, emptied on every start), and the plain
copies removed during encryption may linger in free disk space until it is overwritten (`cipher /w:C:\`
wipes it). The two import tools below only work on an unencrypted vault.

## Importing zipped galleries

    python server/import_zips.py "C:\path\to\folder-of-zips"

One zip becomes one gallery (title from the file name, pages in numeric order). Repeated zips are imported once,
running it again skips what is already in, and `--remove` takes every imported gallery back out. Imported
galleries have no nhentai page, so they show no number and no "Original" button.

### Tags for imported galleries

    python server/match_nhentai.py

Searches nhentai for each imported gallery's title and accepts a result only when the page count matches and the
first page is the same picture. A matched gallery gets its real number, titles, upload date, tags and "Original"
button. `--dry-run` only reports; `--retry` tries again the ones that found nothing.
