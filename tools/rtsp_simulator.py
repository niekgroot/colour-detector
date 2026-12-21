#!/usr/bin/env python3
"""
RTSP stream simulator for testing Colour Detector.

Serves a local video file as a live RTSP stream, in real time and looping,
so the app's stream mode can be tested without a camera. The video is sent
without re-encoding (-c copy), so artifacts in the file reach the stream
unchanged.

Requires:
  - ffmpeg    (macOS: brew install ffmpeg)
  - mediamtx  (macOS: brew install mediamtx;
               others: https://github.com/bluenviron/mediamtx/releases)

Usage:
  python tools/rtsp_simulator.py                    # serves ./example.ts
  python tools/rtsp_simulator.py /path/to/video.ts
  python tools/rtsp_simulator.py --outage-every 30 --outage-length 8

Then in Colour Detector choose "Stream / File" and enter the printed URL,
e.g. rtsp://127.0.0.1:8554/stream. Press Ctrl+C to stop.
"""

import argparse
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time

REPO_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# Minimal MediaMTX config: RTSP only, so it doesn't clash with other services
MEDIAMTX_CONFIG = """\
logLevel: warn
api: no
metrics: no
pprof: no
playback: no
rtsp: yes
rtspAddress: 127.0.0.1:{port}
rtmp: no
hls: no
webrtc: no
srt: no
moq: no
paths:
  all_others:
"""


def find_tool(name, hint):
    path = shutil.which(name)
    if not path:
        sys.exit(f"Error: '{name}' not found on PATH. Install it first ({hint}).")
    return path


def port_in_use(port):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        return s.connect_ex(("127.0.0.1", port)) == 0


def wait_for_port(port, proc, timeout=10.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if proc.poll() is not None:
            return False
        if port_in_use(port):
            return True
        time.sleep(0.1)
    return False


def stop(proc):
    if proc and proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()


def main():
    ap = argparse.ArgumentParser(
        description="Serve a video file as a looping, real-time RTSP stream.")
    ap.add_argument("video", nargs="?", default=os.path.join(REPO_DIR, "example.ts"),
                    help="video file to serve (default: example.ts in the repo folder)")
    ap.add_argument("--port", type=int, default=8554, help="RTSP port (default: 8554)")
    ap.add_argument("--path", default="stream", help="stream path (default: stream)")
    ap.add_argument("--no-loop", action="store_true",
                    help="play the file once instead of looping")
    ap.add_argument("--outage-every", type=float, metavar="SECONDS",
                    help="simulate a stream drop every SECONDS seconds")
    ap.add_argument("--outage-length", type=float, default=8.0, metavar="SECONDS",
                    help="how long each simulated drop lasts (default: 8)")
    args = ap.parse_args()

    if not os.path.isfile(args.video):
        sys.exit(f"Error: video file not found: {args.video}")
    ffmpeg   = find_tool("ffmpeg", "macOS: brew install ffmpeg")
    mediamtx = find_tool("mediamtx", "macOS: brew install mediamtx")
    if port_in_use(args.port):
        sys.exit(f"Error: port {args.port} is already in use. Try --port 8555.")

    url = f"rtsp://127.0.0.1:{args.port}/{args.path}"
    tmpdir = tempfile.mkdtemp(prefix="rtsp_sim_")
    cfg = os.path.join(tmpdir, "mediamtx.yml")
    with open(cfg, "w") as f:
        f.write(MEDIAMTX_CONFIG.format(port=args.port))

    server = publisher = None

    def start_publisher():
        cmd = [ffmpeg, "-hide_banner", "-loglevel", "error", "-re"]
        if not args.no_loop:
            cmd += ["-stream_loop", "-1"]
        cmd += ["-i", args.video, "-map", "0:v:0", "-c", "copy",
                "-f", "rtsp", "-rtsp_transport", "tcp", url]
        return subprocess.Popen(cmd, stdin=subprocess.DEVNULL)

    # Ctrl+C / termination: fall through to cleanup
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))

    try:
        # Run from the temp folder so any files MediaMTX writes stay out of the repo
        server = subprocess.Popen([mediamtx, cfg], cwd=tmpdir, stdin=subprocess.DEVNULL)
        if not wait_for_port(args.port, server):
            sys.exit("Error: MediaMTX did not start (see its output above).")

        publisher = start_publisher()
        print(f"\nServing {os.path.basename(args.video)} at:\n\n    {url}\n")
        if args.outage_every:
            print(f"Simulating a {args.outage_length:g}s drop every "
                  f"{args.outage_every:g}s.")
        print("Press Ctrl+C to stop.\n", flush=True)

        next_outage = time.time() + args.outage_every if args.outage_every else None
        while True:
            time.sleep(0.2)
            if server.poll() is not None:
                sys.exit("Error: MediaMTX exited unexpectedly.")
            if publisher.poll() is not None:
                if args.no_loop:
                    print("End of file reached; stream ended.")
                    break
                print("ffmpeg exited; restarting publisher…", flush=True)
                time.sleep(1)
                publisher = start_publisher()
            if next_outage and time.time() >= next_outage:
                print(f"[{time.strftime('%H:%M:%S')}] Simulated drop: stream "
                      f"offline for {args.outage_length:g}s", flush=True)
                stop(publisher)
                time.sleep(args.outage_length)
                publisher = start_publisher()
                print(f"[{time.strftime('%H:%M:%S')}] Stream back online", flush=True)
                next_outage = time.time() + args.outage_every
    except KeyboardInterrupt:
        print("\nStopping…")
    finally:
        stop(publisher)
        stop(server)
        shutil.rmtree(tmpdir, ignore_errors=True)


if __name__ == "__main__":
    main()
