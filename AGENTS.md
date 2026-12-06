# AGENTS.md — CPhotos GPS

Instructions for an AI coding agent (Claude Code, Codex, and others). Use them to install, run, test, build, and adapt CPhotos GPS on a new Mac or PC.

Answer the user in the user's language. Keep sentences short.

## 0. Safety rules (read first)

1. Never write GPS to the user's real photos without the user's explicit OK on named files or folders. GPS writes cannot be undone.
2. Never sync to Immich without the user's explicit OK on the named files. A sync changes data on the user's server.
3. Never print, log, or commit a key. This covers Google keys and Immich keys. Keys live in the OS credential store (macOS Keychain, Windows Credential Manager).
4. Tests use only synthetic fixtures made in code. Never point tests at real photos.
5. Always run the app with a temporary `--data-dir` while you test. Never use the user's real data directory for tests.
6. Do not commit photos, SQLite files, thumbnails, `.env` files, or `data/config*.json` (only the `*.example.*` files are tracked).
7. Do not run `git commit` or `git push` unless the user asks.

## 1. Detect the environment

Check each item and report what you find.

| Item | How to check | Need |
|---|---|---|
| OS and CPU | `uname -sm` (Mac, Linux). `echo %PROCESSOR_ARCHITECTURE%` (Windows) | Mac or Windows. Packages: Apple Silicon Mac, Windows x64 |
| Python | `python3 --version` | 3.10 or newer. 3.12 is recommended (CI uses 3.12) |
| Node.js | `node --version` | Only for the `tests/*.cjs` checks. CI uses 22 |
| ExifTool | `exiftool -ver` | Required to run. See section 3 |
| ffmpeg | `ffmpeg -version` | Optional. Used for video thumbnails |
| WebView2 | Windows only. Check Edge or the "WebView2 Runtime" entry in Installed apps | Needed for the desktop window. Without it, use browser mode |

Linux has no desktop package. Browser mode on Linux is untested.

## 2. Set up

```sh
python3 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
python -m pip install -e '.[desktop,build]'
```

- `desktop` adds pywebview (the native window).
- `build` adds PyInstaller (only needed to build the app).
- For tests alone, `python -m pip install -e .` is enough.
- On Windows PowerShell, use double quotes: `python -m pip install -e ".[desktop,build]"`.

## 3. ExifTool

ExifTool is the tool that reads and writes the photo metadata. `cphotos_gps/exiftool.py` looks for it in this order:

1. The `--exiftool` flag (or the configured path).
2. The copy bundled in a frozen (packaged) app. This step applies only to the packaged app.
3. The `CPHOTOS_EXIFTOOL` environment variable.
4. `exiftool` on `PATH`.
5. `exiftool/exiftool` in the folder that contains the repository folder.

How to get ExifTool:

- macOS or Windows: run `python tools/prepare_exiftool.py`. It downloads a pinned version, checks the SHA-256, and unpacks it to `build/exiftool/`. It needs `curl`. Then set `CPHOTOS_EXIFTOOL`:
  - Mac: `export CPHOTOS_EXIFTOOL="$PWD/build/exiftool/exiftool"`
  - Windows (PowerShell): `$env:CPHOTOS_EXIFTOOL = "$PWD\build\exiftool\exiftool.exe"`
- Linux: use the package manager. Debian or Ubuntu: `sudo apt-get install libimage-exiftool-perl`.
- Mac with Homebrew: `brew install exiftool` also works.

## 4. Run

Desktop window (needs the `desktop` extra; on Windows needs WebView2):

```sh
python -m cphotos_gps.workbench.server --desktop --port 0 --data-dir /tmp/cphotos-test
```

Browser mode (a diagnostic mode; it works without pywebview):

```sh
python -m cphotos_gps.workbench.server --port 8879 --no-browser --data-dir /tmp/cphotos-test
```

Flags (from `cphotos_gps/workbench/server.py`):

- `--data-dir PATH`: the data folder. Default per OS:
  - macOS: `~/Library/Application Support/CPhotos GPS`
  - Windows: `%LOCALAPPDATA%\CPhotos GPS`
  - Other: `$XDG_DATA_HOME/cphotos-gps`, or `~/.local/share/cphotos-gps`
- `--port N`: default 8879. `0` picks a free port.
- `--exiftool PATH`: the ExifTool path.
- `--no-browser`: do not open a browser tab.
- `--desktop`: use the native window.

The server prints its address. It binds only to `127.0.0.1`. Only one instance can use a data folder at a time (it uses a lock file). On Windows, use a temp folder such as `$env:TEMP\cphotos-test` for `--data-dir`.

## 5. Test

Python tests (synthetic JPEGs only; they need ExifTool):

```sh
python -m unittest discover -s tests -v
```

JavaScript checks. Run every file in `tests/`:

```sh
for f in tests/*.cjs; do node "$f" || break; done
```

CI runs every `tests/*.cjs` file (7 at this writing). List the folder to see the current set.

All tests must pass before you build. If a test fails for a missing ExifTool, fix section 3 first.

## 6. Build

You cannot cross-build. Build the Mac app on a Mac and the Windows app on Windows. Build from a clean checkout that matches the code you tested.

```sh
python tools/prepare_exiftool.py                         # ExifTool into build/exiftool
python tools/build_desktop.py --exiftool-dir build/exiftool
python tools/check_frozen_desktop.py                     # MUST pass
python tools/package_desktop.py                          # ZIP into dist/downloads/
```

- `build_desktop.py` runs PyInstaller. It produces `dist/CPhotos GPS.app` (Mac) or `dist/CPhotos GPS/CPhotos GPS.exe` (Windows). On Mac it also signs the app with an ad-hoc signature.
- `check_frozen_desktop.py` starts the real packaged app with `--smoke-test` and writes `build/desktop-smoke.json`. Never publish a ZIP if this step fails.
- `package_desktop.py` writes the ZIP files. Names: `CPhotos-GPS-v<ver>-Mac.zip` (Apple Silicon), `CPhotos-GPS-v<ver>-Mac-Intel.zip` (only when built on an Intel Mac), `CPhotos-GPS-v<ver>-PC.zip`. Each ZIP holds `LICENSE.txt` and `INSTALL.md` at its top level, next to the app. `package_desktop.py` also writes a `.sha256` file per ZIP. The CI release job writes `SHA256SUMS.txt`.
- The apps are not signed and not notarized. Do not claim they are.

### Intel Mac notes

- `tools/prepare_exiftool.py` and `tools/package_desktop.py` accept `arm64` and `x86_64` Macs. Any other Mac CPU stops `package_desktop.py` with an error.
- Build on the Intel Mac itself. Use the python.org or Homebrew Python for Intel.
- The result is `CPhotos-GPS-v<ver>-Mac-Intel.zip`.
- This path has less testing than Apple Silicon. Run the full test suite and `check_frozen_desktop.py`.

### Windows notes

- Windows 10/11 x64 only. Windows on ARM and 32-bit are not supported.
- If WebView2 is missing, the app shows a message box with the download link. On OK, it opens the UI in the default browser. A second message box keeps the local server running until the user clicks OK. See `cphotos_gps/workbench/desktop.py`.
- `tools/prepare_exiftool.py` supports Windows x64 only.
- Paths longer than 260 characters may fail.

## 7. Adapt to the user's setup

Ask the user before you change anything. Typical items:

- **Photo folders.** The user adds them in the app ("加入資料夾"). Folders can be on a local disk, an external disk, a network share, or a drive root such as `E:\`. `/` and the Windows system drive cannot be a source. The recycle bin and system index folders are skipped. An unreadable folder not on the skip list (for example `WindowsApps`) stops the scan of a whole-drive source. Advise the user to add a photo folder instead.
- **Google place search key.** Optional. The user pastes it in the app under Settings. The default search is OpenStreetMap. The app keeps a local usage counter; the default cap is 9,000 requests a month.
- **Immich.** Optional. The user enters the server URL and an API key (`asset.read`, `asset.update`, `user.read`). The user maps each photo folder to its full path inside Immich. Immich 3.2 or newer is needed. Run "preview" first. Run "sync" only after the user approves the named files.
- **ffmpeg.** Optional. Install it, or put it next to the app. `cphotos_gps/thumbnails.py` looks next to the frozen app, then on `PATH`, then in `/opt/homebrew/bin` and `/usr/local/bin`.
- **UI wording.** The UI text follows the OS (Finder or 檔案總管, 鑰匙圈 or Windows 認證管理員, ⌘ or Ctrl). The mapping is in `cphotos_gps/workbench/static/platform.js`. Keep that behavior if you edit the UI.

### Do not change

Do not weaken the write path in `cphotos_gps/workbench/writer.py`. Keep all of these:

- The single transaction that records the intent before any file change.
- The pre-write checks: file size, mtime, SHA-256.
- The backup before the write.
- The verification after the write (GPS read back and `ImageDataHash` compare).
- The rollback or stop on any failure.
- The rule that original photo paths are never unlinked.

Also keep: loopback-only binding, the same-origin and token checks on requests, and "keys never go to the page or logs".

Known limits you should not hide from the user: GPS is written only to JPEG. HEVC `.MOV` may not play in the built-in Windows player.

## 8. Project map

| Path | What it is |
|---|---|
| `cphotos_gps/workbench/` | The current desktop app: server, store, writer, scanning, Immich sync, geocoding, static web UI |
| `cphotos_gps/exiftool.py` | ExifTool lookup and the persistent ExifTool session |
| `cphotos_gps/` (top level: `server.py`, `cli.py`, `db.py`, ...), `deploy/`, `Dockerfile`, `docker-compose.nas.yml` | The legacy NAS service. See `docs/NAS-LEGACY.md`. Do not extend it for the desktop app |
| `tools/` | Build, packaging, and one-off helper scripts |
| `tests/` | Python `unittest` files and JavaScript `.cjs` checks |
| `docs/INSTALL.md` | User install guide (Traditional Chinese) |
| `docs/WORKBENCH.md` | Technical notes on the desktop app |
| `docs/redesign/`, `design-system/` | Design prototypes. They are not the app |
| `.github/workflows/` | CI: `test.yml` runs tests; `desktop.yml` builds Mac and PC |
| `CHANGELOG.md` | Release notes |

Code style: keep the existing style of the file you edit. Add a test for each behavior change. Use synthetic fixtures.

## 9. Release checklist

1. Make sure all tests pass on the target OS.
2. Bump `__version__` in `cphotos_gps/__init__.py`.
3. Add an entry at the top of `CHANGELOG.md`.
4. Commit (only when the user asks).
5. Push a tag named `vX.Y.Z`, for example `git tag -a v0.13.1 -m "v0.13.1"` then `git push origin v0.13.1`.
6. `desktop.yml` runs on `v*` tags. It builds Mac and PC, then its release job creates a GitHub pre-release. The release holds the ZIP files and `SHA256SUMS.txt`.
7. Check the release page. Check the checksums. Intel Mac ZIPs are built by hand on an Intel Mac and are not part of CI.
