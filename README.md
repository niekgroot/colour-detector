# Colour Detector

A desktop app that watches a camera or video stream for a chosen colour. When enough pixels match, it saves a snapshot of the frame. It also draws a heatmap of where the colour has appeared over time.

It's a single Python file with a Tkinter interface and runs on macOS, Windows and Linux.

![Colour Detector after analysing a recorded file. Three frames with green corruption were captured; the activity log lists each with its position in the video.](screenshot.png)

## What it's for

The app looks for one specific colour, so it works best when that colour reliably shows up only when something you care about is on screen. For example:

- **Spotting a distinctive element over time:** a uniquely coloured logo, marker, overlay, light or object. Every capture is a timestamped snapshot, so you can see when and how often it appeared and, from the heatmap, where in the frame.
- **Finding video artifacts such as frame corruption:** when a decoder is missing data, for example because packets were lost or a stream is damaged, it usually fills the gaps with solid green blocks. Watching for that green catches corrupted frames as they happen and keeps a snapshot of each one. This is what the default target colour is for (see below).

### Default colour: `#008800`

The target colour starts as `#008800`, which is RGB (0, 136, 0). H.264 and most other codecs store video in YUV. When part of a frame has no data, decoders typically leave those YUV values at zero, and zero YUV converts to this flat mid green. That's why damaged or incomplete frames show green blocks or smears. With this default, the app detects missing video data out of the box. To look for something else, pick a different colour.

## Features

- **Sources:** any connected camera, an H.264 network stream (`rtsp://`, `http://`, `rtmp://`), or a recorded video file on disk. If a stream drops, the app reconnects automatically.
- **Colour matching:** enter a hex value or use the colour picker. You set a ± tolerance per RGB channel and the minimum number of matching pixels that counts as a detection.
- **Automatic captures:** every detection saves a PNG, with a cooldown so a single event doesn't fill the folder.
- **Heatmap overlay:** shows where matches have built up during the session. You can change its opacity or clear it.
- **Recent captures:** the latest snapshots appear as thumbnails. Click one to open it.
- **Session logs:** each session writes a timestamped `.log` file next to its captures.
- **Saved settings:** the target colour, thresholds, source and output folder are remembered between runs.

## Requirements

- Python 3.9 or newer, with Tkinter. Tkinter comes with the python.org installers. With Homebrew Python, run `brew install python-tk`. On Debian or Ubuntu, run `apt install python3-tk`.
- `opencv-python` and `numpy`

You don't need to install FFmpeg separately. The `opencv-python` package from pip includes its own copy of FFmpeg, which the app uses to read streams and video files. If you use an OpenCV from somewhere else, such as a Linux package manager, conda or your own build, check that it was built with FFmpeg: `python -c "import cv2; print(cv2.getBuildInformation())"` should show `FFMPEG: YES` under *Video I/O*. Without FFmpeg, cameras still work, but streams and files won't open.

## Install and run

```bash
git clone https://github.com/niekgroot/colour-detector.git
cd colour-detector
python3 -m venv .venv
source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python colour_detector_tk.py
```

On macOS, the first time you use a camera, you'll be asked to give the terminal (or Python) camera access.

## Usage

1. **Choose a source.** Under **Video Source**, pick **Camera** and select a device (use **Refresh Cameras** if one is missing). Or pick **Stream / File** and enter a stream URL or the path of a video file (see [Analysing a recorded file](#analysing-a-recorded-file)).
2. **Set the target colour.** Type a hex value and click **Apply**, or click **Open Colour Picker**.
3. **Adjust detection.** The settings are explained below.
4. Click **Start Session**. Whenever the colour is detected, a capture is saved and shown under **Recent Captures**.

### Detection settings

| Setting          | Default | Meaning |
|------------------|---------|---------|
| Tolerance ±      | 10      | How far each R, G and B value may be from the target and still match. |
| Pixel threshold  | 25000   | The minimum number of matching pixels in a frame for it to count as a detection. |
| Detection rate   | 5 fps   | How many frames per second are checked for the colour, from 1 to 120. You can change this while a session runs. Ignored for video files, where every frame is checked. |
| Capture cooldown | 1 sec   | The minimum time between two saved captures. For video files, this is measured in video time. |

How big the pixel threshold should be depends on the resolution: a 1920×1080 frame has about 2 million pixels. If you get too many captures, raise the threshold or lower the tolerance. If you get none, do the opposite.

### Analysing a recorded file

Besides live sources, the app can scan video you've already recorded, such as a captured transport stream that you want to check for corruption. Choose **Stream / File**, then click **Browse for Video File…** to pick the file. You can also type or paste its path into the field, for example:

```
/Users/you/Videos/recording.ts
C:\Users\you\Videos\recording.mp4
```

Paths copied from a terminal, with quotes or backslash escapes such as `My\ Videos`, are cleaned up automatically. If the file doesn't exist, the activity log shows *File not found* and the session doesn't start.

Any format OpenCV's FFmpeg backend can read works, including `.ts`, `.mp4`, `.mkv` and `.mov`. Click **Start Session**. Captures, the heatmap and the log work the same as for a live source, with these differences:

- **Every frame is checked.** The **Detection rate** setting is ignored, and frames are analysed as fast as they can be decoded, not in real time. For example, a 2½-minute 1080p60 recording (8,506 frames) takes about 17 seconds on an Apple M2. The *det: … fps* counter shows the analysis speed.
- **No detection is dropped.** With live sources, the app skips detections it can't keep up with. With a file, it waits until each one has been handled.
- **Timing uses the video's own timeline.** The **Capture cooldown** is measured in video time, so a 1-second cooldown means at least 1 second of video between captures, however fast the analysis runs. Each capture is labelled with its position in the video, in the log, the status bar, the capture's filename and the **Recent Captures** thumbnails, for example:
  ```
  CAPTURE [1] capture_20261221_130243_027_at_2-17.797.png  (66969 px match)  @ 2:17.797
  ```
  Positions are shown as `M:SS.mmm`, or `H:MM:SS.mmm` for recordings of an hour or more. They're measured from the start of the recording, as a media player shows them. Filenames use `-` instead of `:`, because some systems don't allow colons in filenames.
- **The session stops at the end of the file.** The log shows *End of file — N frames analysed*.

### Testing with a simulated RTSP stream

`tools/rtsp_simulator.py` serves a video file as a live RTSP stream, so you can test stream mode without a camera. The file is played in real time and loops. It's sent without re-encoding, so any artifacts in the file appear in the stream exactly as they are.

It needs [ffmpeg](https://ffmpeg.org/) and [MediaMTX](https://github.com/bluenviron/mediamtx), a small RTSP server. On macOS:

```bash
brew install ffmpeg mediamtx
```

On Windows and Linux, download MediaMTX from its [releases page](https://github.com/bluenviron/mediamtx/releases) and put it on your `PATH`.

Then run the simulator:

```bash
python tools/rtsp_simulator.py /path/to/video.ts
```

It prints the stream URL, `rtsp://127.0.0.1:8554/stream` by default. In Colour Detector, choose **Stream / File**, enter that URL and click **Start Session**. Press Ctrl+C in the terminal to stop the simulator.

| Option | Meaning |
|---|---|
| `--port 8555` | Use a different RTSP port. The default is 8554. |
| `--path cam1` | Use a different stream path. The URL becomes `rtsp://127.0.0.1:8554/cam1`. |
| `--no-loop` | Play the file once instead of looping. |
| `--outage-every 30 --outage-length 8` | Take the stream offline for 8 seconds, every 30 seconds, to test how the app reconnects. |

The simulator starts its own MediaMTX with a temporary, RTSP-only configuration, so it won't affect a MediaMTX install you already use.

## Output

By default, captures and session logs are saved in a `logs` folder next to `colour_detector_tk.py`, which is created if it doesn't exist. Click **Browse…** under **Output Folder** to choose a different folder. Your choice is remembered next time.

```
colour-detector/
├── colour_detector_tk.py
├── settings.json
└── logs/
    ├── session_20261221_120000.log         # one log per session
    ├── capture_20261221_120005_123.png     # one PNG per capture (camera or stream)
    └── capture_20261221_120010_456_at_2-17.797.png   # from a file: includes video position
```

`settings.json` (the saved settings, written when you close the app) is always kept next to `colour_detector_tk.py`.

The `logs` folder, and captures and logs anywhere in the repo, are listed in `.gitignore`, so they aren't committed.

## How it works

A background thread reads frames from the source using OpenCV. At the chosen detection rate, it runs `cv2.inRange` on each frame to find pixels within the tolerance of the target colour, and counts them. If the count reaches the pixel threshold, the matches are added to the heatmap and the frame goes to the interface thread, which saves the capture as long as the cooldown has passed. The interface scales each frame to fit the window and blends in the heatmap before showing it.
