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

## Run from the source code

Needs Python 3 and ffmpeg. See [share/README.txt](share/README.txt).

```
python take_splitter.py
```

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

To release: set `__version__` in `take_splitter.py`, then push a tag such as `v0.2.0`.
The pipeline tests, builds all three zips and creates a draft release to publish by hand.

## Licence

[GPL-3.0](LICENSE). The downloads include ffmpeg; see [packaging/THIRD-PARTY.txt](packaging/THIRD-PARTY.txt).
