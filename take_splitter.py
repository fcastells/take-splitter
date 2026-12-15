#!/usr/bin/env python3
"""Take Splitter: open a long practice recording, see the takes as markers on a
timeline, jump from take to take, and export the chosen take as an MP4.

Local only: nothing is uploaded, no account, no internet needed.
Needs Python 3 and ffmpeg/ffprobe (on PATH, or in a "bin" folder next to this file).
Optional: pywebview (pip install pywebview) shows the app in its own window; without it, it opens in the browser.
Run:  python take_splitter.py [optional video file]      (Mac: python3 take_splitter.py)
The page is served at http://127.0.0.1:8765. Press "? Help" in the page for instructions.
Works on Windows, macOS and Linux.
"""
import argparse
import array
import atexit
import hashlib
import json
import math
import os
import re
import shutil
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import uuid
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs, unquote

__version__ = "0.4.1"
APP_ID = "TakeSplitter"
PORT_TRIES = 10  # if the usual port is taken by another program, try the next ones
HOME = Path.home()
IS_WIN = os.name == "nt"
IS_MAC = sys.platform == "darwin"
SCRIPT_DIR = Path(__file__).resolve().parent
FROZEN = bool(getattr(sys, "frozen", False))  # True in the packaged app
BUNDLE_DIR = Path(getattr(sys, "_MEIPASS", SCRIPT_DIR))
QUIT = threading.Event()
if IS_WIN:
    CACHE_ROOT = Path(os.environ.get("LOCALAPPDATA", HOME / "AppData" / "Local")) / "TakeSplitter"
elif IS_MAC:
    CACHE_ROOT = HOME / "Library" / "Caches" / "TakeSplitter"
else:
    CACHE_ROOT = Path(os.environ.get("XDG_CACHE_HOME", HOME / ".cache")) / "TakeSplitter"
EXTS = {".mkv", ".mp4", ".mov", ".webm", ".avi", ".m4v"}
SKIP_DIR_EXT = {".photoslibrary", ".imovielibrary", ".fcpbundle", ".app"}
ENV_STEP = 0.1  # seconds per envelope point
CACHE_DAYS = 14
LIST_DEPTH = 3  # how many folder levels below the recordings folder are listed

JOBS = {}  # video path -> {"status": "working|ready|error", "msg": str}
JOBS_LOCK = threading.Lock()
PORT = 8765
EXPORTS = {}  # export job id -> progress dict
SETTINGS = {}  # {"video_dir": str, "out_dir": str}, saved in CACHE_ROOT/settings.json
OUT_OVERRIDE = None  # set by --out
WINDOW = None  # the app window (pywebview) while it is open
WINDOW_KIND = "starting"  # then "native" (own window), "control" (small window + browser) or "none" (browser)
PAGE_LOADS = 0  # how many times the page was served (lets the tests see that the window shows it)
VIDEO_TYPES = ("Video files (" + ";".join("*" + e for e in sorted(EXTS)) + ")", "All files (*.*)")


def load_settings():
    try:
        SETTINGS.update(json.loads((CACHE_ROOT / "settings.json").read_text()))
    except (OSError, ValueError):
        pass


def save_settings():
    CACHE_ROOT.mkdir(parents=True, exist_ok=True)
    (CACHE_ROOT / "settings.json").write_text(json.dumps(SETTINGS))


def default_video_dir() -> Path:
    for name in ("Movies" if IS_MAC else "Videos", "Videos", "Movies"):
        if (HOME / name).is_dir():
            return HOME / name
    return HOME


def video_dir() -> Path:
    p = SETTINGS.get("video_dir")
    return Path(p) if p else default_video_dir()


def out_dir() -> Path:
    if OUT_OVERRIDE:
        return OUT_OVERRIDE
    p = SETTINGS.get("out_dir")
    return Path(p) if p else video_dir() / "Takes"


def clean_path(s: str) -> str:
    return os.path.expanduser(str(s).strip().strip('"').strip("'"))


def native_dialog(kind: str):
    """Open the system's folder/file chooser. Returns a path, or None if cancelled."""
    if IS_MAC:
        what = "folder" if kind == "folder" else "file"
        r = subprocess.run(["osascript", "-e", "tell me to activate",
                            "-e", f'POSIX path of (choose {what} with prompt "Take Splitter: choose a {what}")'],
                           capture_output=True, text=True)
        return r.stdout.strip() or None
    if IS_WIN:
        if kind == "folder":
            body = "$d=New-Object System.Windows.Forms.FolderBrowserDialog;$d.Description='Choose a folder'"
            res = "$d.SelectedPath"
        else:
            body = ("$d=New-Object System.Windows.Forms.OpenFileDialog;"
                    "$d.Filter='Video files|*.mkv;*.mp4;*.mov;*.webm;*.avi;*.m4v|All files|*.*'")
            res = "$d.FileName"
        ps = ("Add-Type -AssemblyName System.Windows.Forms;"
              "$f=New-Object System.Windows.Forms.Form -Property @{TopMost=$true};" + body + ";"
              "if($d.ShowDialog($f) -eq 'OK'){[Console]::Out.Write(" + res + ")}")
        r = run(["powershell", "-NoProfile", "-STA", "-Command", ps], capture_output=True, text=True)
        return r.stdout.strip() or None
    if shutil.which("zenity"):
        cmd = ["zenity", "--file-selection"] + (["--directory"] if kind == "folder" else [])
        r = subprocess.run(cmd, capture_output=True, text=True)
        return r.stdout.strip() or None
    raise RuntimeError("No file chooser available here: type or paste the path instead.")


def window_dialog(window, kind: str):
    """The folder/file chooser of the app window. Returns a path, or None if cancelled."""
    import webview

    start = str(video_dir()) if video_dir().is_dir() else ""
    if kind == "folder":
        r = window.create_file_dialog(webview.FileDialog.FOLDER, directory=start)
    else:
        r = window.create_file_dialog(webview.FileDialog.OPEN, directory=start, file_types=VIDEO_TYPES)
    if not r:
        return None
    return str(r if isinstance(r, str) else r[0])


def creation_flags():
    return subprocess.CREATE_NO_WINDOW if IS_WIN else 0


def run(cmd, **kw):
    kw.setdefault("stdin", subprocess.DEVNULL)
    return subprocess.run(cmd, creationflags=creation_flags(), **kw)


def cache_dir(video: Path) -> Path:
    st = video.stat()
    key = hashlib.sha1(f"{video.resolve()}|{st.st_size}|{int(st.st_mtime)}".encode()).hexdigest()[:16]
    d = CACHE_ROOT / key
    d.mkdir(parents=True, exist_ok=True)
    return d


def purge_old_cache():
    if not CACHE_ROOT.exists():
        return
    cutoff = time.time() - CACHE_DAYS * 86400
    for d in CACHE_ROOT.iterdir():
        try:
            if d.is_dir() and d.stat().st_mtime < cutoff:
                shutil.rmtree(d, ignore_errors=True)
        except OSError:
            pass


def probe_duration(video: Path) -> float:
    r = run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(video)],
            capture_output=True, text=True)
    return float(r.stdout.strip())


def count_audio_tracks(video: Path) -> int:
    r = run(["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries", "stream=index", "-of", "csv=p=0",
             str(video)], capture_output=True, text=True)
    return max(1, len([x for x in r.stdout.split() if x.strip()]))


def get_env(video: Path, d: Path, track: int):
    """Loudness (dB, one value per ENV_STEP seconds) of audio track number `track` (1-based)."""
    f = d / f"env_a{track}.json"
    if f.exists():
        return json.loads(f.read_text())
    p = subprocess.Popen(
        ["ffmpeg", "-v", "error", "-i", str(video), "-map", f"0:a:{track - 1}", "-ac", "1", "-ar", "8000",
         "-f", "s16le", "-"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, creationflags=creation_flags())
    win = int(8000 * ENV_STEP)
    env = []
    while True:
        chunk = p.stdout.read(win * 2)
        if len(chunk) < win * 2:
            break
        a = array.array("h")
        a.frombytes(chunk)
        ss = sum(x * x for x in a) / win
        env.append(round(10 * math.log10(ss + 1) - 90.3, 1))
    p.wait()
    f.write_text(json.dumps(env))
    return env


def default_track(n: int) -> int:
    # The page remembers the track you picked and sends it; without that, use track 1.
    return 1


# "twoloop": the default AAC coder of newer ffmpeg can hang where pure digital silence turns into sound
# (for example a noise gate) at higher bitrates.
AAC = ["-c:a", "aac", "-aac_coder", "twoloop"]


def first_stream(video: Path, kind: str) -> dict:
    r = run(["ffprobe", "-v", "error", "-select_streams", f"{kind}:0", "-show_entries",
             "stream=codec_name,pix_fmt", "-of", "json", str(video)], capture_output=True, text=True)
    try:
        return (json.loads(r.stdout or "{}").get("streams") or [{}])[0]
    except ValueError:
        return {}


def set_job(path, status, msg):
    with JOBS_LOCK:
        JOBS[path] = {"status": status, "msg": msg}


def prepare(video: Path):
    key = str(video)
    try:
        d = cache_dir(video)
        meta_file = d / "meta.json"
        if meta_file.exists() and (d / "proxy.mp4").exists():
            os.utime(d)
            set_job(key, "ready", "ready")
            return
        set_job(key, "working", "Reading duration...")
        dur = probe_duration(video)
        vs, au = first_stream(video, "v"), first_stream(video, "a")
        if not vs:
            raise RuntimeError("No video found in this file.")
        if not au:
            raise RuntimeError("No audio found in this file.")
        vcopy = vs.get("codec_name") == "h264" and vs.get("pix_fmt") == "yuv420p"
        acopy = au.get("codec_name") == "aac"
        if vcopy and acopy:
            set_job(key, "working", "Making a playable copy (fast, no re-encode)...")
        else:
            set_job(key, "working", "Converting a copy so the browser can play it (can take a few minutes)...")
        proxy = d / "proxy.mp4"
        tmp = d / "proxy.tmp.mp4"
        vargs = ["-c:v", "copy"] if vcopy else ["-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
                                               "-pix_fmt", "yuv420p"]
        aargs = ["-c:a", "copy"] if acopy else AAC + ["-b:a", "160k"]
        r = run(["ffmpeg", "-v", "error", "-y", "-i", str(video), "-map", "0:v:0", "-map", "0:a:0"]
                + vargs + aargs + ["-movflags", "+faststart", str(tmp)], capture_output=True, text=True)
        if r.returncode != 0:
            raise RuntimeError("ffmpeg remux failed: " + r.stderr[-400:])
        tmp.replace(proxy)
        meta_file.write_text(json.dumps({"duration": dur, "path": str(video), "step": ENV_STEP,
                                         "tracks": count_audio_tracks(video)}))
        set_job(key, "ready", "ready")
    except Exception as e:  # noqa
        set_job(key, "error", str(e))


def safe_name(s):
    s = re.sub(r'[<>:"/\\|?*\x00-\x1f]', " ", s)
    return re.sub(r"\s+", " ", s).strip(" .") or "take"


def fmt_t(sec):
    sec = int(sec)
    return f"{sec // 60}m{sec % 60:02d}s"


MIN_GAIN, MAX_GAIN = -12, 30  # dB, the range of the export volume slider
TARGET_LUFS = -16  # what "Auto" aims for: a usual loudness for online video


def volume_filter(gain):
    """Change the volume, with a limiter so that boosted peaks do not distort."""
    return f"volume={gain:.1f}dB,alimiter=limit=0.95:level=false"


def suggest_gain(video: Path, start, end, tracks=None):
    """Measure the part that will be exported and propose a volume change for it."""
    tracks = [int(t) for t in (tracks or [1])]
    measure = "ebur128=peak=sample:framelog=verbose"
    cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-nostats", "-ss", f"{start:.3f}", "-t", f"{end - start:.3f}",
           "-i", str(video)]
    if len(tracks) == 1:
        cmd += ["-map", f"0:a:{tracks[0] - 1}", "-af", measure]
    else:
        ins = "".join(f"[0:a:{t - 1}]" for t in tracks)
        cmd += ["-filter_complex", f"{ins}amix=inputs={len(tracks)}:normalize=0:duration=longest,{measure}[m]",
                "-map", "[m]"]
    r = run(cmd + ["-f", "null", "-"], capture_output=True, text=True, errors="replace")
    loud = re.findall(r"\bI:\s+(-?[\d.]+) LUFS", r.stderr)
    peak = re.findall(r"\bPeak:\s+(-?[\d.]+|-inf) dBFS", r.stderr)
    if r.returncode != 0 or not loud or not peak:
        raise RuntimeError("Could not measure the volume: " + r.stderr[-300:])
    lufs, top = float(loud[-1]), float(peak[-1])
    if lufs <= -60:  # silence: nothing sensible to suggest
        return {"gain": 0, "lufs": lufs}
    # Let the limiter shave at most about 6 dB off the loudest peaks.
    gain = min(TARGET_LUFS - lufs, 6 - top)
    return {"gain": int(round(max(MIN_GAIN, min(MAX_GAIN, gain)))), "lufs": lufs}


def export_take(video: Path, start, end, prefix, height, tracks=None, gain=0, job=None):
    job = job if job is not None else {}
    od = out_dir()
    try:
        od.mkdir(parents=True, exist_ok=True)
        probe = od / f".takesplitter-{uuid.uuid4().hex}.tmp"  # find out now, not after a long encode
        probe.touch(exist_ok=False)
        probe.unlink()
    except OSError as e:
        raise RuntimeError(cannot_save_message(od, e)) from e
    base = safe_name(prefix) if prefix else safe_name(video.stem)
    out = od / f"{base}.mp4"
    n = 2
    while out.exists():  # never overwrite an earlier export
        out = od / f"{base} ({n}).mp4"
        n += 1
    # ffmpeg writes into the app's own data folder first, and the app moves the finished file into place.
    # On Windows, "Controlled folder access" can stop ffmpeg.exe from writing into Videos or Documents,
    # and ffmpeg then reports a misleading "No such file or directory".
    work = CACHE_ROOT / "exporting"
    work.mkdir(parents=True, exist_ok=True)
    part = work / f"{uuid.uuid4().hex}.part.mp4"
    tracks = [int(t) for t in (tracks or [1])]
    cmd = ["ffmpeg", "-nostdin", "-v", "error", "-y", "-ss", f"{start:.3f}", "-i", str(video), "-t", f"{end - start:.3f}"]
    vf = f"scale=-2:{int(height)}:flags=lanczos" if height else None
    gain = max(MIN_GAIN, min(MAX_GAIN, float(gain or 0)))
    if len(tracks) == 1:
        cmd += ["-map", "0:v:0", "-map", f"0:a:{tracks[0] - 1}"]
        if gain:
            cmd += ["-af", volume_filter(gain)]
        if vf:
            cmd += ["-vf", vf]
    else:
        ins = "".join(f"[0:a:{t - 1}]" for t in tracks)
        boost = "," + volume_filter(gain) if gain else ""
        graph = f"{ins}amix=inputs={len(tracks)}:normalize=0:duration=longest{boost}[aout]"
        if vf:
            graph = f"[0:v:0]{vf}[vout];" + graph
        cmd += ["-filter_complex", graph, "-map", "[vout]" if vf else "0:v:0", "-map", "[aout]"]
    cmd += ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
            *AAC, "-b:a", "192k", "-movflags", "+faststart", "-progress", "pipe:1", "-nostats", str(part)]
    total = max(0.1, end - start)
    try:
        with tempfile.TemporaryFile() as err:
            proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=err, text=True, creationflags=creation_flags())
            job["proc"] = proc
            if job.get("cancel"):
                proc.kill()
            for line in proc.stdout:
                k, _, val = line.strip().partition("=")
                if k == "out_time_us" and val.isdigit():
                    job["pct"] = min(99, int(int(val) / 1e6 / total * 100))
            proc.wait()
            if job.get("cancel"):
                raise RuntimeError("Export cancelled.")
            if proc.returncode != 0:
                err.seek(0)
                raise RuntimeError(err.read().decode(errors="replace")[-400:])
        try:
            shutil.move(str(part), str(out))
        except OSError as e:
            if out.exists():
                out.unlink()
            raise RuntimeError(cannot_save_message(od, e)) from e
    finally:
        if part.exists():
            part.unlink()
    return out


def cannot_save_message(folder: Path, err: OSError) -> str:
    msg = f"Could not save the take in {folder} ({err.strerror or err})."
    if IS_WIN:
        msg += (" Windows' ransomware protection may be blocking it. In Windows Security, open"
                " Virus & threat protection > Manage ransomware protection > Allow an app through"
                f" Controlled folder access, and add {Path(sys.executable).name}."
                " Or choose an export folder outside Videos and Documents in Settings.")
    else:
        msg += " Check that you can write there, or choose another export folder in Settings."
    return msg


def run_export(job, video, args):
    try:
        out = export_take(video, *args, job=job)
        job.update(status="done", pct=100, file=str(out), mb=round(out.stat().st_size / 1e6, 1))
    except Exception as e:  # noqa
        job.update(status="cancelled" if job.get("cancel") else "error", msg=str(e))


def reveal_in_file_manager(target: Path, select: bool):
    """Open the folder of `target` with it selected, or open `target` itself if it is a folder."""
    p = os.path.normpath(str(target.resolve()))
    if IS_WIN:
        # Explorer needs exactly /select,"path": passing it as a list adds the quotes in the wrong place.
        subprocess.Popen(f'explorer /select,"{p}"' if select else f'explorer "{p}"')
    elif IS_MAC:
        subprocess.Popen(["open", "-R", p] if select else ["open", p])
    else:
        subprocess.Popen(["xdg-open", os.path.dirname(p) if select else p])


def cancel_export(job):
    if job and job["status"] == "working":
        job["cancel"] = True
        if job.get("proc"):
            job["proc"].kill()


def exporting() -> bool:
    return any(j["status"] == "working" for j in list(EXPORTS.values()))


def request_quit():
    for job in list(EXPORTS.values()):
        cancel_export(job)
    QUIT.set()


def under(root: Path, p: Path) -> bool:
    try:
        p.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    # --- helpers
    def host_ok(self):
        host = (self.headers.get("Host") or "").split(":")[0]
        return host in ("127.0.0.1", "localhost")

    def send_json(self, obj, code=200):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def read_json(self):
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n) or b"{}")

    def video_from(self, s):
        p = Path(unquote(s))
        if not p.is_file() or p.suffix.lower() not in EXTS:
            raise FileNotFoundError("Not a video file: " + s)
        return p

    # --- GET
    def do_GET(self):
        global PAGE_LOADS
        if not self.host_ok():
            return self.send_error(403)
        u = urlparse(self.path)
        q = parse_qs(u.query)
        try:
            if u.path == "/":
                PAGE_LOADS += 1
                body = PAGE.replace("__VERSION__", __version__).encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            elif u.path == "/api/ping":
                self.send_json({"app": APP_ID, "version": __version__})
            elif u.path == "/api/window":
                self.send_json({"window": WINDOW_KIND, "page_loads": PAGE_LOADS})
            elif u.path == "/api/files":
                files = []
                root, od = video_dir(), out_dir().resolve()
                if root.is_dir():
                    base = len(root.parts)
                    for cur, dirs, names in os.walk(root):
                        cp = Path(cur)
                        deep = len(cp.parts) - base >= LIST_DEPTH
                        dirs[:] = [d for d in dirs if not d.startswith(".") and not deep
                                   and Path(d).suffix.lower() not in SKIP_DIR_EXT and (cp / d).resolve() != od]
                        for n in names:
                            if Path(n).suffix.lower() in EXTS and not n.startswith("."):
                                fp = cp / n
                                try:
                                    st = fp.stat()
                                except OSError:
                                    continue
                                files.append({"path": str(fp), "name": str(fp.relative_to(root)),
                                              "mb": round(st.st_size / 1e6), "mtime": st.st_mtime})
                        if len(files) > 5000:
                            break
                files.sort(key=lambda f: -f["mtime"])
                self.send_json({"files": files[:300], "initial": INITIAL, "video_dir": str(root),
                                "video_dir_ok": root.is_dir(), "out_dir": str(out_dir()),
                                "custom_dirs": bool(SETTINGS.get("video_dir"))})
            elif u.path == "/api/status":
                v = self.video_from(q["path"][0])
                with JOBS_LOCK:
                    job = JOBS.get(str(v))
                if job is None:
                    set_job(str(v), "working", "Starting...")
                    threading.Thread(target=prepare, args=(v,), daemon=True).start()
                    job = {"status": "working", "msg": "Starting..."}
                self.send_json(job)
            elif u.path == "/api/state":
                v = self.video_from(q["path"][0])
                d = cache_dir(v)
                meta = json.loads((d / "meta.json").read_text())
                n = meta.get("tracks")
                if not n:
                    n = count_audio_tracks(v)
                    meta["tracks"] = n
                    (d / "meta.json").write_text(json.dumps(meta))
                track = int(q["track"][0]) if q.get("track") else default_track(n)
                track = max(1, min(n, track))
                env = get_env(v, d, track)
                tk = d / "takes.json"
                takes = json.loads(tk.read_text()) if tk.exists() else None
                gn = d / "gain.json"
                gain = json.loads(gn.read_text()) if gn.exists() else 0
                tr = d / "trim.json"
                trim = json.loads(tr.read_text()) if tr.exists() else None
                self.send_json({"duration": meta["duration"], "step": meta["step"], "env": env,
                                "takes": takes, "trim": trim, "gain": gain, "name": v.name, "tracks": n, "track": track})
            elif u.path == "/api/export_status":
                job = EXPORTS.get(q["job"][0])
                if job is None:
                    raise ValueError("Unknown export")
                self.send_json({k: val for k, val in job.items() if k != "proc"})
            elif u.path == "/media":
                v = self.video_from(q["path"][0])
                self.serve_range(cache_dir(v) / "proxy.mp4")
            else:
                self.send_error(404)
        except Exception as e:  # noqa
            self.send_json({"error": str(e)}, 400)

    def serve_range(self, f: Path):
        size = f.stat().st_size
        rng = self.headers.get("Range")
        start, end = 0, size - 1
        code = 200
        if rng:
            m = re.match(r"bytes=(\d*)-(\d*)", rng)
            if m:
                if m.group(1):
                    start = int(m.group(1))
                    if m.group(2):
                        end = min(int(m.group(2)), size - 1)
                elif m.group(2):
                    start = max(0, size - int(m.group(2)))
                code = 206
        length = end - start + 1
        self.send_response(code)
        self.send_header("Content-Type", "video/mp4")
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(length))
        if code == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()
        try:
            with open(f, "rb") as fh:
                fh.seek(start)
                left = length
                while left > 0:
                    buf = fh.read(min(1 << 20, left))
                    if not buf:
                        break
                    self.wfile.write(buf)
                    left -= len(buf)
        except (ConnectionError, OSError):
            pass

    # --- POST
    def do_POST(self):
        global INITIAL
        if not self.host_ok() or "application/json" not in (self.headers.get("Content-Type") or ""):
            return self.send_error(403)
        u = urlparse(self.path)
        try:
            body = self.read_json()
            if u.path == "/api/settings":
                vd, od = clean_path(body.get("video_dir", "")), clean_path(body.get("out_dir", ""))
                if vd and not Path(vd).is_dir():
                    raise ValueError("The recordings folder does not exist: " + vd)
                if od:
                    try:
                        Path(od).mkdir(parents=True, exist_ok=True)
                    except OSError:
                        raise ValueError("Cannot use this export folder: " + od)
                for k, val in (("video_dir", vd), ("out_dir", od)):
                    if val:
                        SETTINGS[k] = val
                    else:
                        SETTINGS.pop(k, None)
                save_settings()
                return self.send_json({"ok": True})
            if u.path == "/api/browse":
                kind = "folder" if body.get("kind") == "folder" else "file"
                window = WINDOW
                return self.send_json({"path": window_dialog(window, kind) if window else native_dialog(kind)})
            if u.path == "/api/cancel":
                cancel_export(EXPORTS.get(body.get("job")))
                return self.send_json({"ok": True})
            if u.path == "/api/quit":
                self.send_json({"ok": True})
                self.wfile.flush()
                return request_quit()
            if u.path == "/api/reveal":
                od = out_dir()
                f = Path(body.get("file") or "")
                if f.suffix.lower() == ".mp4" and f.is_file() and under(od, f):
                    reveal_in_file_manager(f, True)
                else:
                    od.mkdir(parents=True, exist_ok=True)
                    reveal_in_file_manager(od, False)
                return self.send_json({"ok": True})
            if u.path == "/api/show":  # a second copy of the app was started: bring this one forward
                if body.get("path"):
                    INITIAL = str(self.video_from(body["path"]).resolve())
                window = WINDOW
                if window:
                    threading.Thread(target=bring_forward, args=(window, bool(body.get("path"))), daemon=True).start()
                return self.send_json({"ok": True, "shown": window is not None})
            v = self.video_from(body["path"])
            if u.path == "/api/open":  # the same without bringing forward, kept for older copies
                INITIAL = str(v.resolve())
                return self.send_json({"ok": True})
            if u.path == "/api/takes":
                for key in ("takes", "trim", "gain"):
                    if key in body:
                        (cache_dir(v) / f"{key}.json").write_text(json.dumps(body[key]))
                self.send_json({"ok": True})
            elif u.path == "/api/loudness":
                self.send_json(suggest_gain(v, float(body["start"]), float(body["end"]), body.get("tracks")))
            elif u.path == "/api/export":
                s, e = float(body["start"]), float(body["end"])
                if e - s < 0.5:
                    raise ValueError("Take is too short")
                jid = uuid.uuid4().hex
                EXPORTS[jid] = {"status": "working", "pct": 0}
                args = (s, e, body.get("prefix", ""), body.get("height"), body.get("tracks"), body.get("gain"))
                threading.Thread(target=run_export, args=(EXPORTS[jid], v, args), daemon=True).start()
                self.send_json({"job": jid})
            else:
                self.send_error(404)
        except Exception as e:  # noqa
            self.send_json({"error": str(e)}, 400)


INITIAL = None

PAGE = r"""<!doctype html><html><head><meta charset="utf-8"><title>Take Splitter</title>
<style>
*{box-sizing:border-box}body{margin:0;font:14px system-ui,sans-serif;background:#16181d;color:#e6e6e6}
header{display:flex;gap:8px;align-items:center;padding:8px 12px;background:#0f1115;border-bottom:1px solid #2a2d35}
select,input,button{background:#262a33;color:#e6e6e6;border:1px solid #3a3f4b;border-radius:6px;padding:5px 9px;font:inherit}
button{cursor:pointer}button:hover{background:#323847}button.primary{background:#2d6cdf;border-color:#2d6cdf}
button.primary:hover{background:#3a7af0}
#main{display:flex;gap:12px;padding:12px;height:calc(100vh - 52px)}
#left{flex:1;min-width:0;display:flex;flex-direction:column;gap:8px}
video{width:100%;max-height:52vh;background:#000;border-radius:8px}
canvas{width:100%;height:110px;background:#0f1115;border-radius:8px;cursor:crosshair}
#right{width:370px;display:flex;flex-direction:column;gap:8px}
#list{flex:1;overflow:auto;border:1px solid #2a2d35;border-radius:8px}
.row{display:flex;align-items:center;gap:6px;padding:6px 8px;border-bottom:1px solid #22252c;cursor:pointer}
.row.sel{background:#243556}.row .n{width:26px;color:#8b93a7}.row .t{flex:1}.row .ok{color:#5bd68a;font-size:12px}
.small{font-size:12px;color:#8b93a7}.bar{display:flex;gap:6px;flex-wrap:wrap;align-items:center}
#msg{padding:8px;border-radius:6px;background:#22252c;min-height:36px}
input[type=range]{padding:0;width:90px}kbd{background:#262a33;border:1px solid #3a3f4b;border-radius:4px;padding:0 4px;font-size:11px}
.modal{position:fixed;inset:0;background:rgba(0,0,0,.65);display:flex;align-items:center;justify-content:center;z-index:10}
.modal[hidden]{display:none}.card{background:#1d2027;border:1px solid #3a3f4b;border-radius:10px;padding:18px 22px;max-width:680px;
max-height:88vh;overflow:auto;line-height:1.5}.card h3{margin:0 0 8px}.card h4{margin:14px 0 4px}.card ol,.card ul{margin:4px 0;padding-left:22px}
.card .frow{display:flex;gap:6px;margin:4px 0 10px}.card .frow input{flex:1}
[hidden]{display:none!important}button.on{background:#2d6cdf;border-color:#2d6cdf}button:disabled{opacity:.5;cursor:default}
.row.range{background:#243556}.row .x{border:0;background:none;color:#8b93a7;padding:0 4px}.row .x:hover{color:#ff7b7b}
#bar{height:14px;background:#0f1115;border-radius:7px;overflow:hidden;margin:10px 0}#fill{height:100%;width:0;background:#2d6cdf;transition:width .3s}
#whole{padding:10px 12px;line-height:1.6}
#sb{position:relative;height:12px;background:#0f1115;border-radius:6px;margin-top:-4px;cursor:pointer}#sb.full{opacity:.35;cursor:default}
#thumb{position:absolute;top:2px;bottom:2px;min-width:24px;background:#4a5163;border-radius:4px;cursor:grab}#thumb:hover,#thumb.drag{background:#6b7489}
#outBox{border:1px solid #2a2d35;border-radius:8px;padding:8px;display:flex;flex-direction:column;gap:8px}
</style></head><body>
<header><b>Take Splitter</b><select id="files" style="max-width:480px"></select><button id="openBtn" class="primary">Open</button>
<button id="pickFile" title="Open a video that is not in the list">Open other file…</button>
<span style="flex:1"></span><span id="status" class="small"></span>
<button id="setBtn" title="Where your recordings are and where exported takes go">Folders</button><button id="helpBtn">? Help</button>
<button id="quitBtn" title="Close Take Splitter">Quit</button></header>
<div id="expPanel" class="modal" hidden><div class="card" style="width:520px">
<h3 id="expTitle">Exporting…</h3><div id="expText"></div><div id="bar"><div id="fill"></div></div>
<div style="text-align:right"><button id="expCancel">Cancel export</button> <button id="expShow" hidden>Show in folder</button> <button id="expClose" class="primary" hidden>Close</button></div>
</div></div>
<div id="helpPanel" class="modal" hidden><div class="card">
<h3>How to use Take Splitter <span class="small">version __VERSION__</span></h3>
<div class="small">Everything stays on your computer. No account, no internet, nothing is uploaded.</div>
<ol>
<li><b>Open a recording.</b> Pick it in the list at the top (newest first) and press <b>Open</b>. The first time takes up to a minute while a playable copy is made and the loudness is measured; next time it opens at once. Not in the list? Use <b>Folders</b> to point to your recordings folder, or <b>Open other file…</b></li>
<li><b>Find your takes.</b> The green blocks on the timeline are takes, found from the pauses between them. Click one in the list on the right, or press <kbd>N</kbd> / <kbd>P</kbd> to jump to the next or previous one; <kbd>R</kbd> replays it.</li>
<li><b>Fix the markers if needed.</b> Too many or too few takes? Change <i>pause</i> (how long a silence separates takes), <i>drop</i> (how much quieter than your playing counts as silence) or <i>min take</i>, then press <b>Detect</b>. Or edit by hand: drag a take's edge on the timeline, <kbd>[</kbd> / <kbd>]</kbd> set start/end at the playhead, <kbd>S</kbd> split, <kbd>A</kbd> add a take. Your edits are saved for this video.</li>
<li><b>Too many takes?</b> <b>Delete</b> the ones you don't want, or <b>Merge</b> takes into one (Shift+click in the list selects several). Dragging an edge onto the next take also joins them. <b>Undo</b> (<kbd>Ctrl</kbd>/<kbd>⌘</kbd>+<kbd>Z</kbd>) puts things back.</li>
<li><b>Export the one you want.</b> Select it, type a name (e.g. "Lesson 12 Exercise 3"), choose a size if you need a smaller file, and press <b>Export</b> (<kbd>E</kbd>); a progress bar shows how far it is. You get an MP4 (H.264 + AAC), ready to upload, in your export folder. <b>Show in folder</b> opens it.</li>
</ol>
<h4>Which videos work</h4>
<ul><li>MP4, MKV, MOV, M4V, WEBM or AVI files that have <b>both picture and sound</b>, from OBS, a phone, a camera or a screen recorder.</li>
<li>MP4 or MKV with H.264 video and AAC audio open fastest. Other formats (such as HEVC from recent iPhones) work too, but the first opening takes a few minutes while a playable copy is made.</li>
<li>Take detection needs short <b>pauses</b> between takes. If the sound never stops (a long backing track), record your instrument on its own track, or mark the takes by hand.</li>
<li>Keep some free disk space: the playable copy is about as big as the video, and is deleted after 14 days unused.</li></ul>
<h4>Recording too quiet?</h4>
<div>Press <b>Auto</b> next to <b>Volume</b> to set a normal loudness for the selected take, or move the slider. You hear the change while playing, and the export includes it. Your original video is never changed.</div>
<h4>Exporting the whole video</h4>
<div>Press <b>Whole video (trim ends)</b>, then drag the two blue bars to where the video should start and end (or use <kbd>[</kbd> / <kbd>]</kbd>). Check with <b>Play start</b> and <b>Play end</b>, then export. Your takes are kept.</div>
<h4>Recordings with several audio tracks (OBS and similar)</h4>
<ul><li>If a backing track plays all the time, pauses in your playing are hidden in the full mix. Record your instrument on its own track too, and choose that track under <i>Detect takes from audio track</i>. The page remembers your choice.</li>
<li><i>Audio in exported file</i>: tick the tracks you want to hear in the export (normally 1, the full mix). Several ticked tracks are mixed together.</li></ul>
<h4>Keys</h4>
<div class="small"><kbd>Space</kbd> play/pause · <kbd>N</kbd>/<kbd>P</kbd> next/previous take · <kbd>R</kbd> replay take · <kbd>←</kbd><kbd>→</kbd> 2 s (Shift: 0.2 s) · <kbd>[</kbd> <kbd>]</kbd> start/end here · <kbd>S</kbd> split · <kbd>A</kbd> add · <kbd>M</kbd> merge · <kbd>Del</kbd> delete · <kbd>Ctrl</kbd>/<kbd>⌘</kbd>+<kbd>Z</kbd> undo · <kbd>E</kbd> export. Mouse wheel on the timeline zooms; drag the empty area, use the bar under it or Shift+wheel to scroll.</div>
<h4>Closing</h4>
<div>Press <b>Quit</b> at the top right when you are done. Closing only the browser tab leaves Take Splitter running.</div>
<div style="margin-top:14px;text-align:right"><button id="helpClose" class="primary">Got it</button></div>
</div></div>
<div id="setPanel" class="modal" hidden><div class="card" style="width:640px">
<h3>Folders</h3>
<div class="small" id="setNote"></div>
<h4>Where your recordings are</h4>
<div class="frow"><input id="setVideo" spellcheck="false"><button id="brVideo">Browse…</button></div>
<h4>Where exported takes go</h4>
<div class="frow"><input id="setOut" spellcheck="false"><button id="brOut">Browse…</button></div>
<div class="small">Type or paste a path if Browse does not open. The recordings folder is searched up to 3 levels deep.</div>
<div style="margin-top:14px;text-align:right"><button id="setClose">Cancel</button> <button id="setSave" class="primary">Save</button></div>
</div></div>
<div id="main"><div id="left">
<video id="v" controls preload="auto"></video>
<canvas id="tl" width="1200" height="110"></canvas>
<div id="sb" title="Drag to scroll the timeline when zoomed in"><div id="thumb"></div></div>
<div class="bar small"><button id="zin">Zoom +</button><button id="zout">Zoom -</button><button id="zfit">Fit</button>
<span id="clock"></span><label><input type="checkbox" id="stopEnd" checked> stop at end of take</label></div>
<div class="small">Keys: <kbd>Space</kbd> play/pause &nbsp; <kbd>N</kbd>/<kbd>P</kbd> next/prev take &nbsp; <kbd>R</kbd> replay take &nbsp;
<kbd>←</kbd><kbd>→</kbd> 2 s (Shift: 0.2 s) &nbsp; <kbd>[</kbd> set take start here &nbsp; <kbd>]</kbd> set take end here &nbsp;
<kbd>S</kbd> split here &nbsp; <kbd>A</kbd> add take from here &nbsp; <kbd>M</kbd> merge &nbsp; <kbd>Del</kbd> delete take &nbsp; <kbd>E</kbd> export selected.
Drag a take edge on the timeline to adjust it; wheel = zoom; drag empty area, Shift+wheel or the bar below = scroll.</div>
</div><div id="right">
<div class="bar"><button id="mTakes" class="on">Takes</button><button id="mWhole" title="Export the whole video, cutting a bit off the start and end">Whole video (trim ends)</button></div>
<div class="bar takes-only">Find takes: pause &gt; <input id="pGap" type="number" step="0.1" value="1.0" style="width:56px"> s,
drop <input id="pDrop" type="number" value="15" style="width:50px"> dB, min take <input id="pMin" type="number" step="0.5" value="3" style="width:50px"> s
<button id="detect">Detect</button></div>
<div class="bar small takes-only">Detect takes from audio track <select id="detTrack"></select></div>
<div id="list"></div>
<div class="bar takes-only"><button id="mergeBtn" title="Join the selected take with the next one (or all selected takes)">Merge (M)</button><button id="delBtn">Delete (Del)</button></div>
<div class="bar"><button id="undoBtn">Undo</button></div>
<div id="outBox"><div class="small"><b>Exported file</b></div>
<div class="bar">Name <input id="prefix" placeholder="e.g. Lesson 12 Exercise 3" style="flex:1;min-width:0">
<select id="height"><option value="">Original size</option><option value="1080">1080p</option><option value="720">720p</option></select></div>
<div class="bar small">Audio in exported file: <span id="expTracks"></span></div>
<div class="bar small">Volume <input type="range" id="gain" min="-12" max="30" step="1" value="0" style="flex:1">
<span id="gainVal" style="width:48px;text-align:right">0 dB</span>
<button id="gainAuto" title="Measure the selected take and set a normal loudness">Auto</button></div>
<div class="bar"><button id="exportBtn" class="primary">Export selected take (E)</button><button id="reveal">Show in folder</button></div>
</div>
<div id="msg" class="small">Choose a recording and press Open. New here? Press "? Help" at the top right.</div>
</div></div>
<script>
const $=id=>document.getElementById(id);const v=$('v'),cv=$('tl'),ctx=cv.getContext('2d');
let path=null,dur=0,env=[],step=.1,takes=[],sel=-1,v0=0,v1=1,lastFile=null,ntracks=1,track=1;
let mode='takes',other=[],trim=null,anchor=-1,hist=[],exporting=false,job=null,prevT=0;const saveT={};
const fmt=s=>{s=Math.max(0,s);const m=Math.floor(s/60);return m+':'+(s%60).toFixed(1).padStart(4,'0')};
const msg=t=>$('msg').textContent=t;
async function api(p,body){const r=await fetch(p,body?{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)}:undefined);
 const j=await r.json();if(j.error)throw new Error(j.error);return j}
let outDir='',vidDir='';
let filesKey='';
async function loadFiles(useInitial,keep){const j=await api('/api/files');const s=$('files');outDir=j.out_dir;vidDir=j.video_dir;
 const key=JSON.stringify(j.files.map(f=>[f.path,f.mb]));if(keep&&key===filesKey)return j;filesKey=key;
 const was=s.value,extra=[...s.options].filter(o=>!j.files.some(f=>f.path===o.value)&&o.value===path);s.innerHTML='';
 j.files.forEach(f=>{const o=document.createElement('option');o.value=f.path;
  o.textContent=`${f.name}  (${f.mb} MB, ${new Date(f.mtime*1000).toISOString().slice(0,10)})`;s.appendChild(o)});
 if(keep){extra.forEach(o=>s.prepend(o));if([...s.options].some(o=>o.value===was))s.value=was}
 if(useInitial&&j.initial){let o=[...s.options].find(o=>o.value===j.initial);if(!o){o=new Option(j.initial,j.initial);s.prepend(o)}s.value=j.initial;open_()}
 return j}
async function init(){const j=await loadFiles(true);
 if(!localStorage.ts_help_seen){$('helpPanel').hidden=false}
 else if(!j.files.length&&!j.initial)showSettings(!j.video_dir_ok?'The recordings folder was not found.':'No videos found in '+j.video_dir+'.')}
function showSettings(note){$('setVideo').value=vidDir;$('setOut').value=outDir;$('setNote').textContent=note||'';$('setPanel').hidden=false}
$('helpBtn').onclick=()=>$('helpPanel').hidden=false;
$('helpClose').onclick=()=>{$('helpPanel').hidden=true;localStorage.ts_help_seen='1';
 if(!$('files').options.length&&!path)showSettings('No videos found in '+vidDir+'. Choose the folder where your recordings are.')};
$('setBtn').onclick=()=>showSettings('');$('setClose').onclick=()=>$('setPanel').hidden=true;
async function browse(kind,input){try{const r=await api('/api/browse',{kind});if(r.path)input.value=r.path}catch(e){$('setNote').textContent=e.message}}
$('brVideo').onclick=()=>browse('folder',$('setVideo'));$('brOut').onclick=()=>browse('folder',$('setOut'));
$('setSave').onclick=async()=>{try{await api('/api/settings',{video_dir:$('setVideo').value,out_dir:$('setOut').value});
 $('setPanel').hidden=true;const j=await loadFiles(false);msg(j.files.length?'Folders saved. Choose a recording and press Open.':'Folders saved, but no videos were found in '+j.video_dir+'.')}
 catch(e){$('setNote').textContent='Error: '+e.message}};
$('pickFile').onclick=async()=>{try{const r=await api('/api/browse',{kind:'file'});if(!r.path)return;const s=$('files');
 let o=[...s.options].find(o=>o.value===r.path);if(!o){o=new Option(r.path,r.path);s.prepend(o)}s.value=r.path;open_()}
 catch(e){msg('Could not open a file chooser ('+e.message+'). Use Folders to point to the folder with your recording.')}};
async function open_(){try{await openVideo()}catch(e){msg('Error: '+e.message)}}
async function openVideo(){path=$('files').value;if(!path)return;$('status').textContent='';v.removeAttribute('src');
 while(true){const st=await api('/api/status?path='+encodeURIComponent(path));
  if(st.status==='error'){msg('Error: '+st.msg);return}
  msg(st.msg);if(st.status==='ready')break;await new Promise(r=>setTimeout(r,800))}
 msg('Measuring loudness of the audio track (first time only, can take up to a minute)...');
 const s=await api('/api/state?path='+encodeURIComponent(path)+(localStorage.ts_track?'&track='+localStorage.ts_track:''));dur=s.duration;env=s.env;step=s.step;ntracks=s.tracks;track=s.track;buildTracks();
 takes=s.takes||[];trim=s.trim;setGain(s.gain||0);mode='takes';hist=[];lastFile=null;applyMode();v0=0;v1=dur;sel=anchor=-1;v.src='/media?path='+encodeURIComponent(path);
 if(!s.takes){detect(true);hist=[]}else{select(takes.length?0:-1);render();msg(takes.length+' takes loaded (saved earlier).')}}
function buildTracks(){const d=$('detTrack');d.innerHTML='';const e=$('expTracks');e.innerHTML='';
 for(let i=1;i<=ntracks;i++){d.appendChild(new Option('Track '+i,i));
  const l=document.createElement('label');l.style.marginRight='8px';l.innerHTML=`<input type="checkbox" class="et" value="${i}"${i===1?' checked':''}> ${i}`;e.appendChild(l)}
 d.value=track;
 if(ntracks>1)e.insertAdjacentHTML('beforeend','<span class="small">(1 = full mix; add the voice track if you want your spoken intro)</span>')}
$('detTrack').onchange=async()=>{const t=+$('detTrack').value;localStorage.ts_track=t;msg('Measuring track '+t+'...');
 try{const s=await api('/api/state?path='+encodeURIComponent(path)+'&track='+t);env=s.env;track=s.track;render();detect(false)}
 catch(e){msg('Error: '+e.message)}};
function detect(first){const drop=+$('pDrop').value,gap=+$('pGap').value,mt=+$('pMin').value;
 if(!first&&takes.length&&!confirm('Replace the current takes with a new detection?'))return;
 const sorted=[...env].sort((a,b)=>a-b);const ref=sorted[Math.floor(sorted.length*.9)];const thr=ref-drop;
 const act=env.map(x=>x>=thr);const minG=Math.round(gap/step);
 // fill short quiet runs
 for(let i=0;i<act.length;){if(act[i]){i++;continue}let j=i;while(j<act.length&&!act[j])j++;
  if(j-i<minG&&i>0&&j<act.length)for(let k=i;k<j;k++)act[k]=true;i=j}
 const out=[];for(let i=0;i<act.length;){if(!act[i]){i++;continue}let j=i;while(j<act.length&&act[j])j++;
  const s=Math.max(0,i*step-.3),e=Math.min(dur,j*step+.3);if(e-s>=mt)out.push({s:+s.toFixed(2),e:+e.toFixed(2)});i=j}
 snap();takes=out;save();select(takes.length?0:-1);render();
 msg(takes.length+' takes found. If the count looks wrong, adjust "pause", "drop" or "min take" and press Detect, or fix by hand (Merge, Delete, S split, [ ] edges).');}
function save(){if(!path)return;const m=mode,body={path};
 if(m==='whole'){trim={...takes[0]};body.trim=trim}else body.takes=takes.map(t=>({...t}));
 clearTimeout(saveT[m]);saveT[m]=setTimeout(()=>api('/api/takes',body).catch(()=>{}),400)}
function snap(){hist.push(JSON.stringify({takes,sel}));if(hist.length>100)hist.shift()}
function undo(){const h=hist.pop();if(!h)return msg('Nothing to undo.');const s=JSON.parse(h);takes=s.takes;sel=anchor=s.sel;save();list();render();msg('Undone.')}
// Takes never overlap: any that do are joined into one. Returns how many disappeared.
function tidy(){const cur=takes[sel],out=[];let ns=-1;
 for(const t of [...takes].sort((a,b)=>a.s-b.s)){const l=out[out.length-1];
  if(l&&t.s<l.e-.001){l.e=Math.max(l.e,t.e);delete l.file}else out.push(t);
  if(t===cur)ns=out.length-1}
 const joined=takes.length-out.length;takes=out;sel=anchor=ns>=0?ns:Math.min(sel,out.length-1);return joined}
function changed(){const n=mode==='takes'?tidy():0;save();list();render();if(n)msg('Joined '+(n+1)+' overlapping takes into one. Undo puts them back.')}
function range(){const a=anchor<0?sel:anchor;return [Math.min(a,sel),Math.max(a,sel)]}
function removeTakes(a,b){if(a<0||mode!=='takes')return;snap();takes.splice(a,b-a+1);sel=anchor=Math.min(a,takes.length-1);save();list();render();
 msg((b-a+1)+' take(s) deleted. Undo puts them back.')}
function del(){if(sel<0)return msg('Select a take first.');removeTakes(...range())}
function merge(){if(mode!=='takes')return;if(sel<0)return msg('Select a take first.');let [a,b]=range();if(a===b)b=a+1;
 if(b>=takes.length)return msg('This is the last take: select the one before it, or Shift+click two takes.');
 snap();takes.splice(a,b-a+1,{s:takes[a].s,e:takes[b].e});sel=anchor=a;save();list();render();msg((b-a+1)+' takes merged into one.')}
function select(i,extend){if(extend&&anchor>=0){sel=i}else{sel=anchor=i}
 if(i>=0&&takes[i]&&!extend){seek(takes[i].s);ensureVisible(takes[i].s)}list();render()}
function seek(t){v.currentTime=Math.max(0,Math.min(dur,t));prevT=v.currentTime}
function setMode(m){if(m===mode||!path||!dur)return;
 if(m==='whole'){other=takes;const t=trim||{s:0,e:dur};takes=[{...t}];sel=anchor=0;seek(takes[0].s)}
 else{trim={...takes[0]};takes=other;sel=anchor=takes.length?0:-1}
 mode=m;hist=[];v0=0;v1=dur;v.pause();applyMode();list();render();
 msg(m==='whole'?'Drag the blue bars to set where the video starts and ends, then export.':'Back to your takes.')}
function applyMode(){const w=mode==='whole';document.querySelectorAll('.takes-only').forEach(x=>x.hidden=w);
 $('mWhole').classList.toggle('on',w);$('mTakes').classList.toggle('on',!w);
 $('exportBtn').textContent=w?'Export trimmed video (E)':'Export selected take (E)'}
function playFrom(t){seek(t);v.play()}
function list(){const L=$('list');L.innerHTML='';
 if(mode==='whole'&&takes[0]){const t=takes[0],d=document.createElement('div');d.id='whole';
  d.innerHTML=`<div><b>From ${fmt(t.s)} to ${fmt(t.e)}</b></div><div class="small">Length ${fmt(t.e-t.s)} · cut ${t.s.toFixed(1)} s at the start and ${(dur-t.e).toFixed(1)} s at the end</div>
  <div class="bar" style="margin-top:8px"><button id="pStart">▶ Play start</button><button id="pEnd">▶ Play end</button><button id="pReset">Reset</button></div>`;
  L.appendChild(d);$('pStart').onclick=()=>playFrom(takes[0].s);$('pEnd').onclick=()=>playFrom(Math.max(takes[0].s,takes[0].e-4));
  $('pReset').onclick=()=>{snap();takes=[{s:0,e:dur}];changed();seek(0)};return}
 const [a,b]=range();takes.forEach((t,i)=>{const d=document.createElement('div');d.className='row'+(i===sel?' sel':i>=a&&i<=b?' range':'');
 d.innerHTML=`<span class="n">${i+1}</span><span class="t">${fmt(t.s)} – ${fmt(t.e)} <span class="small">(${(t.e-t.s).toFixed(1)} s)</span></span>`+
  (t.file?'<span class="ok">exported ✓</span>':'')+'<button class="x" title="Delete this take">✕</button>';
 d.onclick=e=>select(i,e.shiftKey);d.onmousedown=e=>{if(e.shiftKey)e.preventDefault()};d.ondblclick=()=>{select(i);v.play()};
 d.querySelector('.x').onclick=e=>{e.stopPropagation();removeTakes(i,i)};L.appendChild(d)});
 const s=L.querySelector('.sel');if(s)s.scrollIntoView({block:'nearest'})}
const X=t=>(t-v0)/(v1-v0)*cv.width,T=x=>v0+x/cv.width*(v1-v0);
function render(){const W=cv.width=cv.clientWidth*devicePixelRatio,H=cv.height=cv.clientHeight*devicePixelRatio,D=devicePixelRatio;ctx.clearRect(0,0,W,H);
 const w=mode==='whole',[a,b]=range();
 takes.forEach((t,i)=>{const on=i>=a&&i<=b&&sel>=0;ctx.fillStyle=on?'rgba(60,120,255,.35)':'rgba(80,200,140,.18)';ctx.fillRect(X(t.s),0,X(t.e)-X(t.s),H);
  ctx.fillStyle=on?'#6aa3ff':'#4fbf88';
  if(!w){ctx.fillRect(X(t.s)-1,0,3,H);ctx.fillRect(X(t.e)-1,0,3,H);ctx.fillStyle='#fff';ctx.font=(11*D)+'px sans-serif';ctx.fillText(i+1,X(t.s)+5,13*D)}});
 ctx.strokeStyle='#8b93a7';ctx.beginPath();const n=env.length;
 for(let x=0;x<W;x+=1){const p=Math.max(0,Math.floor(T(x)/step)),q=Math.min(n-1,Math.max(p,Math.floor(T(x+1)/step)));let m=-90;
  for(let k=p;k<=q;k++)if(env[k]>m)m=env[k];const h=Math.max(0,Math.min(1,(m+65)/50))*H*.85;ctx.moveTo(x,H);ctx.lineTo(x,H-h)}ctx.stroke();
 if(w&&takes[0]){const l=X(takes[0].s),r=X(takes[0].e),g=9*D;ctx.fillStyle='rgba(0,0,0,.6)';ctx.fillRect(0,0,l,H);ctx.fillRect(r,0,W-r,H);
  ctx.fillStyle='#6aa3ff';ctx.fillRect(l,0,g,H);ctx.fillRect(r-g,0,g,H);ctx.fillStyle='#0f1115';ctx.fillRect(l+g/2-1,H*.35,2,H*.3);ctx.fillRect(r-g/2-1,H*.35,2,H*.3)}
 const px=X(v.currentTime);ctx.fillStyle='#ff5252';ctx.fillRect(px-1,0,2,H);
 scrollbar();$('clock').textContent=fmt(v.currentTime)+' / '+fmt(dur)+(sel>=0&&!w?'   take '+(sel+1)+' of '+takes.length:'')}
function ensureVisible(t){if(t<v0||t>v1){const w=v1-v0;v0=Math.max(0,t-w*.1);v1=Math.min(dur,v0+w);v0=v1-w;if(v0<0)v0=0}}
function zoom(f,c){const w=(v1-v0)*f;if(w>=dur){v0=0;v1=dur;return render()}c=c??(v0+v1)/2;const r=(c-v0)/(v1-v0);
 v0=Math.max(0,c-w*r);v1=Math.min(dur,v0+w);v0=v1-w;render()}
let drag=null;
function edgeAt(x){const hit=(mode==='whole'?12:7)*devicePixelRatio;let best=null,bd=hit;
 takes.forEach((t,i)=>{for(const k of ['s','e']){const d=Math.abs(X(t[k])-x);if(d<bd||(d===bd&&i===sel)){best={i,k};bd=d}}});return best}
cv.addEventListener('mousemove',e=>{if(drag)return;cv.style.cursor=edgeAt(e.offsetX*devicePixelRatio)?'ew-resize':'crosshair'});
cv.onmousedown=e=>{const x=e.offsetX*devicePixelRatio,h=edgeAt(x);
 if(h){const t=takes[h.i],o=h.k==='s'?'e':'s',j=h.k==='s'?h.i-1:h.i+1;
  // two takes touching (after a split): move the shared border, not just one side
  const pair=takes[j]&&Math.abs(takes[j][o]-t[h.k])<.02?{i:j,k:o}:null;
  snap();drag={type:'edge',i:h.i,k:h.k,pair,moved:false};cv.style.cursor='ew-resize';sel=anchor=h.i;list();return}
 drag={type:'pan',x0:x,v0,moved:false}};
window.onmousemove=e=>{if(!drag)return;const r=cv.getBoundingClientRect(),x=(e.clientX-r.left)*devicePixelRatio;
 if(drag.type==='edge'){const t=takes[drag.i],p=drag.pair&&takes[drag.pair.i];let val=Math.max(0,Math.min(dur,T(x)));
  val=drag.k==='s'?Math.min(val,t.e-.5):Math.max(val,t.s+.5);
  if(p)val=drag.pair.k==='s'?Math.min(val,p.e-.5):Math.max(val,p.s+.5);
  val=+val.toFixed(2);t[drag.k]=val;delete t.file;if(p){p[drag.pair.k]=val;delete p.file}drag.moved=true;render()}
 else{if(Math.abs(x-drag.x0)>4*devicePixelRatio)drag.moved=true;if(drag.moved){const dt=(drag.x0-x)/cv.width*(v1-v0);const w=v1-v0;let n0=Math.max(0,Math.min(dur-w,drag.v0+dt));v0=n0;v1=n0+w;render()}}};
window.onmouseup=e=>{if(!drag)return;const d=drag;drag=null;const r=cv.getBoundingClientRect(),x=(e.clientX-r.left)*devicePixelRatio;
 if(d.type==='edge'){const at=takes[d.i][d.k];if(d.moved)changed();else hist.pop();seek(at)}
 else if(!d.moved){seek(T(x));const i=takes.findIndex(t=>T(x)>=t.s&&T(x)<=t.e);if(mode==='takes'&&i>=0)select(i,e.shiftKey)}
 cv.style.cursor=edgeAt(x)?'ew-resize':'crosshair'};
function pan(n0){const w=v1-v0;v0=Math.max(0,Math.min(dur-w,n0));v1=v0+w;render()}
// Shift+wheel or a sideways swipe scrolls; the plain wheel zooms.
cv.onwheel=e=>{e.preventDefault();const dx=e.shiftKey?e.deltaX||e.deltaY:e.deltaX;
 if(Math.abs(dx)>Math.abs(e.deltaY)||e.shiftKey)return pan(v0+dx/cv.clientWidth*(v1-v0));zoom(e.deltaY>0?1.25:.8,T(e.offsetX*devicePixelRatio))};
// Scrollbar under the timeline: drag the thumb, or click beside it to jump there.
function thumbW(){const W=$('sb').clientWidth;return dur?Math.min(W,Math.max(24,W*(v1-v0)/dur)):W}
function scrollbar(){const sb=$('sb'),th=$('thumb'),w=v1-v0,full=!dur||w>=dur-1e-6,tw=thumbW();sb.classList.toggle('full',full);
 th.style.width=tw+'px';th.style.left=(full?0:(sb.clientWidth-tw)*v0/(dur-w))+'px'}
let sbDrag=null;
$('thumb').onmousedown=e=>{e.preventDefault();e.stopPropagation();if(!dur)return;sbDrag={x0:e.clientX,v0};$('thumb').classList.add('drag')};
$('sb').onmousedown=e=>{if(!dur||e.target!==$('sb'))return;const r=$('sb').getBoundingClientRect();pan((e.clientX-r.left)/r.width*dur-(v1-v0)/2)};
window.addEventListener('mousemove',e=>{if(sbDrag)pan(sbDrag.v0+(e.clientX-sbDrag.x0)/Math.max(1,$('sb').clientWidth-thumbW())*(dur-(v1-v0)))});
window.addEventListener('mouseup',()=>{if(sbDrag){sbDrag=null;$('thumb').classList.remove('drag')}});
$('zin').onclick=()=>zoom(.5,v.currentTime);$('zout').onclick=()=>zoom(2,v.currentTime);$('zfit').onclick=()=>{v0=0;v1=dur;render()};
function cur(){return takes.findIndex(t=>v.currentTime>=t.s-.05&&v.currentTime<=t.e)}
function go(d){if(!takes.length)return;let i;if(d>0){i=takes.findIndex(t=>t.s>v.currentTime+.2);if(i<0)i=takes.length-1}
 else{const c=cur();i=c>=0&&v.currentTime-takes[c].s>1.5?c:Math.max(0,(c>=0?c:takes.findIndex(t=>t.s>v.currentTime))-1);if(i<0)i=takes.length-1}
 select(i);v.play()}
// Volume: heard while playing (Web Audio) and applied to the exported file.
let audio=null,boost=null;
function preview(){const g=+$('gain').value;
 if(!audio){if(!g||v.paused)return;audio=new AudioContext();const lim=audio.createDynamicsCompressor();
  lim.threshold.value=-1;lim.knee.value=0;lim.ratio.value=20;lim.attack.value=.003;boost=audio.createGain();
  audio.createMediaElementSource(v).connect(boost).connect(lim).connect(audio.destination)}
 audio.resume();boost.gain.value=10**(g/20)}
function setGain(g){$('gain').value=g;const n=+$('gain').value;$('gainVal').textContent=(n>0?'+':'')+n+' dB';preview()}
function keepGain(){if(path)api('/api/takes',{path,gain:+$('gain').value}).catch(()=>{})}
$('gain').oninput=()=>setGain($('gain').value);$('gain').onchange=()=>{keepGain();$('gain').blur()};
v.addEventListener('play',preview);
const tracksOn=()=>[...document.querySelectorAll('.et:checked')].map(x=>+x.value);
$('gainAuto').onclick=async()=>{if(sel<0||!takes[sel])return msg('Select a take first.');const t=takes[sel];
 msg('Measuring the volume...');$('gainAuto').disabled=true;
 try{const r=await api('/api/loudness',{path,start:t.s,end:t.e,tracks:tracksOn()});setGain(r.gain);keepGain();
  msg(r.gain?`Volume set to ${r.gain>0?'+':''}${r.gain} dB. Play to check it.`:'The volume is already fine (or this part is silent).')}
 catch(e){msg('Error: '+e.message)}$('gainAuto').disabled=false};
async function exportSel(){if(exporting)return;if(sel<0)return msg('Select a take first.');
 const t=takes[sel],what=mode==='whole'?'trimmed video':'take '+(sel+1);
 exporting=true;job=null;$('exportBtn').disabled=true;v.pause();
 $('expTitle').textContent='Exporting…';$('expText').textContent=`Creating the ${what} (${fmt(t.e-t.s)} long). Long videos take a while.`;
 $('fill').style.width='0';$('expCancel').hidden=false;$('expShow').hidden=$('expClose').hidden=true;$('expPanel').hidden=false;msg('Exporting…');
 try{job=(await api('/api/export',{path,start:t.s,end:t.e,prefix:$('prefix').value,height:$('height').value||null,tracks:tracksOn(),gain:+$('gain').value})).job;
  while(true){await new Promise(r=>setTimeout(r,500));const s=await api('/api/export_status?job='+job);
   $('fill').style.width=s.pct+'%';$('expTitle').textContent=`Exporting… ${s.pct}%`;
   if(s.status==='working')continue;
   if(s.status==='cancelled'){$('expPanel').hidden=true;msg('Export cancelled.');break}
   if(s.status==='error')throw new Error(s.msg);
   t.file=lastFile=s.file;save();list();$('expTitle').textContent='✓ Export finished';$('expText').textContent=`Saved (${s.mb} MB): ${s.file}`;
   $('expCancel').hidden=true;$('expShow').hidden=$('expClose').hidden=false;msg(`Saved (${s.mb} MB): ${s.file}`);break}}
 catch(e){$('expTitle').textContent='Export failed';$('expText').textContent=e.message;$('expCancel').hidden=true;$('expClose').hidden=false;msg('Export failed: '+e.message)}
 exporting=false;$('exportBtn').disabled=false}
function reveal(){const f=(sel>=0&&takes[sel]&&takes[sel].file)||lastFile||'';api('/api/reveal',{file:f}).catch(e=>msg('Error: '+e.message))}
$('expCancel').onclick=()=>job&&api('/api/cancel',{job}).catch(()=>{});$('expClose').onclick=()=>$('expPanel').hidden=true;
$('expShow').onclick=reveal;$('reveal').onclick=reveal;
$('mTakes').onclick=()=>setMode('takes');$('mWhole').onclick=()=>setMode('whole');
$('mergeBtn').onclick=merge;$('delBtn').onclick=del;$('undoBtn').onclick=undo;
$('exportBtn').onclick=exportSel;
$('quitBtn').onclick=async()=>{if(exporting&&!confirm('An export is running. Quit and cancel it?'))return;
 try{await api('/api/quit',{})}catch(e){}
 document.body.innerHTML='<div style="padding:40px;font-size:16px">Take Splitter is closed. You can close this tab.</div>';path=null};$('detect').onclick=()=>detect(false);$('openBtn').onclick=open_;
document.onkeydown=e=>{if(['INPUT','SELECT'].includes(e.target.tagName)&&e.key!=='Escape')return;
 if(document.querySelector('.modal:not([hidden])'))return;const k=e.key,takesMode=mode==='takes';
 if(e.ctrlKey||e.metaKey){if(k==='z'||k==='Z'){e.preventDefault();undo()}return}
 if(k===' '){e.preventDefault();v.paused?v.play():v.pause()}
 else if((k==='n'||k==='N')&&takesMode)go(1);else if((k==='p'||k==='P')&&takesMode)go(-1);
 else if(k==='r'||k==='R'){if(sel>=0)playFrom(takes[sel].s)}
 else if(k==='ArrowRight'){e.preventDefault();seek(v.currentTime+(e.shiftKey?.2:2))}
 else if(k==='ArrowLeft'){e.preventDefault();seek(v.currentTime-(e.shiftKey?.2:2))}
 else if(k==='['&&sel>=0){snap();takes[sel].s=+Math.min(v.currentTime,takes[sel].e-.5).toFixed(2);delete takes[sel].file;changed()}
 else if(k===']'&&sel>=0){snap();takes[sel].e=+Math.max(v.currentTime,takes[sel].s+.5).toFixed(2);delete takes[sel].file;changed()}
 else if((k==='s'||k==='S')&&takesMode){const i=cur();if(i>=0){const t=takes[i],c=+v.currentTime.toFixed(2);if(c-t.s>.5&&t.e-c>.5){snap();takes.splice(i+1,0,{s:c,e:t.e});t.e=c;delete t.file;sel=anchor=i+1;save();list();render()}}}
 else if((k==='a'||k==='A')&&takesMode){const c=+v.currentTime.toFixed(2);if(cur()>=0)return msg('There is already a take here. Use S to split it.');
  let i=takes.findIndex(t=>t.s>c);if(i<0)i=takes.length;const end=Math.min(dur,c+10,takes[i]?takes[i].s:dur);
  if(end-c<.5)return msg('No room for a take here.');snap();takes.splice(i,0,{s:c,e:end});sel=anchor=i;save();list();render()}
 else if(k==='m'||k==='M')merge();
 else if(k==='Delete'||k==='Backspace'){e.preventDefault();del()}
 else if(k==='e'||k==='E')exportSel()};
// stop only when playback crosses the end, so you can press play again to hear what comes after
v.addEventListener('timeupdate',()=>{const now=v.currentTime,t=takes[sel];if($('stopEnd').checked&&!v.paused&&t&&prevT<t.e&&now>=t.e)v.pause();prevT=now});
(function tick(){if(path&&cv.isConnected)render();requestAnimationFrame(tick)})();
// New recordings saved while the app is open: look again now and then, and when the window comes back to the front.
// Not while the list is open or focused (rebuilding it would close it); the selected file stays selected.
function refreshFiles(){if(document.activeElement!==$('files')&&!document.hidden)loadFiles(false,true).catch(()=>{})}
setInterval(refreshFiles,5000);window.addEventListener('focus',refreshFiles);$('files').addEventListener('blur',refreshFiles);
document.addEventListener('visibilitychange',refreshFiles);
window.onresize=render;init();
</script></body></html>"""


class Server(ThreadingHTTPServer):
    daemon_threads = True
    # On Windows "reuse address" lets two programs share one port, so it must be off there.
    allow_reuse_address = not IS_WIN

    def server_bind(self):
        # HTTPServer.server_bind looks up the host's full name (socket.getfqdn), which can take
        # about 35 s on a Mac. The app only ever listens on 127.0.0.1, so skip it.
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]


def url_for(port):
    return f"http://127.0.0.1:{port}"


def call_app(port, path, body=None):
    """Talk to a copy of Take Splitter already running on this port (no proxy: it is local)."""
    req = urllib.request.Request(url_for(port) + path, data=None if body is None else json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=0.5) as r:
        return json.loads(r.read())


def find_running(first_port):
    for port in range(first_port, first_port + PORT_TRIES):
        try:
            if call_app(port, "/api/ping").get("app") == APP_ID:
                return port
        except (OSError, ValueError, AttributeError):
            pass
    return None


def start_server(first_port):
    for port in range(first_port, first_port + PORT_TRIES):
        try:
            return Server(("127.0.0.1", port), Handler)
        except OSError:
            pass
    raise RuntimeError(f"Ports {first_port} to {first_port + PORT_TRIES - 1} are all in use.")


def add_ffmpeg_to_path():
    """A "bin" folder inside the app or next to this file, then PATH (plus Homebrew folders on a Mac)."""
    extra = [str(BUNDLE_DIR / "bin"), str(SCRIPT_DIR / "bin")]
    path = os.environ.get("PATH", "")
    if IS_MAC:
        path = os.pathsep.join([path, "/opt/homebrew/bin", "/usr/local/bin"])
    os.environ["PATH"] = os.pathsep.join(extra + [path])
    for tool in ("ffmpeg", "ffprobe"):
        if not shutil.which(tool):
            hint = ("Mac: install Homebrew (brew.sh), then run:  brew install ffmpeg" if IS_MAC else
                    "Windows: run in a terminal:  winget install Gyan.FFmpeg   (then open a new terminal)" if IS_WIN else
                    "Linux: install ffmpeg with your package manager, e.g.  sudo apt install ffmpeg")
            raise RuntimeError(f"{tool} was not found. Take Splitter needs ffmpeg.\n{hint}\n"
                               "(Or put ffmpeg and ffprobe in a folder named 'bin' next to take_splitter.py.)")


def load_webview():
    """pywebview, if it is installed and can show the page here; otherwise None (then the browser is used)."""
    try:
        import webview
    except Exception:  # noqa: not installed (running from the source code), or broken
        return None
    if IS_WIN:
        try:
            from webview.platforms import winforms
        except Exception as e:  # noqa
            print("The app window is not available:", e)
            return None
        if winforms.renderer != "edgechromium":  # never fall back to the old Internet Explorer engine
            print("The app window needs Microsoft Edge WebView2; using the browser instead.")
            return None
    return webview


def bring_forward(window, new_video):
    """Show the window in front (a second copy of the app was started), and open the video it was given."""
    try:
        if getattr(window, "ts_minimized", False):
            window.restore()
        window.show()
        window.on_top = True  # Windows does not let a program simply take the focus
        window.on_top = False
        if new_video:
            window.evaluate_js("loadFiles(true)")
    except Exception as e:  # noqa
        print("Could not bring the window forward:", e)


def exit_now():
    """End the program at once, even if the window code or one of its threads is still holding on."""
    time.sleep(0.3)  # let cancelled exports clean up
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.flush()
        except Exception:  # noqa
            pass
    os._exit(0)


def wake_mac_event_loop():
    """On a Mac the window's event loop only stops when one more event arrives, which may never come: send one."""
    try:
        import AppKit
        from PyObjCTools import AppHelper

        def post():
            make = AppKit.NSEvent.otherEventWithType_location_modifierFlags_timestamp_windowNumber_context_subtype_data1_data2_
            event = make(getattr(AppKit, "NSEventTypeApplicationDefined", 15), AppKit.NSMakePoint(0, 0), 0, 0, 0, None, 0, 0, 0)
            AppKit.NSApplication.sharedApplication().postEvent_atStart_(event, True)

        AppHelper.callAfter(post)
    except Exception as e:  # noqa
        print("Could not wake the event loop:", e)


def run_native_window(webview, url):
    """The page in the app's own window (Edge WebView2 on Windows, WebKit on a Mac).
    Returns False if the window could not be shown, so the caller can use the browser instead."""
    global WINDOW
    window = webview.create_window("Take Splitter", url, width=1280, height=860, min_size=(820, 560),
                                   text_select=True, zoomable=True)

    def closing():
        if QUIT.is_set() or not exporting():
            return True

        def ask():  # not in the closing handler itself: that runs on the window's own thread and would freeze
            if window.create_confirmation_dialog("Take Splitter", "An export is running. Quit and cancel it?"):
                request_quit()

        threading.Thread(target=ask, daemon=True).start()
        return False

    def minimized():
        window.ts_minimized = True

    def restored():
        window.ts_minimized = False

    finished = threading.Event()

    def watch():  # Quit pressed in the page, or confirmed while exporting
        QUIT.wait()
        try:
            window.destroy()
        except Exception:  # noqa: already closed
            pass
        if IS_MAC:
            window.events.closed.wait(5)
            wake_mac_event_loop()
        if not finished.wait(5):  # last resort, so the app never stays running without a window
            print("The window code did not return; quitting.")
            exit_now()

    atexit.register(request_quit)  # Quit in the Mac menu ends the program from inside the window code
    window.events.closing += closing
    window.events.closed += request_quit
    window.events.minimized += minimized
    window.events.restored += restored
    window.events.maximized += restored
    WINDOW = window
    try:
        webview.start(watch, private_mode=False, storage_path=str(CACHE_ROOT / "webview"))
    except Exception as e:  # noqa
        if window.events.shown.is_set():
            raise
        print("Could not open the app window:", e)
        return False
    finally:
        WINDOW = None
        finished.set()
    return True


def run_control_window(url, open_browser):
    """The small window used when the app window is not available: shows it is running, reopens the page, quits."""
    import tkinter as tk
    from tkinter import messagebox

    root = tk.Tk()
    root.title("Take Splitter")
    root.resizable(False, False)
    frame = tk.Frame(root, padx=28, pady=20)
    frame.pack()
    tk.Label(frame, text="Take Splitter is running", font=("", 14, "bold")).pack()
    tk.Label(frame, text=f"It works in your web browser.\n{url}\nVersion {__version__}").pack(pady=8)

    def quit_app():
        if exporting() and not messagebox.askyesno("Take Splitter", "An export is running. Quit and cancel it?"):
            return
        request_quit()

    buttons = tk.Frame(frame)
    buttons.pack()
    tk.Button(buttons, text="Open in browser", command=open_browser, width=16).pack(side="left", padx=4)
    tk.Button(buttons, text="Quit", command=quit_app, width=10).pack(side="left", padx=4)
    root.protocol("WM_DELETE_WINDOW", quit_app)
    if IS_MAC:
        root.createcommand("::tk::mac::ReopenApplication", lambda: (root.deiconify(), open_browser()))
        root.createcommand("::tk::mac::Quit", quit_app)

    def watch():  # Quit pressed in the web page
        if QUIT.is_set():
            root.destroy()
        else:
            root.after(200, watch)

    watch()
    root.mainloop()


def fail(message, window):
    if window:
        try:
            import tkinter as tk
            from tkinter import messagebox

            root = tk.Tk()
            root.withdraw()
            messagebox.showerror("Take Splitter", message)
            root.destroy()
        except Exception:  # noqa
            pass
    sys.exit("\n" + message)


def main(argv=None):
    global INITIAL, PORT, CACHE_ROOT, OUT_OVERRIDE, WINDOW_KIND
    ap = argparse.ArgumentParser(prog="take_splitter")
    ap.add_argument("video", nargs="?")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--clear-cache", action="store_true", help="delete the playable copies (settings are kept)")
    ap.add_argument("--no-browser", action="store_true")
    ap.add_argument("--window", action=argparse.BooleanOptionalAction, default=True,
                    help="show the app in its own window (needs pywebview; otherwise the browser is used)")
    ap.add_argument("--out", help="folder for exported takes (overrides the setting in the page)")
    ap.add_argument("--data-dir", help="where to keep the cache and settings (default: system cache folder)")
    ap.add_argument("--version", action="version", version=__version__)
    a = ap.parse_args(argv)
    PORT = a.port
    if a.data_dir:
        CACHE_ROOT = Path(a.data_dir)
    if a.out:
        OUT_OVERRIDE = Path(a.out)
    if sys.stdout is None or sys.stderr is None:  # packaged app without a console
        CACHE_ROOT.mkdir(parents=True, exist_ok=True)
        sys.stdout = sys.stderr = open(CACHE_ROOT / "app.log", "w", encoding="utf-8", buffering=1)
    if a.clear_cache:
        if CACHE_ROOT.exists():
            for d in CACHE_ROOT.iterdir():
                if d.is_dir():
                    shutil.rmtree(d, ignore_errors=True)
        print("Cache cleared:", CACHE_ROOT)
        return
    video = str(Path(clean_path(a.video)).resolve()) if a.video else None

    # Only one copy at a time: if it is already running, just show it.
    running = find_running(a.port)
    if running:
        try:
            shown = call_app(running, "/api/show", {"path": video}).get("shown")
        except (OSError, ValueError):  # an older copy
            shown = False
            if video:
                try:
                    call_app(running, "/api/open", {"path": video})
                except (OSError, ValueError):
                    pass
        print("Take Splitter is already running at", url_for(running))
        if not shown and not a.no_browser:
            webbrowser.open(url_for(running))
        return

    try:
        add_ffmpeg_to_path()
        load_settings()
        purge_old_cache()
        INITIAL = video
        QUIT.clear()
        srv = start_server(a.port)
    except Exception as e:  # noqa
        fail(str(e), a.window)
    PORT = srv.server_address[1]
    url = url_for(PORT)
    print("Take Splitter running at", url, "(press Quit in the page, or Ctrl+C here, to stop)")
    print("Recordings folder:", video_dir())
    print("Exports go to:    ", out_dir())
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    def open_browser():
        webbrowser.open(url)

    try:
        webview = load_webview() if a.window else None
        WINDOW_KIND = "native"
        if not (webview and run_native_window(webview, url)):
            # No app window: use the browser, with the small control window in the packaged app.
            if not a.no_browser:
                threading.Timer(0.6, open_browser).start()
            if a.window and FROZEN:
                WINDOW_KIND = "control"
                run_control_window(url, open_browser)
            else:
                WINDOW_KIND = "none"
                while not QUIT.wait(0.5):
                    pass
    except KeyboardInterrupt:
        pass
    finally:
        request_quit()
        time.sleep(0.3)  # let the reply to "Quit" reach the page and cancelled exports clean up
        srv.shutdown()
        srv.server_close()
        if WINDOW_KIND == "native":
            exit_now()  # threads left by the window code must not keep the program running


if __name__ == "__main__":
    main()
