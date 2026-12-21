# Colour Detector

A desktop app that watches a camera or video stream for a chosen colour. When enough pixels match, it saves a snapshot of the frame. It also draws a heatmap of where the colour has appeared over time.

It's a single Python file with a Tkinter interface and runs on macOS, Windows and Linux.

## Features

- **Sources:** any connected camera, or an H.264 network stream (`rtsp://`, `http://`, `rtmp://`). If a stream drops, the app reconnects automatically.
- **Colour matching:** enter a hex value or use the colour picker. You set a ± tolerance per RGB channel and the minimum number of matching pixels that counts as a detection.
- **Automatic captures:** every detection saves a PNG, with a cooldown so a single event doesn't fill the folder.
- **Heatmap overlay:** shows where matches have built up during the session. You can change its opacity or clear it.
- **Recent captures:** the latest snapshots appear as thumbnails. Click one to open it.
- **Session logs:** each session writes a timestamped `.log` file next to its captures.
- **Saved settings:** the target colour, thresholds, source and output folder are remembered between runs.

## Requirements

- Python 3.9 or newer, with Tkinter. Tkinter comes with the python.org installers. With Homebrew Python, run `brew install python-tk`. On Debian or Ubuntu, run `apt install python3-tk`.
- `opencv-python` and `numpy`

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

1. **Choose a source.** Under **Video Source**, pick **Camera** and select a device (use **Refresh Cameras** if one is missing). Or pick **H.264 Stream** and enter a stream URL.
2. **Set the target colour.** Type a hex value and click **Apply**, or click **Open Colour Picker**.
3. **Adjust detection.** The settings are explained below.
4. Click **Start Session**. Whenever the colour is detected, a capture is saved and shown under **Recent Captures**.

### Detection settings

| Setting          | Default | Meaning |
|------------------|---------|---------|
| Tolerance ±      | 10      | How far each R, G and B value may be from the target and still match. |
| Pixel threshold  | 25000   | The minimum number of matching pixels in a frame for it to count as a detection. |
| Detection rate   | 5 fps   | How many frames per second are checked for the colour. You can change this while a session runs. |
| Capture cooldown | 1 sec   | The minimum time between two saved captures. |

How big the pixel threshold should be depends on the resolution: a 1920×1080 frame has about 2 million pixels. If you get too many captures, raise the threshold or lower the tolerance. If you get none, do the opposite.

### Testing with a video file

You don't need a camera or stream to try the app. Choose **H.264 Stream** and enter the path to a local video file, such as `/path/to/clip.ts` or `clip.mp4`. The file plays faster than real time. When it reaches the end, the app treats that as a dropped stream and starts the file again after a few seconds.

## Output

By default, everything is saved to `~/ColourDetector/`. Click **Browse…** under **Output Folder** to choose a different folder.

```
~/ColourDetector/
├── settings.json                       # saved settings
├── session_20261221_120000.log         # one log per session
└── capture_20261221_120005_123.png     # one PNG per capture
```

## How it works

A background thread reads frames from the source using OpenCV. At the chosen detection rate, it runs `cv2.inRange` on each frame to find pixels within the tolerance of the target colour, and counts them. If the count reaches the pixel threshold, the matches are added to the heatmap and the frame goes to the interface thread, which saves the capture as long as the cooldown has passed. The interface scales each frame to fit the window and blends in the heatmap before showing it.
