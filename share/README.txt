TAKE SPLITTER
=============
You record one long video repeating an exercise. Take Splitter finds the takes,
lets you jump from one to the next, and exports the one you pick as an MP4 you
can upload. You choose the take: there is no scoring and no AI.

Everything runs on your own computer. Nothing is uploaded, no account, no
internet needed. Free to use and share. Provided as is, without warranty.
Windows version tested; Mac and Linux versions written but less tested
(feedback welcome).


WHAT YOU NEED (one-time setup)
------------------------------
1. Python 3  (a free program; Take Splitter is a Python script)
2. ffmpeg    (a free program that cuts and converts video)

WINDOWS
  1. Python: download from https://www.python.org/downloads/ and install.
     On the first screen tick "Add python.exe to PATH".
  2. ffmpeg: open the Start menu, type "cmd", press Enter, and paste:
         winget install Gyan.FFmpeg
     Then close that window.
  3. Unzip this folder anywhere, double-click  Start-Windows.bat
     (if Windows says "protected your PC": More info -> Run anyway).

MAC
  1. Python: open Terminal (Cmd+Space, type "Terminal", Enter) and type
         python3 --version
     If it prints a version, you are done. If macOS offers to install the
     "command line developer tools", accept (a few minutes). Or download
     Python from https://www.python.org/downloads/
  2. ffmpeg: install Homebrew first (copy the one-line command from
     https://brew.sh and paste it in Terminal), then run:
         brew install ffmpeg
  3. Unzip this folder anywhere, then double-click  Start-Mac.command
     - First time, macOS may say it cannot be opened because it is from the
       internet. Close that message, open System Settings > Privacy &
       Security, scroll down and click "Open Anyway". (On macOS 14 or older:
       right-click the file and choose Open.)
     - If macOS asks whether Terminal may access your Movies (or Desktop,
       Downloads) folder, click OK.
     - If double-clicking does not work at all: in Terminal type  cd  followed
       by a space, drag this folder into the Terminal window, press Enter, and
       then type:   python3 take_splitter.py

LINUX
  Install python3 and ffmpeg with your package manager, then run
      python3 take_splitter.py

OPTIONAL: ITS OWN WINDOW
  Take Splitter opens in your web browser. To have it in its own window
  instead, install pywebview once (Windows: python, Mac: python3):
      python -m pip install pywebview

No Homebrew or winget? Any ffmpeg download works if you put the files
"ffmpeg" and "ffprobe" (ffmpeg.exe and ffprobe.exe on Windows) in a folder
named "bin" next to take_splitter.py.


USING IT
--------
Your web browser opens at http://127.0.0.1:8765 (the address only works on
your own computer), or the app's own window if pywebview is installed. Press
"? Help" in the page any time.

1. Pick your recording in the list at the top, press Open. First time takes up
   to a minute. If the list is empty or your video is elsewhere: press
   "Folders" and choose the folder where you keep your recordings, or press
   "Open other file...".
2. Green blocks on the timeline are takes, found from the pauses between them.
   Click a take in the list, or press N / P for next / previous. R replays it.
3. Wrong number of takes? Change "pause", "drop" or "min take" and press
   Detect, or fix by hand: drag a take's edge, [ ] set start/end at the
   playhead, S split, A add. Too many takes? Delete the ones you don't want,
   or Merge takes into one (Shift+click in the list selects several). Dragging
   an edge onto the next take joins them too. Undo (Ctrl or Cmd + Z) puts
   things back.
4. Select the take you like, type a name, press Export (or E). A progress bar
   shows how far it is. The MP4 is named after what you typed (or after the
   video) and saved in your export folder (default: a "Takes" folder inside your
   recordings folder; change it under "Folders"). "Show in folder" opens it.

Want the whole video, just cutting a bit off the start and end?
  Press "Whole video (trim ends)", drag the two blue bars, check with "Play
  start" and "Play end", then Export. Your takes are kept.

Recording with several audio tracks (for example OBS)?
  If a backing track plays all the time, pauses in your playing are hidden in
  the full mix. Record your instrument on its own track as well, and choose
  that track under "Detect takes from audio track". Tick the tracks you want
  to hear in the exported file (normally 1 = full mix).

Keys: Space play/pause, N/P next/previous take, R replay take, Left/Right arrows
2 s (Shift 0.2 s), [ and ] set start/end here, S split, A add take, M merge,
Del delete, Ctrl/Cmd+Z undo, E export.


GOOD TO KNOW
------------
- The exported file is H.264 + AAC MP4 at the original size; choose 1080p or
  720p in the page if the file is too big for the place you upload to.
- It keeps a working copy of each video you open in a cache folder (about the
  size of the video, deleted after 14 days unused). To delete everything now:
      python3 take_splitter.py --clear-cache      (Windows: python ...)
- Your take markers are saved per video, so you can come back later.
- To stop: close the black/terminal window.
- Videos in unusual formats (for example iPhone HEVC) are converted first,
  which can take a few minutes the first time.
