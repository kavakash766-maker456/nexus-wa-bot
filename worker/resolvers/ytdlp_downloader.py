#!/usr/bin/env python3
"""
yt-dlp video downloader for CineSubz WhatsApp Bot
Downloads YouTube and stream URLs to high-quality MP4.
"""

import sys
import os
import shutil
import subprocess

# Force UTF-8 encoding
if sys.stdout and hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass

def get_ffmpeg_path():
    """Detect ffmpeg executable across Windows and Linux environments."""
    p = shutil.which("ffmpeg")
    if p:
        return p
    try:
        import imageio_ffmpeg
        exe = imageio_ffmpeg.get_ffmpeg_exe()
        if exe and os.path.exists(exe):
            return exe
    except Exception:
        pass

    # Common search paths
    candidates = [
        "/usr/bin/ffmpeg",
        "/usr/local/bin/ffmpeg",
        os.path.join(os.environ.get("LOCALAPPDATA", ""), r"Microsoft\WinGet\Links\ffmpeg.exe"),
        r"C:\ffmpeg\bin\ffmpeg.exe",
    ]
    for c in candidates:
        if c and os.path.exists(c):
            return c
    return None

def download_video(url, dest_path, quality="720p"):
    ffmpeg = get_ffmpeg_path()
    
    # Parse max height from quality string (e.g. 720p -> 720, 1080p -> 1080, 480p -> 480)
    max_h = "720"
    if "1080" in quality:
        max_h = "1080"
    elif "480" in quality:
        max_h = "480"
    elif "360" in quality:
        max_h = "360"

    format_spec = (
        f"bv*[height<={max_h}][ext=mp4]+ba[ext=m4a]/"
        f"b[height<={max_h}][ext=mp4]/"
        f"bv*[height<={max_h}]+ba/"
        f"b[height<={max_h}]/best"
    )

    cmd = [
        sys.executable, "-m", "yt_dlp",
        "--no-update",
        "--no-warnings",
        "--no-playlist",
        "--extractor-args", "youtube:player_client=android,web",
        "--user-agent", "Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Mobile Safari/537.36",
        "-f", format_spec,
        "--merge-output-format", "mp4",
        "-o", dest_path,
    ]

    if ffmpeg:
        cmd.extend(["--ffmpeg-location", ffmpeg])

    cmd.append(url)

    print(f"Starting download: {url} -> {dest_path}")
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
        universal_newlines=True,
    )

    for line in proc.stdout:
        line_s = line.strip()
        if "[download]" in line_s and "%" in line_s:
            print(line_s, flush=True)

    proc.wait()

    if proc.returncode == 0 and os.path.exists(dest_path) and os.path.getsize(dest_path) > 100000:
        print(f"SUCCESS: {dest_path} ({os.path.getsize(dest_path)} bytes)")
        return True
    else:
        # Check if yt-dlp created dest_path with extra extension or temp file
        base, _ = os.path.splitext(dest_path)
        for ext in [".mp4", ".mkv", ".webm"]:
            alt = base + ext
            if os.path.exists(alt) and os.path.getsize(alt) > 100000:
                if alt != dest_path:
                    shutil.move(alt, dest_path)
                print(f"SUCCESS (renamed): {dest_path} ({os.path.getsize(dest_path)} bytes)")
                return True

        print(f"ERROR: Download failed with exit code {proc.returncode}")
        return False

if __name__ == "__main__":
    if len(sys.argv) < 3:
        print("Usage: python ytdlp_downloader.py <url> <dest_path> [quality]")
        sys.exit(1)

    url_arg = sys.argv[1]
    dest_arg = sys.argv[2]
    quality_arg = sys.argv[3] if len(sys.argv) > 3 else "720p"

    success = download_video(url_arg, dest_arg, quality_arg)
    sys.exit(0 if success else 1)
