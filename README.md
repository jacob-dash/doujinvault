# DoujinVault

A private, offline archive for doujinshi and videos that runs entirely on your own PC.
Save galleries and videos with one click from a Firefox addon, then browse, search and read
them in a fast local library: no account, no cloud, nothing leaves your machine.

- **Firefox addon** for one-click saving (also works in Firefox-based browsers such as Mullvad Browser and LibreWolf)
- **Local library** with search, tags, artists, characters, parodies, groups, favorites and a reader
- **Videos** from YouTube, xvideos and anything else [yt-dlp](https://github.com/yt-dlp/yt-dlp) supports
- **Images**: drop, paste or upload pictures (or a whole folder) and tag them booru-style
- **Optional encryption at rest** (AES-256-GCM) with a passphrase lock screen and auto-lock
- **Zip import** for galleries you already have on disk
- **Page translation** for galleries in other languages: hover a speech bubble to read it in English, done by a
  model on your own PC
- **No dependencies on the server side** beyond the Python standard library and `cryptography`

## Contents

```
start.bat              start the server  ->  http://127.0.0.1:8765/
server/vault.py        the server (Python standard library + cryptography)
server/web/            library UI
extension/             Firefox addon source
dist/doujinvault.xpi   packaged addon (rebuild with build-xpi.ps1)
data/                  YOUR ARCHIVE - created on first run; back this folder up
```

## Requirements

- Windows with Python 3.11 or newer
- `python -m pip install cryptography`
- For videos: `python -m pip install -U "yt-dlp[default]"` and [ffmpeg](https://ffmpeg.org/) on your `PATH`
- Firefox 115 or newer (or a browser built on it)

## Getting started

1. Double-click `start.bat` and leave the window open (minimised is fine).
2. Open <http://127.0.0.1:8765/>. Your library lives in the `data/` folder next to the script.
3. Install the addon (below) to save from your browser, or paste links on the library's **Add** page.

## Installing the Firefox addon

The addon is not published on addons.mozilla.org, so it is installed from the file in `dist/`.

**Firefox Developer Edition, Nightly, ESR, Mullvad Browser, LibreWolf** (permanent install):

1. Open `about:config` and set `xpinstall.signatures.required` to `false`.
2. Open `about:addons` -> gear icon -> **Install Add-on From File...** -> choose `dist\doujinvault.xpi`.
3. When asked, tick **Allow this extension to run in Private Windows**. This is required in browsers
   that are always private, such as Mullvad Browser, and optional otherwise. It can be changed later under
   `about:addons` -> DoujinVault -> **Run in Private Windows**.

**Regular Firefox (release)** only installs signed addons, so load it as a temporary addon:
`about:debugging` -> **This Firefox** -> **Load Temporary Add-on...** -> choose `extension\manifest.json`.
It stays until the browser closes. For a permanent install in release Firefox, sign the addon yourself
as an unlisted extension with [`web-ext sign`](https://extensionworkshop.com/documentation/develop/web-ext-command-reference/#web-ext-sign).

After changing anything in `extension/`, run `build-xpi.ps1` to rebuild `dist\doujinvault.xpi`.

## Using it

- **Gallery sites**: a `Save to Vault` button appears on supported gallery pages, and a small save button
  appears on thumbnails when you hover them. Green means it is already in your vault; click it to open the local copy.
- **YouTube / xvideos**: a `Save to Vault` button floats in the bottom-right corner of video pages.
- **Anything else**: right-click a link or page -> **Save to DoujinVault**, or paste links / gallery IDs
  on the library's **Add** page (works without the addon).
- **Images**: drag pictures onto the Images page, paste one, or use Upload / Folder (64 MB per file; Pillow
  makes the thumbnails). Tags are single words (`long_hair`, `artist:name`); search with `tag`, `-tag`, `pre*`,
  `untagged` and `fav`. **Select** tags or deletes many at once. Duplicates are recognised and only get the new tags.
- **Library**: search with `artist:name`, `tag:"full color"`, `-excluded` or a gallery number; browse
  Tags / Artists / Characters / Parodies / Groups; mark Favorites; read with a click or the arrow keys.

## Configuration

| Variable | Default | What it does |
| --- | --- | --- |
| `VAULT_DATA` | `data` | Where the archive is stored |
| `VAULT_PORT` | `8765` | Server port (also change `BASE` in `extension/background.js`) |
| `VAULT_VIDEO_SITES` | YouTube, xvideos | Extra sites videos may be saved from, e.g. `vimeo.com` |
| `VAULT_IDLE_LOCK_MINUTES` | `60` | Auto-lock time for an encrypted vault, `0` turns it off |
| `VAULT_ALIAS` | `vault` | Short address name (see below), empty turns it off |
| `VAULT_OCR_MODEL` | first in `ocr/models` | Which translation model to use, by file name |
| `VAULT_OCR_URL` | (none) | Use this OpenAI-compatible server with a vision model instead of starting one |

Set them before starting, e.g. `set VAULT_PORT=9000` in the same window, then `start.bat`.

Videos are saved as MP4 up to 1080p; change the `-S` line in `archive_video` in `server/vault.py` for a different quality.

## Translating pages

Galleries tagged with a language other than English get a translate button in the reader (or press **T**). It
cycles through three modes: **on hover** (dashed boxes mark the text; hover or tap one to see its translation and
the original), **shown** (every translation drawn over its bubble) and **off**. Any other gallery can be turned on
with the same button.

Everything happens on your PC: a comic text detector
([comic-text-detector](https://github.com/dmMaze/comic-text-detector), run with onnxruntime on the processor) finds
the text blocks on a page, a vision model ([Qwen3-VL](https://huggingface.co/Qwen/Qwen3-VL-4B-Instruct-GGUF) in
[llama.cpp](https://github.com/ggml-org/llama.cpp)'s `llama-server`) reads each one, then translates the page's
blocks together so each one is read in context. No page or text leaves the machine, and the
results are stored like pages (encrypted in an encrypted vault).

- **Set up**: `powershell -ExecutionPolicy Bypass -File get-ocr-model.ps1` downloads llama.cpp, the model and the
  detector into `ocr/` (about 3.7 GB) and installs `onnxruntime` and `numpy` for Python. `-Size 8B` gets the larger model (about 6.4 GB): better reading and English, needs more
  graphics memory. `-Cpu` gets the build for PCs without an NVIDIA card (slow).
- **As you read**: the page you open and the next four are done first, a few seconds each on a graphics card.
- **Everything else**: while the vault is unlocked, every foreign-language page is worked through in the background,
  newest galleries first, including ones saved later. Each page is read once and kept. **Translate pages** on the
  Add page shows the progress and turns this off.
- The model and the detector are loaded when a page needs reading and let go three minutes after the last one, so
  they use no memory the rest of the time.

## Reading layouts

The reader picks a layout for the screen and the pages: two pages side by side where both fit, one page on phones and
TVs, full width on a phone held sideways, and a long strip for webtoon-style pages. The layout button (or **L**) chooses
one yourself; the choice is kept per device. **Right to left** sets which side the first of two pages is on.
Swipe, tap, click or use the arrow keys to turn pages; **F** is fullscreen. Single pictures on the Images page can be
swiped too.

## Shrinking videos

Videos are saved as H.264. **Shrink videos** on the **Add** page re-encodes them as HEVC (H.265), about a third
smaller, one at a time in the background. It uses the graphics card's encoder when there is one (NVIDIA NVENC) and
the CPU otherwise, and needs ffmpeg.

- **It cannot be undone and loses a little quality.** Each original is replaced once its smaller copy has the same
  picture size, sound tracks and length, plays from start to end without an error, and is at least 15% smaller.
  A video that fails any of that is kept as it is.
- It runs only while the vault is unlocked and carries on by itself at the next unlock. Turning it off, or **Lock**,
  stops the video in progress and leaves its original untouched.
- A video that is being watched is left alone until it has not been played for ten minutes.
- While on, newly saved videos are shrunk too.
- HEVC plays in Firefox 134 or newer on Windows, Safari, and most TVs and phones. Turning it on warns you when
  the browser you are using cannot play it.
- Like a download, the work is done on unencrypted copies in `data/tmp` (emptied on every start).

The size and quality trade-off is `SHRINK_RATE` in `server/vault.py`.

## Privacy and security

- The server listens on `127.0.0.1` only. Nothing on your network or the internet can reach it,
  whatever ports your router or firewall has open.
- Only the vault's own pages and the addon may use it. Requests started by any other website
  (or another local web app) are refused, so a site cannot add downloads, delete things, embed
  the vault, or check which galleries you have saved.
- The vault's pages are served with a content-security policy that blocks loading anything from outside the vault.
- Downloads are made by the server, not the browser, so they use your system's normal connection
  (and go through a VPN only if a system-wide VPN is connected).
- Video links are accepted only from allowed sites (see `VAULT_VIDEO_SITES`).
- What the download sites send back is treated as untrusted: file names must be plain names (so nothing can be
  written outside the vault), and numbers must be numbers before they reach the page.
- yt-dlp runs YouTube's player script in Node or Deno with their sandbox switched on (no file or process access).
- Error messages shown in the browser are kept short; the details go to the server's console.
- The vault trusts the local addon, and so any program running under your Windows account. Encryption protects
  the vault while it is locked or the PC is off, not from malware running while it is unlocked.

## Encryption

On the **Add** page, **Encrypt vault** asks for a passphrase. From then on every page, video and the index
are stored encrypted (AES-256-GCM, key derived from the passphrase with scrypt; even folder and file names are hidden).
Existing files are converted in the background and the vault stays usable meanwhile.

- The vault decrypts in memory only. Each time it starts it shows a lock screen until the passphrase is entered.
- **Lock** in the menu locks immediately: it saves, stops downloads and restarts the vault locked.
- An unlocked vault locks itself after an hour with no keyboard or mouse input anywhere in Windows
  (a long video watched hands-off counts as away). See `VAULT_IDLE_LOCK_MINUTES`.
- The passphrase can be changed on the **Add** page.
- Each file has its own key and is bound to its place in the vault, so files can't be swapped or moved around
  on disk without the vault noticing.
- While encrypted, the tab title stays "DoujinVault" (so titles stay out of browser history) and recent searches
  are kept in memory only. Page addresses with gallery numbers still enter browser history; a browser that
  clears history on exit (Mullvad, private windows) avoids that.
- Links saved while the vault is locked are sealed to a public key and queued at the next unlock. If that key
  was swapped on disk while locked, the vault says so at unlock and makes a new one.

> **There is no recovery.** Without the passphrase the data cannot be opened.

Limits: a video is unencrypted on disk while yt-dlp downloads it (in `data/tmp`, emptied on every start), and
unencrypted copies removed during conversion may linger in free disk space until overwritten (`cipher /w:C:\`
wipes it). The key can also reach Windows' page file or hibernation file while unlocked. Someone able to write
to the disk could put back an older copy of the encrypted index (undoing recent changes) without it being
noticed. The import tools below work on an unencrypted vault only.

## Short address (optional)

The library can also answer at `https://vault/` (`http://vault/` redirects there). Run once:

    powershell -ExecutionPolicy Bypass -File setup-vault-name.ps1

This adds `127.0.0.2 vault` to `C:\Windows\System32\drivers\etc\hosts` and creates a certificate in `tls/`
(needs openssl, included with Git for Windows). Then import `tls/vault-ca.crt` in Firefox once:
**Settings > Privacy & Security > Certificates > View Certificates > Authorities > Import**, and tick
**Trust this CA to identify websites**.

The certificate authority can only vouch for the name `vault`, and its signing key is deleted right after use,
so it cannot be used to impersonate any other site. Delete the `tls` folder to go back to plain HTTP.
`127.0.0.1:8765` always stays plain HTTP; the addon uses it and it never leaves your PC.

## Moving to a new PC

Copy the whole folder (including `data` and `tls`) and run `setup-vault-name.ps1` once. It adds the hosts entry,
creates the certificate if `tls` did not come along, and tells you the one browser step that is left.
An encrypted vault moves the same way and opens with the same passphrase.

## Importing zipped galleries

    python server/import_zips.py "C:\path\to\folder-of-zips"

Each zip becomes one gallery (title from the file name, pages in numeric order). Duplicate zips are imported once,
running it again skips what is already there, and `--remove` takes every imported gallery back out.
Imported galleries have no source page, so they show no number and no **Original** button.

### Adding tags to imported galleries

    python server/match_nhentai.py

Looks up each imported gallery by title and accepts a match only when the page count is the same and the first
page is the same picture. Matched galleries get their gallery number, titles, upload date, tags and **Original**
button. `--dry-run` only reports; `--retry` tries again the ones that found nothing.
