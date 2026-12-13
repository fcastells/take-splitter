# Take Splitter

Open a long practice video, jump from take to take, and export the one you like as an MP4.
It runs on your own computer: nothing is uploaded, and there is no account.

You choose the best take yourself; the app only finds where each one starts and ends.

## Download

Get the zip for your computer from the [releases page](../../releases) and follow `READ ME FIRST.txt` inside.
Python and ffmpeg are included.

| Computer | File ends in |
|---|---|
| Windows | `windows-x64.zip` |
| Mac with Apple silicon (M1 or newer) | `mac-arm64.zip` |
| Mac with an Intel processor | `mac-x64.zip` |

The app is not signed yet, so both systems ask you to confirm the first time you open it.
It opens in its own window, which uses the system's web engine (Edge WebView2 on Windows, WebKit on a Mac).

## Which videos work

- MP4, MKV, MOV, M4V, WEBM or AVI, with both picture and sound (OBS, phone, camera, screen recorder).
- H.264 video with AAC audio opens fastest; other formats are converted on first opening, which takes a few minutes.
- Takes are found from the pauses between them. With a continuous backing track, record your instrument on a
  separate audio track, or mark takes by hand.
- A quiet recording can be turned up on export (**Volume**, or **Auto**).

The exported file is an MP4 (H.264 + AAC).

## Run from the source code

Needs Python 3 and ffmpeg. See [share/README.txt](share/README.txt).

```
python take_splitter.py
```

It opens in your browser. To get the app's own window instead, install pywebview once: `python -m pip install pywebview`.
`--no-window` always uses the browser.

## Develop

```
python -m venv .venv
.venv/Scripts/python -m pip install -r requirements-dev.txt     # Mac: .venv/bin/python
.venv/Scripts/python -m playwright install chromium webkit
.venv/Scripts/python -m pytest
```

Build the app for the computer you are on (the result is in `dist/`):

```
python packaging/fetch_ffmpeg.py
python packaging/build.py
```

To release (one click): on GitHub, Actions > Release > Run workflow, keep branch `main`, type the version
(such as `0.4.0`) and run. Or from a terminal: `gh workflow run release.yml --ref main -f version=0.4.0`.
It checks that `__version__` in `take_splitter.py` says the same version (tick "bump" to have it change the
version on main for you), tests and builds on Windows, then creates the tag `v0.4.0` and publishes the
release with the Windows zip. It takes about as long as a Windows build. Nothing is tagged if a step fails.

The old way still works: set `__version__`, then push a tag such as `v0.4.0`. That makes a draft release
with the Windows zip, to publish by hand.
To add the Mac zips to a release (draft or published): on GitHub, Actions > Test and build > Run workflow,
choose the tag under "Use workflow from", keep "mac", and run. Both Mac zips are added to that release.

## Licence

[GPL-3.0](LICENSE). The downloads include ffmpeg; see [packaging/THIRD-PARTY.txt](packaging/THIRD-PARTY.txt).
