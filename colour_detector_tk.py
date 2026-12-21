"""
Colour Detector - Camera Colour Detection & Capture Tool
Requires: pip install opencv-python numpy
(tkinter is included with standard Python)

Works on Windows, macOS, and Linux.
"""

import sys
import os
import re
import platform
import threading
import time
import queue
from datetime import datetime
from tkinter import (
    Tk, Frame, Label, Button, Entry, Text, Scrollbar,
    StringVar, IntVar, OptionMenu, Canvas, filedialog,
    colorchooser, END, WORD, RIGHT, Y, BOTH, LEFT, TOP,
    BOTTOM, X, FLAT, SUNKEN, RAISED, NW, CENTER
)
import tkinter as tk
import tkinter.ttk as ttk
import cv2
import numpy as np

# ─────────────────────────────────────────────
#  Platform detection
# ─────────────────────────────────────────────
IS_WINDOWS = platform.system() == "Windows"
IS_MAC     = platform.system() == "Darwin"
CAM_BACKEND = (cv2.CAP_DSHOW       if IS_WINDOWS else
               cv2.CAP_AVFOUNDATION if IS_MAC     else
               cv2.CAP_V4L2)

# Folder containing this script: settings location
APP_DIR = os.path.dirname(os.path.abspath(__file__))
# Default output folder for captures and session logs: ./logs next to this script
DEFAULT_SAVE_DIR = os.path.join(APP_DIR, "logs")

# ─────────────────────────────────────────────
#  Colour palette
# ─────────────────────────────────────────────
BG       = "#0e1117"
PANEL    = "#161b27"
CARD     = "#1c2333"
BORDER   = "#2d3748"
ACCENT   = "#00e5ff"
TEXT     = "#e2e8f0"
MUTED    = "#64748b"
SUCCESS  = "#10b981"
WARNING  = "#f59e0b"
DANGER   = "#ef4444"
FONT_SANS  = ("Segoe UI", 10)           # Windows; falls back gracefully on macOS/Linux
FONT_BOLD  = ("Segoe UI", 10, "bold")
FONT_LG    = ("Segoe UI", 13, "bold")
FONT_SM    = ("Segoe UI", 9)
FONT_MONO  = ("Consolas", 10)          # keep mono only where code/values are shown
BTN_FG     = "#c8d6e5"                 # brighter than TEXT for button labels
BTN_HOVER  = "#253047"


# ─────────────────────────────────────────────
#  Camera / Stream worker thread
# ─────────────────────────────────────────────
class CameraWorker(threading.Thread):
    def __init__(self, source, frame_q, detect_q):
        """
        source: int  → local camera index
                str  → H.264 stream URL (rtsp://, http://, etc.) or video file path
        """
        super().__init__(daemon=True)
        self.source        = source
        # Local file: check every frame, wait for the UI rather than drop
        # detections, and finish at end of file instead of reconnecting
        self.is_file       = isinstance(source, str) and "://" not in source
        self.frame_q       = frame_q
        self.detect_q      = detect_q
        self.target_rgb       = (255, 0, 0)
        self.tolerance        = 10
        self.threshold_pixels = 10    # minimum matching pixel count to trigger
        self.detection_fps    = 5
        self.heatmap_enabled   = True
        self.heatmap_opacity   = 0.6
        self.clear_accumulator = False
        self._acc_snapshot     = None   # latest accumulator copy for UI to read
        self.detections_run    = 0      # detection passes run (UI derives rate)
        self.running       = False
        self.cap           = None

    # Reconnect settings (stream only)
    RECONNECT_DELAY     = 5    # seconds between reconnect attempts
    MAX_FAIL_FRAMES     = 30   # consecutive failed reads before declaring stream lost
    MAX_RECONNECT_TRIES = 0    # 0 = retry forever

    def _open_cap(self):
        """Open and return a VideoCapture for the configured source."""
        is_stream = isinstance(self.source, str)
        if is_stream:
            cap = cv2.VideoCapture(self.source, cv2.CAP_FFMPEG)
        else:
            cap = cv2.VideoCapture(self.source, CAM_BACKEND)
            cap.set(cv2.CAP_PROP_FRAME_WIDTH,  1280)
            cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 720)
        return cap, is_stream

    def _signal(self, kind, msg=""):
        """Send a status sentinel to the detect queue for the UI to handle."""
        # Never block the capture loop if the UI is behind: drop the message
        try:
            self.detect_q.put_nowait((kind, msg))
        except queue.Full:
            pass

    def _put_file_item(self, item):
        """File sources only: wait for queue space so nothing is dropped."""
        while self.running:
            try:
                self.detect_q.put(item, timeout=0.1)
                return
            except queue.Full:
                pass

    def run(self):
        self.cap, is_stream = self._open_cap()

        if not self.cap.isOpened():
            self._signal("ERROR", f"Could not open source: {self.source}")
            return

        self.running     = True
        next_detect_time = 0.0   # when the next rate-limited detection is due
        fail_count       = 0
        reconnect_try    = 0
        accumulator      = None
        stream_info_sent = False
        frame_times      = []   # timestamps of first few frames for fps measurement

        while self.running:
            ret, frame = self.cap.read()

            if not ret:
                if not is_stream:
                    time.sleep(0.01)
                    continue

                # ── Stream read failure ───────────────────────────
                fail_count += 1
                if fail_count < self.MAX_FAIL_FRAMES:
                    if not self.is_file:
                        time.sleep(0.1)
                    continue

                if self.is_file:
                    self._put_file_item(("FILE_DONE",
                        f"End of file — {self.detections_run} frames analysed."))
                    break

                # Declared lost — begin reconnect cycle
                self.cap.release()
                reconnect_try += 1

                if self.MAX_RECONNECT_TRIES and reconnect_try > self.MAX_RECONNECT_TRIES:
                    self._signal("ERROR",
                        f"Stream lost after {reconnect_try-1} reconnect attempt(s). Giving up.")
                    break

                self._signal("RECONNECTING",
                    f"Stream lost — reconnect attempt {reconnect_try} "
                    f"in {self.RECONNECT_DELAY}s…")

                # Wait with interruptible sleep so stop() works cleanly
                deadline = time.time() + self.RECONNECT_DELAY
                while self.running and time.time() < deadline:
                    remaining = int(deadline - time.time()) + 1
                    self._signal("RECONNECT_TICK", str(remaining))
                    time.sleep(1)

                if not self.running:
                    break

                self._signal("RECONNECT_TICK", "Connecting…")
                self.cap, _ = self._open_cap()

                if self.cap.isOpened():
                    fail_count = 0
                    reconnect_try = 0
                    self._signal("RECONNECTED", "Stream reconnected.")
                else:
                    # Will loop back and trigger another reconnect cycle
                    fail_count = self.MAX_FAIL_FRAMES
                continue

            # Successful frame
            fail_count = 0
            rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)

            # Report actual resolution after first real frame;
            # measure fps from frame timing if driver doesn't report it
            if not stream_info_sent:
                h_f, w_f = frame.shape[:2]
                frame_times.append(time.time())
                fps = self.cap.get(cv2.CAP_PROP_FPS)
                if fps > 0:
                    stream_info_sent = True
                    self._signal("STREAM_INFO", f"{w_f}x{h_f} @ {fps:.4g} fps")
                elif len(frame_times) >= 10:
                    # Enough frames to estimate — use median interval
                    stream_info_sent = True
                    intervals = [frame_times[i+1] - frame_times[i]
                                 for i in range(len(frame_times) - 1)]
                    avg_interval = sum(intervals) / len(intervals)
                    measured_fps = round(1.0 / avg_interval) if avg_interval > 0 else 0
                    fps_str = f"~{measured_fps} fps (measured)" if measured_fps > 0 else "fps unknown"
                    self._signal("STREAM_INFO", f"{w_f}x{h_f} @ {fps_str}")

            # Push raw frame for display — UI thread handles heatmap blending
            if self.frame_q.qsize() < 2:
                self.frame_q.put(rgb)

            # ── Colour detection (rate-limited to detection_fps; ──
            # ── every frame for file sources)                    ──
            now = time.time()
            detect_interval = 1.0 / max(1, self.detection_fps)
            if self.is_file or now >= next_detect_time:
                # Fixed schedule: the next check is due one interval after this
                # one was due (not after it ran), so frame-timing jitter doesn't
                # push checks back a frame. Frames that arrive bunched up can
                # catch up; after a real stall (e.g. a reconnect) the schedule
                # restarts rather than bursting through the backlog.
                next_detect_time += detect_interval
                if next_detect_time < now - 0.25:
                    next_detect_time = now + detect_interval
                self.detections_run += 1
                r, g, b = self.target_rgb
                t       = self.tolerance
                lower        = np.array([max(0,r-t), max(0,g-t), max(0,b-t)], dtype=np.uint8)
                upper        = np.array([min(255,r+t), min(255,g+t), min(255,b+t)], dtype=np.uint8)
                mask         = cv2.inRange(rgb, lower, upper)
                match_pixels = cv2.countNonZero(mask)

                # Accumulate heatmap only on threshold-passing frames
                if match_pixels >= self.threshold_pixels:
                    if accumulator is None:
                        accumulator = np.zeros(frame.shape[:2], dtype=np.float32)
                    if self.clear_accumulator:
                        accumulator[:]         = 0
                        self.clear_accumulator = False
                    cv2.accumulate(mask, accumulator)   # in place; same as += mask
                    # UI reads this snapshot for rendering
                    self._acc_snapshot = accumulator.copy()

                    if self.is_file:
                        # Include the frame's position in the video (ms)
                        video_ms = self.cap.get(cv2.CAP_PROP_POS_MSEC)
                        self._put_file_item((rgb.copy(), match_pixels, video_ms))
                    elif self.detect_q.qsize() < 2:
                        try:
                            self.detect_q.put_nowait((rgb.copy(), match_pixels))
                        except queue.Full:
                            pass
                elif self.clear_accumulator:
                    accumulator            = None
                    self._acc_snapshot     = None
                    self.clear_accumulator = False

        if self.cap:
            self.cap.release()

    def stop(self):
        self.running = False


# ─────────────────────────────────────────────
#  Helpers
# ─────────────────────────────────────────────
def hex_to_rgb(h):
    h = h.lstrip("#")
    return tuple(int(h[i:i+2], 16) for i in (0, 2, 4))

def normalise_source(raw):
    """
    Clean up a stream URL or file path typed/pasted into the source field.
    URLs (anything with "://") are returned as-is apart from trimming.
    For file paths: strip surrounding quotes, undo shell escapes such as
    "\\ " and "\\~" (macOS/Linux only; backslash is the separator on Windows),
    and expand a leading "~".
    """
    s = raw.strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in "'\"":
        s = s[1:-1].strip()
    if "://" in s:
        return s
    if not IS_WINDOWS:
        s = re.sub(r"\\(.)", r"\1", s)
    return os.path.expanduser(s)

def format_video_time(ms):
    """Video position as M:SS.mmm, or H:MM:SS.mmm for an hour or more."""
    total_ms = int(round(ms))
    h, rem  = divmod(total_ms, 3_600_000)
    m, rem  = divmod(rem, 60_000)
    s, msec = divmod(rem, 1000)
    return f"{h}:{m:02d}:{s:02d}.{msec:03d}" if h else f"{m}:{s:02d}.{msec:03d}"

def make_frame(parent, bg=PANEL, bd=1, relief=FLAT, padx=8, pady=8):
    return Frame(parent, bg=bg, bd=bd, relief=relief,
                 padx=padx, pady=pady, highlightbackground=BORDER,
                 highlightthickness=1)

def label(parent, text, fg=TEXT, font=FONT_SANS, bg=PANEL, **kw):
    return Label(parent, text=text, fg=fg, font=font, bg=bg, **kw)

def styled_button(parent, text, command, fg=BTN_FG, bg="#253047",
                  active_bg="#2e3d56", width=None, font=FONT_BOLD):
    """
    Label-based button — tk.Button ignores bg/fg on Windows (system theme override).
    Labels always honour background colour, so we simulate a button with bindings.
    """
    lbl = Label(
        parent, text=text, fg=fg, bg=bg,
        font=font, cursor="hand2",
        padx=10, pady=6, anchor=CENTER,
    )
    if width:
        lbl.config(width=width)

    def on_enter(e):  lbl.config(bg=active_bg, fg="#ffffff")
    def on_leave(e):  lbl.config(bg=bg, fg=fg)
    def on_press(e):  lbl.config(bg="#1a2840")
    def on_release(e):
        lbl.config(bg=active_bg, fg="#ffffff")
        command()

    lbl.bind("<Enter>",          on_enter)
    lbl.bind("<Leave>",          on_leave)
    lbl.bind("<ButtonPress-1>",  on_press)
    lbl.bind("<ButtonRelease-1>",on_release)
    return lbl

def section_label(parent, text, bg=PANEL):
    f = Frame(parent, bg=bg)
    Label(f, text=text, fg=ACCENT, font=FONT_BOLD, bg=bg,
          anchor="w").pack(side=LEFT)
    Frame(f, bg=BORDER, height=1).pack(side=LEFT, fill=X, expand=True, padx=(6,0))
    return f


# ─────────────────────────────────────────────
#  Main Application
# ─────────────────────────────────────────────
class ColourDetectorApp:
    def __init__(self, root):
        self.root = root
        self.root.title("Colour Detector  //  Camera Vision Tool")
        self.root.configure(bg=BG)
        self.root.minsize(1200, 760)

        # Style ttk widgets for dark theme
        style = ttk.Style()
        style.theme_use("clam")
        style.configure("TCombobox",
                         fieldbackground="#253047", background="#253047",
                         foreground=BTN_FG, selectbackground="#2e3d56",
                         selectforeground="#ffffff", arrowcolor=BTN_FG,
                         bordercolor=BORDER, lightcolor=BORDER, darkcolor=BORDER)
        style.map("TCombobox",
                  fieldbackground=[("readonly", "#253047")],
                  foreground=[("readonly", BTN_FG)])
        style.configure("TSpinbox",
                         fieldbackground=CARD, background=CARD,
                         foreground=TEXT, arrowcolor=BTN_FG,
                         bordercolor=BORDER, lightcolor=BORDER, darkcolor=BORDER)

        self.worker          = None
        self.frame_q         = queue.Queue(maxsize=3)
        self.detect_q        = queue.Queue(maxsize=3)
        self.session_active  = False
        self.save_dir        = DEFAULT_SAVE_DIR
        self.log_file        = None
        self.last_capture_ts = 0.0
        self.last_capture_video_s = None   # file sources: video time (s) of last capture
        self.capture_count   = 0
        self.target_hex      = "#008800"
        self.target_rgb      = (0, 136, 0)
        self.camera_list     = []

        # Tkinter vars
        self.hex_var        = StringVar(value=self.target_hex)
        self.tol_var        = IntVar(value=10)
        self.thresh_var     = IntVar(value=25000)
        self.cooldown_var   = IntVar(value=1)
        self.detect_fps_var = IntVar(value=5)
        self.camera_var     = StringVar()
        self.source_mode    = StringVar(value="camera")   # "camera" or "stream"
        self.stream_url_var = StringVar(value="")
        self.status_var     = StringVar(value="IDLE")
        self.detect_var    = StringVar(value="No detection")
        self.match_var     = StringVar(value="")
        self.capture_var   = StringVar(value="Captures: 0")
        self.savedir_var   = StringVar(value=self.save_dir)
        self.heatmap_var   = tk.BooleanVar(value=True)
        self.heatmap_opacity_var = IntVar(value=60)   # percentage, 10–100
        self.fps_var       = StringVar(value="")
        self.det_fps_var   = StringVar(value="")

        os.makedirs(self.save_dir, exist_ok=True)
        self._build_ui()
        self._carousel_render()
        self._load_config()
        # UI-side heatmap render cache (rebuilt only on new accumulator snapshot)
        self._ui_heat_overlay    = None   # uint8 RGB full-frame overlay
        self._ui_det_mask        = None
        self._ui_inv_mask        = None
        self._ui_last_acc_id     = None
        self._ui_heat_size       = None   # (nw, nh) at which overlay was built
        self._kept_acc           = None   # heatmap kept after a session stops
        self._last_frame         = None   # last raw frame shown (for redraws when idle)
        self._fps_frame_times    = []     # timestamps of recently displayed frames
        self._fps_last_update    = 0.0
        self._det_last_runs      = 0      # worker.detections_run at last rate update
        self._det_last_update    = 0.0
        # Apply restored values to UI elements that need explicit refresh
        self._apply_hex()
        self._set_source_mode(self._pending_source_mode)
        self._enumerate_cameras()
        self._poll_frames()
        self._poll_detections()
        self._log("Settings restored.", ACCENT)

        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

    # ── UI Construction ───────────────────────
    def _build_ui(self):
        # ── Top header bar ────────────────────
        header = Frame(self.root, bg=PANEL, pady=10, padx=16,
                       highlightbackground=BORDER, highlightthickness=1)
        header.pack(fill=X, side=TOP)

        Label(header, text="◈  COLOUR DETECTOR", fg=ACCENT,
              font=("Segoe UI", 15, "bold"), bg=PANEL).pack(side=LEFT)

        self.status_dot_lbl = Label(header, text="●", fg=MUTED,
                                    font=("Segoe UI", 18), bg=PANEL)
        self.status_dot_lbl.pack(side=RIGHT, padx=(0, 4))
        Label(header, textvariable=self.status_var, fg=MUTED,
              font=("Segoe UI", 10, "bold"), bg=PANEL).pack(side=RIGHT, padx=(0, 12))

        # ── Main body ─────────────────────────
        body = Frame(self.root, bg=BG)
        body.pack(fill=BOTH, expand=True, padx=12, pady=10)

        # Left: video + log
        left = Frame(body, bg=BG)
        left.pack(side=LEFT, fill=BOTH, expand=True)

        # Video canvas
        self.canvas = Canvas(left, bg="#050709", width=820, height=480,
                             highlightbackground=BORDER, highlightthickness=1,
                             bd=0)
        self.canvas.pack(fill=BOTH, expand=True)
        self.canvas_image_id = None
        self._no_feed_text = self.canvas.create_text(
            410, 240, text="[ NO VIDEO FEED ]",
            fill=MUTED, font=("Segoe UI", 14, "bold")
        )

        # Detection status bar
        det_bar = Frame(left, bg=BG, pady=4)
        det_bar.pack(fill=X)
        Label(det_bar, textvariable=self.detect_var, fg=MUTED,
              font=FONT_SANS, bg=BG).pack(side=LEFT)
        Label(det_bar, textvariable=self.match_var, fg=ACCENT,
              font=FONT_BOLD, bg=BG).pack(side=RIGHT, padx=(0,4))
        Label(det_bar, textvariable=self.capture_var, fg=MUTED,
              font=FONT_SANS, bg=BG).pack(side=RIGHT, padx=(0,20))
        Label(det_bar, textvariable=self.fps_var, fg=MUTED,
              font=FONT_SANS, bg=BG).pack(side=RIGHT, padx=(0,8))
        Label(det_bar, textvariable=self.det_fps_var, fg=ACCENT,
              font=FONT_SANS, bg=BG).pack(side=RIGHT, padx=(0,16))

        # Heatmap controls bar
        heat_bar = Frame(left, bg=BG, pady=2)
        heat_bar.pack(fill=X)

        self.heatmap_toggle_btn = self._make_toggle_btn(
            heat_bar, "  Heatmap", self.heatmap_var, self._on_heatmap_toggle
        )
        self.heatmap_toggle_btn.pack(side=LEFT, padx=(0, 10))

        Label(heat_bar, text="Opacity:", fg=MUTED, font=FONT_SM, bg=BG).pack(side=LEFT)
        self.opacity_slider = tk.Scale(
            heat_bar, from_=10, to=100, orient="horizontal",
            variable=self.heatmap_opacity_var, command=self._on_opacity_change,
            bg=BG, fg=TEXT, troughcolor=CARD, activebackground=ACCENT,
            highlightthickness=0, bd=0, length=140, sliderlength=14,
            font=FONT_SM, showvalue=False
        )
        self.opacity_slider.pack(side=LEFT)
        self.opacity_pct_label = Label(heat_bar, text="60%", fg=MUTED,
                                       font=FONT_SM, bg=BG, width=4)
        self.opacity_pct_label.pack(side=LEFT)

        styled_button(heat_bar, "Clear Heatmap", self._clear_heatmap).pack(side=LEFT, padx=(10,0))

        # ── Recent Captures Carousel ──────────
        carousel_frame = make_frame(left, bg=PANEL, pady=6)
        carousel_frame.pack(fill=X, pady=(6, 0))

        carousel_header = Frame(carousel_frame, bg=PANEL)
        carousel_header.pack(fill=X, pady=(0, 6))
        section_label(carousel_frame, "RECENT CAPTURES", bg=PANEL).pack(fill=X, pady=(0,6))

        self.carousel_container = Frame(carousel_frame, bg=PANEL)
        self.carousel_container.pack(fill=X)

        # Nav row
        nav_row = Frame(carousel_frame, bg=PANEL)
        nav_row.pack(fill=X, pady=(4, 0))
        self.btn_carousel_prev = styled_button(nav_row, "◀  Prev", self._carousel_prev, bg=CARD)
        self.btn_carousel_prev.pack(side=LEFT)
        self.carousel_pos_label = Label(nav_row, text="", fg=MUTED, font=FONT_SM, bg=PANEL)
        self.carousel_pos_label.pack(side=LEFT, padx=8)
        self.btn_carousel_next = styled_button(nav_row, "Next  ▶", self._carousel_next, bg=CARD)
        self.btn_carousel_next.pack(side=LEFT)
        styled_button(nav_row, "Clear", self._carousel_clear, bg=CARD).pack(side=RIGHT)

        # Thumbnail slots (5 visible at once)
        THUMB_W, THUMB_H = 140, 90
        self.carousel_slots  = []
        self.carousel_labels = []
        for i in range(5):
            slot = Frame(self.carousel_container, bg=CARD,
                         highlightbackground=BORDER, highlightthickness=1)
            slot.pack(side=LEFT, padx=(0, 4))
            c = Canvas(slot, width=THUMB_W, height=THUMB_H, bg="#050709",
                       highlightthickness=0, bd=0, cursor="hand2")
            c.pack()
            ts_lbl = Label(slot, text="", fg=MUTED, font=("Segoe UI", 7),
                           bg=CARD, width=18)
            ts_lbl.pack()
            self.carousel_slots.append(c)
            self.carousel_labels.append(ts_lbl)

        # Internal carousel state
        self._carousel_images   = []   # list of (filepath, timestamp_str, PhotoImage)
        self._carousel_offset   = 0    # index of leftmost visible slot
        self._carousel_selected = None
        self._THUMB_W = THUMB_W
        self._THUMB_H = THUMB_H

        # Activity log
        log_frame = make_frame(left, bg=PANEL, pady=6)
        log_frame.pack(fill=X, pady=(6, 0))

        section_label(log_frame, "ACTIVITY LOG", bg=PANEL).pack(fill=X, pady=(0,4))

        txt_frame = Frame(log_frame, bg=PANEL)
        txt_frame.pack(fill=X)

        self.log_box = Text(
            txt_frame, height=8, bg="#0a0d14", fg="#a0aec0",
            font=("Segoe UI", 9), relief=FLAT, bd=0, wrap=WORD,
            insertbackground=ACCENT, state="disabled",
            highlightbackground=BORDER, highlightthickness=1,
        )
        sb = Scrollbar(txt_frame, command=self.log_box.yview, bg=PANEL, troughcolor=CARD)
        self.log_box.configure(yscrollcommand=sb.set)
        sb.pack(side=RIGHT, fill=Y)
        self.log_box.pack(fill=X)

        log_btns = Frame(log_frame, bg=PANEL)
        log_btns.pack(fill=X, pady=(4,0))
        styled_button(log_btns, "Clear Log", self._clear_log, bg=CARD).pack(side=RIGHT, padx=4)
        styled_button(log_btns, "Open Save Folder", self._open_save_folder, bg=CARD).pack(side=RIGHT)

        # ── Right: controls ───────────────────
        right = Frame(body, bg=BG, width=300)
        right.pack(side=RIGHT, fill=Y, padx=(12, 0))
        right.pack_propagate(False)

        # Source section (Camera or Stream)
        src_frame = make_frame(right)
        src_frame.pack(fill=X, pady=(0, 8))
        section_label(src_frame, "VIDEO SOURCE", bg=PANEL).pack(fill=X, pady=(0,6))

        # Mode toggle row
        mode_row = Frame(src_frame, bg=PANEL)
        mode_row.pack(fill=X, pady=(0, 6))
        def make_mode_btn(parent, text, mode):
            lbl = Label(parent, text=text, relief=FLAT,
                        font=("Segoe UI", 10, "bold"), padx=8, pady=5, cursor="hand2",
                        bg=ACCENT if mode == "camera" else "#253047",
                        fg=BG     if mode == "camera" else BTN_FG)
            lbl.bind("<ButtonRelease-1>", lambda e, m=mode: self._set_source_mode(m))
            lbl.bind("<Enter>", lambda e, l=lbl, m=mode: l.config(
                bg="#00b8cc" if self.source_mode.get() == m else "#2e3d56"))
            lbl.bind("<Leave>", lambda e, l=lbl, m=mode: l.config(
                bg=ACCENT if self.source_mode.get() == m else "#253047",
                fg=BG     if self.source_mode.get() == m else BTN_FG))
            return lbl

        self.btn_mode_cam    = make_mode_btn(mode_row, "Camera",       "camera")
        self.btn_mode_stream = make_mode_btn(mode_row, "Stream / File", "stream")
        self.btn_mode_cam.pack(side=LEFT, fill=X, expand=True, padx=(0,2))
        self.btn_mode_stream.pack(side=LEFT, fill=X, expand=True, padx=(2,0))

        # Camera sub-panel
        self.cam_panel = Frame(src_frame, bg=PANEL)
        self.cam_panel.pack(fill=X)
        label(self.cam_panel, "Connected Cameras:", bg=PANEL).pack(anchor="w")
        self.cam_combo_widget = ttk.Combobox(
            self.cam_panel, textvariable=self.camera_var,
            state="readonly", font=FONT_SANS
        )
        self.cam_combo_widget.pack(fill=X, pady=4)
        styled_button(self.cam_panel, "↺  Refresh Cameras", self._enumerate_cameras).pack(fill=X)

        # Stream sub-panel (hidden by default)
        self.stream_panel = Frame(src_frame, bg=PANEL)
        label(self.stream_panel, "Stream URL or video file:", bg=PANEL).pack(anchor="w")
        self.stream_entry = Entry(
            self.stream_panel, textvariable=self.stream_url_var,
            bg=CARD, fg=TEXT, relief=FLAT, insertbackground=ACCENT,
            font=FONT_SANS, highlightbackground=BORDER, highlightthickness=1
        )
        self.stream_entry.pack(fill=X, pady=4)
        styled_button(self.stream_panel, "Browse for Video File…",
                      self._choose_source_file, bg=CARD).pack(fill=X, pady=(0, 4))
        label(self.stream_panel,
              "e.g. rtsp://user:pass@192.168.1.10:554/stream\n"
              "     http://192.168.1.10:8080/video\n"
              "     rtmp://server/live/key\n"
              "     /path/to/recording.ts",
              fg=MUTED, font=("Segoe UI", 8), bg=PANEL, justify=LEFT).pack(anchor="w")

        # Reconnect hint
        self.stream_reconnect_label = label(
            self.stream_panel, "", fg=WARNING, font=FONT_SM, bg=PANEL
        )
        self.stream_reconnect_label.pack(anchor="w", pady=(2,0))

        # Colour target section
        col_frame = make_frame(right)
        col_frame.pack(fill=X, pady=(0, 8))
        section_label(col_frame, "TARGET COLOUR", bg=PANEL).pack(fill=X, pady=(0,6))

        hex_row = Frame(col_frame, bg=PANEL)
        hex_row.pack(fill=X, pady=2)
        label(hex_row, "HEX:", bg=PANEL).pack(side=LEFT)
        self.hex_entry = Entry(hex_row, textvariable=self.hex_var, width=10,
                               bg=CARD, fg=TEXT, relief=FLAT, insertbackground=ACCENT,
                               font=FONT_MONO, highlightbackground=BORDER,
                               highlightthickness=1)
        self.hex_entry.pack(side=LEFT, padx=6)
        styled_button(hex_row, "Apply", self._apply_hex).pack(side=LEFT)

        # Colour swatch
        self.swatch = Canvas(col_frame, width=260, height=44, bg=self.target_hex,
                             bd=0, highlightbackground=BORDER, highlightthickness=1)
        self.swatch.pack(fill=X, pady=6)

        styled_button(col_frame, "⬛  Open Colour Picker", self._open_colour_picker,
                      ).pack(fill=X, pady=2)

        self.rgb_label = label(col_frame, f"RGB: {self.target_rgb}", fg=MUTED,
                               font=FONT_SM, bg=PANEL)
        self.rgb_label.pack(anchor="w", pady=(2,0))

        # Detection settings
        det_frame = make_frame(right)
        det_frame.pack(fill=X, pady=(0, 8))
        section_label(det_frame, "DETECTION SETTINGS", bg=PANEL).pack(fill=X, pady=(0,6))

        self._spin_row(det_frame, "Tolerance  ±", self.tol_var,  1, 60,  "RGB")
        self._spin_row(det_frame, "Pixel threshold", self.thresh_var, 0, 10000000, "px")
        self._spin_row(det_frame, "Detection rate", self.detect_fps_var, 1, 120, "fps")
        self._spin_row(det_frame, "Capture cooldown", self.cooldown_var, 1, 60, "sec")

        # Output folder
        out_frame = make_frame(right)
        out_frame.pack(fill=X, pady=(0, 8))
        section_label(out_frame, "OUTPUT FOLDER", bg=PANEL).pack(fill=X, pady=(0,4))
        self.dir_label = Label(out_frame, textvariable=self.savedir_var, fg=MUTED,
                               font=("Courier", 8), bg=PANEL, wraplength=260, anchor="w",
                               justify=LEFT)
        self.dir_label.pack(fill=X)
        styled_button(out_frame, "Browse…", self._choose_save_dir, bg=CARD).pack(anchor="e", pady=(4,0))

        # Spacer
        Frame(right, bg=BG).pack(fill=BOTH, expand=True)

        # Session buttons — use make_session_btn so bg is respected on Windows
        def make_session_btn(parent, text, command, bg, fg, hover_bg, hover_fg):
            lbl = Label(parent, text=text, bg=bg, fg=fg,
                        font=("Segoe UI", 12, "bold"), cursor="hand2",
                        pady=10, anchor=CENTER)
            lbl._enabled = True
            def on_enter(e):
                if lbl._enabled: lbl.config(bg=hover_bg, fg=hover_fg)
            def on_leave(e):
                if lbl._enabled: lbl.config(bg=bg, fg=fg)
            def on_click(e):
                if lbl._enabled: command()
            lbl.bind("<Enter>",          on_enter)
            lbl.bind("<Leave>",          on_leave)
            lbl.bind("<ButtonRelease-1>",on_click)
            return lbl

        self.btn_start = make_session_btn(
            right, "▶   START SESSION", self._start_session,
            bg="#0891b2", fg="white", hover_bg="#0e7490", hover_fg="white"
        )
        self.btn_start.pack(fill=X, pady=(0, 6))

        self.btn_stop = make_session_btn(
            right, "■   STOP SESSION", self._stop_session,
            bg="#7f1d1d", fg="#fca5a5", hover_bg="#991b1b", hover_fg="#fca5a5"
        )
        self.btn_stop._enabled = False
        self.btn_stop.config(fg=MUTED, bg="#3a1a1a")
        self.btn_stop.pack(fill=X)

    def _spin_row(self, parent, label_text, var, from_, to, suffix):
        row = Frame(parent, bg=PANEL)
        row.pack(fill=X, pady=3)
        Label(row, text=label_text, fg=TEXT, font=FONT_SANS,
              bg=PANEL, width=16, anchor="w").pack(side=LEFT)
        sp = ttk.Spinbox(row, from_=from_, to=to, textvariable=var,
                         width=8, font=FONT_MONO)
        sp.pack(side=LEFT, padx=4)
        Label(row, text=suffix, fg=MUTED, font=FONT_SM, bg=PANEL).pack(side=LEFT)

    # ── Heatmap controls ──────────────────────
    def _make_toggle_btn(self, parent, text, var, command):
        """A Label that acts as an on/off toggle, lit when on."""
        on_bg,  on_fg  = "#1a3a2a", SUCCESS
        off_bg, off_fg = "#253047", MUTED

        def refresh():
            if var.get():
                btn.config(bg=on_bg, fg=on_fg)
            else:
                btn.config(bg=off_bg, fg=off_fg)

        def toggle(e):
            var.set(not var.get())
            refresh()
            command()

        btn = Label(parent, text=text, font=FONT_BOLD, cursor="hand2",
                    padx=8, pady=4,
                    bg=on_bg if var.get() else off_bg,
                    fg=on_fg if var.get() else off_fg)
        btn.bind("<ButtonRelease-1>", toggle)
        btn.bind("<Enter>", lambda e: btn.config(bg="#2e3d56"))
        btn.bind("<Leave>", lambda e: refresh())
        btn._refresh = refresh
        return btn

    def _on_heatmap_toggle(self):
        if self.worker:
            self.worker.heatmap_enabled = self.heatmap_var.get()
        self._redraw_if_idle()

    def _on_opacity_change(self, val):
        pct = int(val)
        self.opacity_pct_label.config(text=f"{pct}%")
        if self.worker:
            self.worker.heatmap_opacity = pct / 100.0
        self._redraw_if_idle()

    def _clear_heatmap(self):
        if self.worker:
            self.worker.clear_accumulator = True
            self.worker._acc_snapshot     = None
        self._ui_heat_overlay = None
        self._ui_det_mask     = None
        self._ui_inv_mask     = None
        self._ui_last_acc_id  = None
        self._kept_acc        = None
        self._redraw_if_idle()
        self._log("Heatmap cleared.", MUTED)

    def _redraw_if_idle(self):
        """After a session, redraw the last frame so heatmap changes show."""
        if self.worker is None and self._last_frame is not None:
            self._render_frame(self._last_frame)
    def _set_source_mode(self, mode):
        self.source_mode.set(mode)
        if mode == "camera":
            self.stream_panel.pack_forget()
            self.cam_panel.pack(fill=X)
            self.btn_mode_cam.config(bg=ACCENT, fg=BG)
            self.btn_mode_stream.config(bg="#253047", fg=BTN_FG)
        else:
            self.cam_panel.pack_forget()
            self.stream_panel.pack(fill=X)
            self.btn_mode_cam.config(bg="#253047", fg=BTN_FG)
            self.btn_mode_stream.config(bg=ACCENT, fg=BG)

    # ── Camera enumeration ────────────────────
    def _enumerate_cameras(self):
        self._log("Scanning for cameras…", ACCENT)
        self.camera_list = []
        found = []
        for i in range(8):
            cap = cv2.VideoCapture(i, CAM_BACKEND)
            if cap.isOpened():
                found.append(i)
                cap.release()

        if found:
            for idx in found:
                name = f"Camera {idx}"
                self.camera_list.append((name, idx))
            names = [n for n, _ in self.camera_list]
            self.cam_combo_widget.config(values=names)
            self.camera_var.set(names[0])
            self._log(f"Found {len(found)} camera(s): {found}", SUCCESS)
        else:
            self.cam_combo_widget.config(values=["No cameras found"])
            self.camera_var.set("No cameras found")
            self._log("No cameras detected.", DANGER)

    # ── Colour helpers ────────────────────────
    def _apply_hex(self):
        raw = self.hex_var.get().strip()
        if not raw.startswith("#"):
            raw = "#" + raw
        raw = raw.upper()
        try:
            rgb = hex_to_rgb(raw)
            self.target_hex = raw
            self.target_rgb = rgb
            self.hex_var.set(raw)
            self.swatch.config(bg=raw)
            self.rgb_label.config(text=f"RGB: {rgb}")
            if self.worker:
                self.worker.target_rgb = rgb
        except Exception:
            self._log("Invalid HEX colour.", DANGER)

    def _open_colour_picker(self):
        result = colorchooser.askcolor(color=self.target_hex,
                                       title="Pick Target Colour")
        if result and result[1]:
            self.hex_var.set(result[1].upper())
            self._apply_hex()

    # ── Session control ───────────────────────
    def _get_camera_index(self):
        sel = self.camera_var.get()
        for name, idx in self.camera_list:
            if name == sel:
                return idx
        return None

    def _start_session(self):
        # Resolve source
        if self.source_mode.get() == "stream":
            url = normalise_source(self.stream_url_var.get())
            if not url:
                self._log("Please enter a stream URL or video file path.", DANGER)
                return
            if "://" in url:
                source_desc = f"Stream: {url}"
            else:
                if not os.path.isfile(url):
                    self._log(f"File not found: {url}", DANGER)
                    return
                source_desc = f"File: {url}"
            self.stream_url_var.set(url)   # show the cleaned-up value
            source = url
        else:
            cam_idx = self._get_camera_index()
            if cam_idx is None:
                self._log("No camera selected.", DANGER)
                return
            source      = cam_idx
            source_desc = f"Camera {cam_idx}"

        ts       = datetime.now().strftime("%Y%m%d_%H%M%S")
        log_path = os.path.join(self.save_dir, f"session_{ts}.log")
        try:
            self.log_file = open(log_path, "w", encoding="utf-8")
        except Exception as e:
            self._log(f"Cannot create log file: {e}", DANGER)
            return

        self.capture_count   = 0
        self.last_capture_ts = 0.0
        self.last_capture_video_s = None
        self.capture_var.set("Captures: 0")

        # Clear previous session's frozen frame and heatmap cache
        self.canvas.delete("frame")
        if self._no_feed_text:
            self.canvas.delete(self._no_feed_text)
            self._no_feed_text = None
        self._ui_heat_overlay = None
        self._ui_det_mask     = None
        self._ui_inv_mask     = None
        self._ui_last_acc_id  = None
        self._ui_heat_size    = None
        self._kept_acc        = None
        self._last_frame      = None
        self._fps_frame_times = []
        self._fps_last_update = 0.0
        self._det_last_runs   = 0
        self._det_last_update = 0.0

        self.frame_q  = queue.Queue(maxsize=3)
        self.detect_q = queue.Queue(maxsize=3)

        self.worker = CameraWorker(source, self.frame_q, self.detect_q)
        self.worker.target_rgb        = self.target_rgb
        self.worker.tolerance         = self.tol_var.get()
        self.worker.threshold_pixels  = self.thresh_var.get()
        self.worker.detection_fps     = self.detect_fps_var.get()
        self.worker.heatmap_enabled   = self.heatmap_var.get()
        self.worker.heatmap_opacity   = self.heatmap_opacity_var.get() / 100.0
        self.worker.clear_accumulator = False   # fresh accumulator on each session
        self.worker.start()

        # Live-update detection_fps while session is running
        self.detect_fps_var.trace_add("write", self._on_detect_fps_changed)

        self.session_active = True
        self.btn_start._enabled = False
        self.btn_start.config(bg="#0a5a70", fg="#7ecfdf", cursor="arrow")
        self.btn_stop._enabled = True
        self.btn_stop.config(bg="#7f1d1d", fg="#fca5a5", cursor="hand2")
        self.status_var.set("ACTIVE")
        self.status_dot_lbl.config(fg=SUCCESS)

        msg = (f"Session started | {source_desc} | "
               f"Target: {self.target_hex} RGB{self.target_rgb} | "
               f"Tol: ±{self.tol_var.get()} | Threshold: {self.thresh_var.get()} px | "
               f"Detection: " + ("every frame" if self.worker.is_file
                                 else f"{self.detect_fps_var.get()} fps"))
        self._log(msg, SUCCESS)
        self._write_log(msg)

    def _stop_session(self):
        # Remove live-update trace if present
        try:
            self.detect_fps_var.trace_remove("write",
                self.detect_fps_var.trace_info()[0][1])
        except Exception:
            pass

        if self.worker:
            self.worker.stop()
            self._kept_acc = self.worker._acc_snapshot   # keep heatmap on screen
            self.worker = None
            self._redraw_if_idle()

        if self.log_file:
            self._write_log("Session ended.")
            self.log_file.close()
            self.log_file = None

        self.session_active = False
        self.btn_start._enabled = True
        self.btn_start.config(bg="#0891b2", fg="white", cursor="hand2")
        self.btn_stop._enabled = False
        self.btn_stop.config(bg="#3a1a1a", fg=MUTED, cursor="arrow")
        self.status_var.set("IDLE")
        self.status_dot_lbl.config(fg=MUTED)
        self.detect_var.set("Session stopped")
        self.match_var.set("")
        self.fps_var.set("")
        self.det_fps_var.set("")
        self._fps_frame_times = []
        self._fps_last_update = 0.0
        self._det_last_runs   = 0
        self._det_last_update = 0.0
        self._log("Session stopped.", WARNING)

    # ── Frame polling (Tkinter main thread) ───
    def _poll_frames(self):
        try:
            frame = self.frame_q.get_nowait()
            self._render_frame(frame)
            # Count every decoded frame, update label once per second
            now = time.time()
            self._fps_frame_times.append(now)
            if now - self._fps_last_update >= 1.0:
                self._fps_frame_times = [t for t in self._fps_frame_times
                                         if now - t <= 1.0]
                self.fps_var.set(f"{len(self._fps_frame_times)} fps")
                self._fps_last_update = now
        except queue.Empty:
            pass
        self.root.after(16, self._poll_frames)

    def _render_frame(self, rgb: np.ndarray):
        cw = self.canvas.winfo_width()
        ch = self.canvas.winfo_height()
        if cw < 2 or ch < 2:
            return

        # ── Resize to display size first ────────────────────────────────
        # All subsequent operations (heatmap blend, PPM) run on the smaller
        # display-resolution frame rather than the full source resolution.
        h, w = rgb.shape[:2]
        scale = min(cw / w, ch / h)
        nw, nh = int(w * scale), int(h * scale)
        display = cv2.resize(rgb, (nw, nh), interpolation=cv2.INTER_LINEAR)
        self._last_frame = rgb

        # ── Heatmap blending at display size ────────────────────────────
        acc = self.worker._acc_snapshot if self.worker else self._kept_acc
        if self.heatmap_var.get() and acc is not None:
            acc_id = id(acc)
            if acc_id != self._ui_last_acc_id or \
                    getattr(self, '_ui_heat_size', None) != (nw, nh):
                # Rebuild overlay when accumulator changes OR canvas resizes
                self._ui_last_acc_id  = acc_id
                self._ui_heat_size    = (nw, nh)
                acc_max = acc.max()
                if acc_max > 0:
                    norm     = (acc / acc_max * 255).astype(np.uint8)
                    heat_bgr = cv2.applyColorMap(norm, cv2.COLORMAP_JET)
                    heat_rgb = cv2.cvtColor(heat_bgr, cv2.COLOR_BGR2RGB)
                    det_mask = (acc > 0).astype(np.uint8)
                    # Resize overlay and masks to display size once
                    self._ui_heat_overlay = cv2.resize(
                        cv2.bitwise_and(heat_rgb, heat_rgb, mask=det_mask),
                        (nw, nh), interpolation=cv2.INTER_LINEAR)
                    self._ui_det_mask = cv2.resize(
                        det_mask, (nw, nh), interpolation=cv2.INTER_NEAREST)
                    self._ui_inv_mask = cv2.bitwise_not(self._ui_det_mask)

            if self._ui_heat_overlay is not None:
                opacity = self.heatmap_opacity_var.get() / 100.0
                blended = cv2.addWeighted(display, 1.0 - opacity,
                                          self._ui_heat_overlay, opacity, 0)
                display = cv2.bitwise_or(
                    cv2.bitwise_and(blended, blended, mask=self._ui_det_mask),
                    cv2.bitwise_and(display, display, mask=self._ui_inv_mask)
                )

        # ── Convert to PPM and display ───────────────────────────────────
        ppm = b"P6\n" + f"{nw} {nh}\n255\n".encode() + display.tobytes()
        img = tk.PhotoImage(data=ppm)

        self.canvas.delete("frame")
        if self._no_feed_text:
            self.canvas.delete(self._no_feed_text)
            self._no_feed_text = None

        x0, y0 = (cw - nw) // 2, (ch - nh) // 2
        self.canvas.create_image(x0, y0, anchor=NW, image=img, tags="frame")
        self.canvas._photo_ref = img

    # ── Detection polling ─────────────────────
    def _poll_detections(self):
        self._update_det_rate()
        try:
            # Drain everything queued since the last poll (taking only one
            # item per 50 ms poll capped the pipeline at ~20 detections/s)
            for _ in range(50):
                self._handle_detect_item(self.detect_q.get_nowait())
        except queue.Empty:
            pass
        except Exception as e:
            self._log(f"Detection error: {e}", DANGER)
        self.root.after(50, self._poll_detections)

    def _update_det_rate(self):
        """Show detection runs per second, read from the worker's counter."""
        if not self.worker:
            return
        now = time.time()
        if now - self._det_last_update >= 1.0:
            runs = self.worker.detections_run
            if self._det_last_update:
                rate = (runs - self._det_last_runs) / (now - self._det_last_update)
                self.det_fps_var.set(f"det: {rate:.0f} fps")
            self._det_last_runs   = runs
            self._det_last_update = now

    def _handle_detect_item(self, item):
        kind = item[0] if isinstance(item[0], str) else None

        if kind == "ERROR":
            self._log(item[1], DANGER)
            self._stop_session()
        elif kind == "FILE_DONE":
            self._log(item[1], SUCCESS)
            self._stop_session()
            self.detect_var.set("Finished: end of file")
        elif kind == "STREAM_INFO":
            msg = f"Source: {item[1]}"
            self._log(msg, MUTED)
            self._write_log(msg)
        elif kind == "RECONNECTING":
            self._log(item[1], WARNING)
            self._write_log(item[1])
            self.detect_var.set("⚠  Stream lost — reconnecting…")
            self.status_dot_lbl.config(fg=WARNING)
            self.status_var.set("RECONNECTING")
        elif kind == "RECONNECT_TICK":
            secs = item[1]
            self.detect_var.set(
                f"⚠  Reconnecting in {secs}s…" if secs != "Connecting…"
                else "⚠  Connecting…"
            )
        elif kind == "RECONNECTED":
            self._log(item[1], SUCCESS)
            self._write_log(item[1])
            self.detect_var.set("Watching…")
            self.status_dot_lbl.config(fg=SUCCESS)
            self.status_var.set("ACTIVE")
        else:
            # Normal detection: item is (rgb_array, match_pixels)
            # Live: (rgb, match_pixels); file: (rgb, match_pixels, video_ms)
            frame, match_pixels, *rest = item
            self._on_detection(frame, match_pixels, rest[0] if rest else None)

    def _on_detection(self, frame, match_pixels, video_ms=None):
        cooldown = self.cooldown_var.get()

        if video_ms is not None:
            # File source: cooldown and timestamps use the position in the video
            at = f"  @ {format_video_time(video_ms)}"
            self.detect_var.set(f"⬤  Colour detected!  ({match_pixels} pixels){at}")
            self.match_var.set(f"{match_pixels} px")
            video_s = video_ms / 1000.0
            if (self.last_capture_video_s is None or
                    video_s - self.last_capture_video_s >= cooldown):
                self.last_capture_video_s = video_s
                self._capture_frame(frame, match_pixels, video_ms)
            return

        now = time.time()
        self.detect_var.set(f"⬤  Colour detected!  ({match_pixels} pixels)")
        self.match_var.set(f"{match_pixels} px")

        if (now - self.last_capture_ts) >= cooldown:
            self.last_capture_ts = now
            self._capture_frame(frame, match_pixels)
        else:
            self.root.after(1200, self._reset_detect_label)

    def _reset_detect_label(self):
        if self.session_active:
            self.detect_var.set("Watching…")
            self.match_var.set("")

    def _on_detect_fps_changed(self, *_):
        """Live-update detection rate while a session is running."""
        if self.worker:
            try:
                fps = self.detect_fps_var.get()
                self.worker.detection_fps = max(1, fps)
                self._log(f"Detection rate changed to {fps} fps", ACCENT)
                self._write_log(f"Detection rate changed to {fps} fps")
            except Exception:
                pass

    def _capture_frame(self, frame, match_pixels, video_ms=None):
        ts       = datetime.now().strftime("%Y%m%d_%H%M%S_%f")[:-3]
        if video_ms is None:
            filename = f"capture_{ts}.png"
        else:
            # e.g. capture_20261221_130000_123_at_1-23.450.png (no ':' in filenames)
            vt       = format_video_time(video_ms)
            filename = f"capture_{ts}_at_{vt.replace(':', '-')}.png"
        filepath = os.path.join(self.save_dir, filename)

        bgr = cv2.cvtColor(frame, cv2.COLOR_RGB2BGR)
        cv2.imwrite(filepath, bgr)

        self.capture_count += 1
        self.capture_var.set(f"Captures: {self.capture_count}")

        msg = f"CAPTURE [{self.capture_count}] {filename}  ({match_pixels} px match)"
        if video_ms is not None:
            msg += f"  @ {format_video_time(video_ms)}"
        self._log(msg, ACCENT)
        self._write_log(msg)
        # Add to carousel: short wall-clock timestamp, or video position for files
        label_text = ts[:15] if video_ms is None else f"@ {format_video_time(video_ms)}"
        self.root.after(100, lambda fp=filepath, t=label_text: self._carousel_add(fp, t))
        if video_ms is None:
            self.root.after(1500, self._reset_detect_label)

    # ── Logging ───────────────────────────────
    def _log(self, message, colour=TEXT):
        ts = datetime.now().strftime("%H:%M:%S")
        self.log_box.config(state="normal")
        self.log_box.insert(END, f"[{ts}] ", "ts")
        self.log_box.insert(END, f"{message}\n", colour)
        self.log_box.tag_config("ts",    foreground=MUTED)
        self.log_box.tag_config(ACCENT,  foreground=ACCENT)
        self.log_box.tag_config(SUCCESS, foreground=SUCCESS)
        self.log_box.tag_config(WARNING, foreground=WARNING)
        self.log_box.tag_config(DANGER,  foreground=DANGER)
        self.log_box.tag_config(TEXT,    foreground=TEXT)
        self.log_box.see(END)
        self.log_box.config(state="disabled")
        self._write_log(message)

    def _write_log(self, message):
        if self.log_file:
            ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
            try:
                self.log_file.write(f"[{ts}] {message}\n")
                self.log_file.flush()
            except Exception:
                pass

    def _clear_log(self):
        self.log_box.config(state="normal")
        self.log_box.delete("1.0", END)
        self.log_box.config(state="disabled")

    # ── Carousel ──────────────────────────────
    def _carousel_add(self, filepath, timestamp_str):
        """Load a saved PNG as a thumbnail and prepend to the carousel."""
        try:
            img_bgr = cv2.imread(filepath)
            if img_bgr is None:
                return
            img_rgb = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2RGB)
            h, w    = img_rgb.shape[:2]
            scale   = min(self._THUMB_W / w, self._THUMB_H / h)
            nw, nh  = int(w * scale), int(h * scale)
            resized = cv2.resize(img_rgb, (nw, nh), interpolation=cv2.INTER_AREA)
            ppm     = b"P6\n" + f"{nw} {nh}\n255\n".encode() + resized.tobytes()
            photo   = tk.PhotoImage(data=ppm)
            self._carousel_images.insert(0, (filepath, timestamp_str, photo))
            self._carousel_offset = 0
            self._carousel_render()
        except Exception as e:
            self._log(f"Carousel error: {e}", WARNING)

    def _carousel_render(self):
        total = len(self._carousel_images)
        for i, (canvas, lbl) in enumerate(zip(self.carousel_slots, self.carousel_labels)):
            idx = self._carousel_offset + i
            canvas.delete("all")
            if idx < total:
                filepath, ts_str, photo = self._carousel_images[idx]
                # Centre thumbnail on canvas
                x = self._THUMB_W // 2
                y = self._THUMB_H // 2
                canvas.create_image(x, y, anchor=CENTER, image=photo)
                canvas._photo_ref = photo
                # Highlight selected
                border = ACCENT if filepath == self._carousel_selected else BORDER
                canvas.master.config(highlightbackground=border)
                # Bind click
                canvas.bind("<Button-1>",
                            lambda e, fp=filepath: self._carousel_click(fp))
                lbl.config(text=ts_str)
            else:
                canvas.config(bg="#050709")
                canvas.master.config(highlightbackground=BORDER)
                canvas.unbind("<Button-1>")
                lbl.config(text="")

        # Update position label and nav buttons
        if total == 0:
            self.carousel_pos_label.config(text="No captures")
        else:
            end = min(self._carousel_offset + 5, total)
            self.carousel_pos_label.config(
                text=f"{self._carousel_offset + 1}–{end} of {total}"
            )
        self.btn_carousel_prev.config(
            state="normal" if self._carousel_offset > 0 else "disabled"
        )
        self.btn_carousel_next.config(
            state="normal" if self._carousel_offset + 5 < total else "disabled"
        )

    def _carousel_prev(self):
        self._carousel_offset = max(0, self._carousel_offset - 5)
        self._carousel_render()

    def _carousel_next(self):
        self._carousel_offset = min(
            len(self._carousel_images) - 1,
            self._carousel_offset + 5
        )
        self._carousel_render()

    def _carousel_click(self, filepath):
        """Open the capture image in the system default viewer."""
        self._carousel_selected = filepath
        self._carousel_render()
        import subprocess
        try:
            if IS_WINDOWS:
                os.startfile(filepath)
            elif IS_MAC:
                subprocess.Popen(["open", filepath])
            else:
                subprocess.Popen(["xdg-open", filepath])
        except Exception as e:
            self._log(f"Could not open image: {e}", WARNING)

    def _carousel_clear(self):
        self._carousel_images  = []
        self._carousel_offset  = 0
        self._carousel_selected = None
        self._carousel_render()

    # ── Misc ──────────────────────────────────
    def _choose_save_dir(self):
        d = filedialog.askdirectory(initialdir=self.save_dir,
                                    title="Select Save Folder")
        if d:
            self.save_dir = d
            self.savedir_var.set(d)
            self._log(f"Save folder: {d}", ACCENT)

    def _choose_source_file(self):
        current = normalise_source(self.stream_url_var.get())
        initial = os.path.dirname(current) if os.path.isfile(current) else APP_DIR
        path = filedialog.askopenfilename(
            initialdir=initial, title="Select Video File",
            filetypes=[("Video files", "*.ts *.m2ts *.mts *.mp4 *.mkv *.mov *.avi *.h264 *.264"),
                       ("All files", "*")])
        if path:
            self.stream_url_var.set(path)
            self._log(f"Video file selected: {path}", ACCENT)

    def _open_save_folder(self):
        import subprocess
        if IS_WINDOWS:
            subprocess.Popen(f'explorer "{self.save_dir}"')
        elif IS_MAC:
            subprocess.Popen(["open", self.save_dir])
        else:
            subprocess.Popen(["xdg-open", self.save_dir])

    def _config_path(self):
        return os.path.join(APP_DIR, "settings.json")

    def _save_config(self):
        cfg = {
            "target_hex":   self.target_hex,
            "tolerance":    self.tol_var.get(),
            "threshold_px": self.thresh_var.get(),
            "cooldown":     self.cooldown_var.get(),
            "detect_fps":   self.detect_fps_var.get(),
            "source_mode":  self.source_mode.get(),
            "stream_url":   self.stream_url_var.get(),
            "save_dir":     self.save_dir,
        }
        try:
            os.makedirs(os.path.dirname(self._config_path()), exist_ok=True)
            with open(self._config_path(), "w", encoding="utf-8") as f:
                import json
                json.dump(cfg, f, indent=2)
        except Exception as e:
            self._log(f"Could not save settings: {e}", WARNING)

    def _load_config(self):
        try:
            import json
            with open(self._config_path(), "r", encoding="utf-8") as f:
                cfg = json.load(f)
            self.target_hex = cfg.get("target_hex", "#008800")
            self.target_rgb = hex_to_rgb(self.target_hex)
            self.hex_var.set(self.target_hex)
            self.tol_var.set(cfg.get("tolerance", 10))
            self.thresh_var.set(cfg.get("threshold_px", 25000))
            self.cooldown_var.set(cfg.get("cooldown", 1))
            self.detect_fps_var.set(cfg.get("detect_fps", 5))
            self.stream_url_var.set(cfg.get("stream_url", ""))
            saved_dir = cfg.get("save_dir", self.save_dir)
            if os.path.isdir(saved_dir):
                self.save_dir = saved_dir
                self.savedir_var.set(saved_dir)
            # source mode applied after UI is built via _set_source_mode
            self._pending_source_mode = cfg.get("source_mode", "camera")
        except FileNotFoundError:
            self._pending_source_mode = "camera"
        except Exception as e:
            self._log(f"Could not load settings: {e}", WARNING)
            self._pending_source_mode = "camera"

    def _on_close(self):
        self._save_config()
        self._stop_session()
        self.root.destroy()


# ─────────────────────────────────────────────
#  Entry point
# ─────────────────────────────────────────────
if __name__ == "__main__":
    root = Tk()
    root.configure(bg=BG)
    app = ColourDetectorApp(root)
    root.mainloop()
