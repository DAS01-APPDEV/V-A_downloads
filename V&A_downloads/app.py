"""
MediaVault - Complete Media Downloader Platform
Backend: Flask + yt-dlp
Run: python app.py
"""

import os
import re
import uuid
import threading
import json
import time
import shutil
from pathlib import Path

from flask import Flask, request, jsonify, send_from_directory, render_template, Response, stream_with_context
from flask_cors import CORS
import yt_dlp

# ─────────────────────────────────────────────
# App Configuration
# ─────────────────────────────────────────────
BASE_DIR = Path(__file__).parent
DOWNLOAD_DIR = BASE_DIR / "downloads"
DOWNLOAD_DIR.mkdir(exist_ok=True)

app = Flask(__name__, template_folder="templates", static_folder="static")
CORS(app)

# In-memory task store  {task_id: {status, progress, filename, error, ...}}
tasks: dict = {}
tasks_lock = threading.Lock()

# ─────────────────────────────────────────────
# yt-dlp Helpers
# ─────────────────────────────────────────────

# Realistic browser User-Agent (macOS Chrome) — helps avoid bot fingerprinting.
_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/123.0.0.0 Safari/537.36"
)

# Common HTTP headers that mimic a real browser.
_BROWSER_HEADERS = {
    "User-Agent": _UA,
    "Accept-Language": "en-US,en;q=0.9",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Sec-Fetch-Mode": "navigate",
}


def _detect_platform(url: str) -> str:
    """Return a canonical platform name from a URL."""
    url_lower = url.lower()
    if "instagram.com" in url_lower:
        return "instagram"
    if "youtube.com" in url_lower or "youtu.be" in url_lower:
        return "youtube"
    if "twitter.com" in url_lower or "x.com" in url_lower:
        return "twitter"
    if "tiktok.com" in url_lower:
        return "tiktok"
    return "other"


def _best_browser_cookies() -> tuple | None:
    """Return the first browser whose cookie store is readable, or None."""
    import yt_dlp.cookies as _ck
    for _browser in ("safari", "chrome", "firefox", "chromium", "edge"):
        try:
            _ck.load_cookies_from_browser(_browser, None, None, None)
            return (_browser,)
        except Exception:
            continue
    return None


_COOKIE_BROWSER: tuple | None  # resolved lazily
_COOKIE_BROWSER_RESOLVED = False


def _get_cookie_browser() -> tuple | None:
    global _COOKIE_BROWSER, _COOKIE_BROWSER_RESOLVED
    if not _COOKIE_BROWSER_RESOLVED:
        _COOKIE_BROWSER = _best_browser_cookies()
        _COOKIE_BROWSER_RESOLVED = True
    return _COOKIE_BROWSER


# Users can drop an instagram_cookies.txt (Netscape format, exported via a
# browser extension like "Get cookies.txt LOCALLY") next to app.py or in ~/
_IG_COOKIE_CANDIDATES = [
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "instagram_cookies.txt"),
    os.path.expanduser("~/instagram_cookies.txt"),
]


def _ig_cookie_file() -> str | None:
    """Return path to an Instagram Netscape-format cookie file if one exists."""
    for p in _IG_COOKIE_CANDIDATES:
        if os.path.isfile(p):
            return p
    return None


def make_ydl_opts(
    task_id: str | None = None,
    extra: dict | None = None,
    url: str = "",
) -> dict:
    """Build yt-dlp options with optional progress hook and platform tweaks."""
    platform = _detect_platform(url)

    opts: dict = {
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        # Retry up to 5 times on transient connection errors.
        "retries": 5,
        "fragment_retries": 5,
        "http_chunk_size": 10_485_760,  # 10 MB chunks
        # Spoof browser headers globally.
        "http_headers": _BROWSER_HEADERS.copy(),
    }

    # Inject browser cookies for platforms that actively block bots.
    if platform in ("youtube", "twitter", "tiktok"):
        cookie_browser = _get_cookie_browser()
        if cookie_browser:
            opts["cookiesfrombrowser"] = cookie_browser

    # ── Instagram: requires an authenticated session ──────────────────────────
    # Instagram's CDN returns a TCP connection reset (not even an HTTP error)
    # when the request lacks the X-IG-App-ID header or valid session cookies.
    if platform == "instagram":
        # Priority 1: manually-exported Netscape cookie file.
        ig_cf = _ig_cookie_file()
        if ig_cf:
            opts["cookiefile"] = ig_cf
        else:
            # Priority 2: read live cookies straight from the system browser.
            cookie_browser = _get_cookie_browser()
            if cookie_browser:
                opts["cookiesfrombrowser"] = cookie_browser

        # Instagram's internal API requires X-IG-App-ID; without it the CDN
        # terminates the connection before any HTTP response is sent.
        opts["http_headers"] = {
            "User-Agent": (
                "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
                "AppleWebKit/605.1.15 (KHTML, like Gecko) "
                "Version/17.0 Mobile/15E148 Safari/604.1"
            ),
            "Accept": "*/*",
            "Accept-Language": "en-US,en;q=0.9",
            "Accept-Encoding": "gzip, deflate, br",
            "X-IG-App-ID": "936619743392459",
            "X-ASBD-ID": "129477",
            "X-IG-WWW-Claim": "0",
            "Origin": "https://www.instagram.com",
            "Referer": "https://www.instagram.com/",
            "Sec-Fetch-Dest": "empty",
            "Sec-Fetch-Mode": "cors",
            "Sec-Fetch-Site": "same-origin",
        }

    if task_id:
        def progress_hook(d):
            with tasks_lock:
                t = tasks.get(task_id)
                if not t:
                    return
                if d["status"] == "downloading":
                    total = d.get("total_bytes") or d.get("total_bytes_estimate") or 1
                    downloaded = d.get("downloaded_bytes", 0)
                    pct = min(int(downloaded / total * 100), 99)
                    t["progress"] = pct
                    t["speed"] = (d.get("_speed_str") or "").strip()
                    t["eta"] = (d.get("_eta_str") or "").strip()
                    t["downloaded_bytes"] = downloaded
                    t["total_bytes"] = total
                elif d["status"] == "finished":
                    t["progress"] = 99
                    t["status"] = "processing"
                    t["speed"] = ""
                    t["eta"] = ""
        opts["progress_hooks"] = [progress_hook]
    if extra:
        opts.update(extra)
    return opts


def sanitize_filename(name: str) -> str:
    """Remove characters unsafe for filenames."""
    name = re.sub(r'[\\/*?:"<>|]', "_", name)
    return name[:120].strip()


# ─────────────────────────────────────────────
# Routes — Pages
# ─────────────────────────────────────────────

@app.route("/")
def index():
    return render_template("index.html")


@app.route("/downloads/<path:filename>")
def serve_download(filename):
    """Serve a completed download file."""
    return send_from_directory(DOWNLOAD_DIR, filename, as_attachment=True)


# ─────────────────────────────────────────────
# Routes — API
# ─────────────────────────────────────────────

@app.route("/api/info", methods=["POST"])
def get_info():
    """Extract metadata from a URL without downloading."""
    data = request.get_json(silent=True) or {}
    url = (data.get("url") or "").strip()

    if not url:
        return jsonify({"error": "URL is required"}), 400

    try:
        with yt_dlp.YoutubeDL(make_ydl_opts(url=url)) as ydl:
            info = ydl.extract_info(url, download=False)
    except yt_dlp.utils.DownloadError as e:
        return jsonify({"error": str(e)}), 422
    except Exception as e:
        return jsonify({"error": f"Unexpected error: {str(e)}"}), 500

    # Build format list
    formats = []
    for f in (info.get("formats") or []):
        fmt_id = f.get("format_id", "")
        ext = f.get("ext", "")
        vcodec = f.get("vcodec", "none")
        acodec = f.get("acodec", "none")
        height = f.get("height")
        abr = f.get("abr")
        filesize = f.get("filesize") or f.get("filesize_approx")

        if vcodec != "none" and height:
            kind = "video"
            label = f"{height}p"
        elif acodec != "none" and vcodec == "none":
            kind = "audio"
            label = f"{abr:.0f}kbps audio" if abr else "audio"
        else:
            continue  # skip combined streams with no resolution info

        formats.append({
            "id": fmt_id,
            "kind": kind,
            "ext": ext,
            "label": label,
            "height": height,
            "abr": abr,
            "filesize": filesize,
            "filesize_hr": _human_size(filesize),
        })

    # De-dup by label + kind
    seen = set()
    unique_formats = []
    for f in sorted(formats, key=lambda x: x.get("height") or x.get("abr") or 0, reverse=True):
        key = (f["kind"], f["label"])
        if key not in seen:
            seen.add(key)
            unique_formats.append(f)

    # Thumbnails
    thumbnails = [
        {"url": t["url"], "width": t.get("width"), "height": t.get("height")}
        for t in (info.get("thumbnails") or [])
        if t.get("url")
    ]

    return jsonify({
        "title": info.get("title", "Unknown"),
        "uploader": info.get("uploader", ""),
        "duration": info.get("duration"),
        "duration_hr": _format_duration(info.get("duration")),
        "thumbnail": info.get("thumbnail", ""),
        "thumbnails": thumbnails[-5:],  # last 5 = best quality usually
        "platform": info.get("extractor_key", ""),
        "description": (info.get("description") or "")[:300],
        "formats": unique_formats,
    })


@app.route("/api/download", methods=["POST"])
def start_download():
    """Start a download task in background thread."""
    data = request.get_json(silent=True) or {}
    url = (data.get("url") or "").strip()
    mode = data.get("mode", "video")          # video | audio | image
    fmt_id = data.get("format_id", "")       # specific format id
    quality = data.get("quality", "best")    # best | 1080 | 720 | 480 | 360
    audio_format = data.get("audio_format", "mp3")  # mp3 | m4a | opus
    custom_name = (data.get("filename") or "").strip()

    if not url:
        return jsonify({"error": "URL is required"}), 400

    task_id = str(uuid.uuid4())
    title = (data.get("title") or url).strip()
    thumbnail = (data.get("thumbnail") or "").strip()
    with tasks_lock:
        tasks[task_id] = {
            "task_id": task_id,
            "status": "pending",
            "progress": 0,
            "mode": mode,
            "url": url,
            "title": title,
            "thumbnail": thumbnail,
            "filename": None,
            "filepath": None,
            "error": None,
            "speed": "",
            "eta": "",
            "downloaded_bytes": 0,
            "total_bytes": 0,
            "created_at": time.time(),
        }

    thread = threading.Thread(
        target=_do_download,
        args=(task_id, url, mode, fmt_id, quality, audio_format, custom_name),
        daemon=True,
    )
    thread.start()

    return jsonify({"task_id": task_id}), 202


@app.route("/api/batch", methods=["POST"])
def batch_download():
    """Start multiple download tasks at once."""
    data = request.get_json(silent=True) or {}
    urls = data.get("urls") or []
    mode = data.get("mode", "video")
    quality = data.get("quality", "best")
    audio_format = data.get("audio_format", "mp3")

    if not urls or not isinstance(urls, list):
        return jsonify({"error": "urls array is required"}), 400

    task_ids = []
    for url in urls[:10]:  # cap at 10 per batch
        url = url.strip()
        if not url:
            continue
        task_id = str(uuid.uuid4())
        with tasks_lock:
            tasks[task_id] = {
                "task_id": task_id,
                "status": "pending",
                "progress": 0,
                "mode": mode,
                "url": url,
                "title": url,
                "thumbnail": "",
                "filename": None,
                "filepath": None,
                "error": None,
                "speed": "",
                "eta": "",
                "downloaded_bytes": 0,
                "total_bytes": 0,
                "created_at": time.time(),
            }
        thread = threading.Thread(
            target=_do_download,
            args=(task_id, url, mode, "", quality, audio_format, ""),
            daemon=True,
        )
        thread.start()
        task_ids.append(task_id)

    return jsonify({"task_ids": task_ids}), 202


@app.route("/api/status/<task_id>", methods=["GET"])
def task_status(task_id: str):
    """Poll the status/progress of a download task."""
    with tasks_lock:
        task = tasks.get(task_id)
    if not task:
        return jsonify({"error": "Task not found"}), 404
    return jsonify(task)


@app.route("/api/status", methods=["POST"])
def bulk_status():
    """Poll multiple task statuses at once."""
    data = request.get_json(silent=True) or {}
    task_ids = data.get("task_ids") or []
    result = []
    with tasks_lock:
        for tid in task_ids:
            t = tasks.get(tid)
            if t:
                result.append(dict(t))
    return jsonify(result)


@app.route("/api/stream/<task_id>")
def stream_task(task_id: str):
    """SSE stream for real-time progress of one task."""
    def generate():
        try:
            while True:
                with tasks_lock:
                    t = tasks.get(task_id)
                if not t:
                    yield f"data: {json.dumps({'error': 'not found'})}\n\n"
                    break
                yield f"data: {json.dumps(t)}\n\n"
                if t["status"] in ("done", "error"):
                    break
                time.sleep(0.5)
        except (GeneratorExit, ConnectionResetError, BrokenPipeError):
            # Client disconnected or pipe broken
            pass
        except Exception as e:
            # Other errors
            print(f"Streaming error: {e}")
    return Response(
        stream_with_context(generate()),
        mimetype="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.route("/api/tasks", methods=["GET"])
def list_tasks():
    """Return all known tasks (for batch monitoring)."""
    with tasks_lock:
        return jsonify(list(tasks.values()))


@app.route("/api/clear", methods=["DELETE"])
def clear_completed():
    """Remove completed/errored tasks older than 1 hour."""
    now = time.time()
    with tasks_lock:
        to_del = [
            tid for tid, t in tasks.items()
            if t["status"] in ("done", "error")
            and now - t.get("created_at", now) > 3600
        ]
        for tid in to_del:
            del tasks[tid]
    return jsonify({"deleted": len(to_del)})


# ─────────────────────────────────────────────
# Background Download Worker
# ─────────────────────────────────────────────

def _do_download(
    task_id: str,
    url: str,
    mode: str,
    fmt_id: str,
    quality: str,
    audio_format: str,
    custom_name: str,
):
    """Perform the actual yt-dlp download in a background thread."""
    with tasks_lock:
        tasks[task_id]["status"] = "downloading"

    try:
        # ── Determine output template ──────────────────────────────────
        if custom_name:
            safe_name = sanitize_filename(custom_name)
            outtmpl = str(DOWNLOAD_DIR / f"{safe_name}.%(ext)s")
        else:
            outtmpl = str(DOWNLOAD_DIR / "%(title)s_%(id)s.%(ext)s")

        # ── Build yt-dlp options by mode ──────────────────────────────
        if mode == "audio":
            # Without ffmpeg, download best audio-only stream as-is
            extra = {
                "format": "bestaudio/best",
                "outtmpl": outtmpl,
            }
        elif mode == "image":
            # Download best thumbnail
            extra = {
                "skip_download": True,
                "writethumbnail": True,
                "outtmpl": outtmpl,
            }
        else:
            # Video mode — use pre-merged formats only (no ffmpeg needed)
            if fmt_id:
                # Single format ID requested; fall back to best combined if merge fails
                fmt_str = fmt_id
            elif quality == "best":
                # Prefer best pre-merged mp4, then any pre-merged, then best overall
                fmt_str = "best[ext=mp4]/best"
            else:
                fmt_str = (
                    f"best[height<={quality}][ext=mp4]"
                    f"/best[height<={quality}]"
                    f"/best[ext=mp4]/best"
                )
            extra = {
                "format": fmt_str,
                "outtmpl": outtmpl,
            }

        opts = make_ydl_opts(task_id, extra, url=url)

        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=True)
            # Update title from actual metadata
            real_title = info.get("title", "")
            if real_title:
                with tasks_lock:
                    tasks[task_id]["title"] = real_title
            # Grab thumbnail if not set
            real_thumb = info.get("thumbnail", "")
            if real_thumb:
                with tasks_lock:
                    if not tasks[task_id].get("thumbnail"):
                        tasks[task_id]["thumbnail"] = real_thumb

        # ── Find the output file ───────────────────────────────────────
        prepared_filename = ydl.prepare_filename(info)
        filepath = Path(prepared_filename)

        # yt-dlp sometimes changes extension after post-processing
        if not filepath.exists():
            stem = filepath.stem
            candidates = list(DOWNLOAD_DIR.glob(f"{glob_escape(stem)}.*"))
            if candidates:
                filepath = candidates[0]

        # Guard: if the result is HTML, YouTube served a bot/consent page.
        # Delete the junk file and raise a clear error.
        if filepath.suffix.lower() == ".html":
            try:
                filepath.unlink(missing_ok=True)
            except Exception:
                pass
            raise yt_dlp.utils.DownloadError(
                "YouTube returned an HTML page instead of a video. "
                "Make sure you are signed in to YouTube in Safari or Chrome so cookies can be used."
            )

        filename = filepath.name if filepath.exists() else prepared_filename

        with tasks_lock:
            tasks[task_id]["status"] = "done"
            tasks[task_id]["progress"] = 100
            tasks[task_id]["filename"] = filename
            tasks[task_id]["filepath"] = str(filepath)
            tasks[task_id]["download_url"] = f"/downloads/{filename}"
            tasks[task_id]["speed"] = ""
            tasks[task_id]["eta"] = ""

    except yt_dlp.utils.DownloadError as e:
        _set_error(task_id, str(e))
    except Exception as e:
        _set_error(task_id, f"Unexpected error: {str(e)}")


def _set_error(task_id: str, msg: str):
    with tasks_lock:
        if task_id in tasks:
            tasks[task_id]["status"] = "error"
            tasks[task_id]["error"] = msg


# ─────────────────────────────────────────────
# Utility helpers
# ─────────────────────────────────────────────

def _human_size(size_bytes) -> str:
    if not size_bytes:
        return "Unknown"
    for unit in ("B", "KB", "MB", "GB"):
        if size_bytes < 1024:
            return f"{size_bytes:.1f} {unit}"
        size_bytes /= 1024
    return f"{size_bytes:.1f} TB"


def _format_duration(secs) -> str:
    if not secs:
        return ""
    secs = int(secs)
    h, remainder = divmod(secs, 3600)
    m, s = divmod(remainder, 60)
    if h:
        return f"{h}:{m:02}:{s:02}"
    return f"{m}:{s:02}"


def glob_escape(s: str) -> str:
    """Escape glob special characters."""
    return re.sub(r"([\[\]*?])", r"[\1]", s)


# ─────────────────────────────────────────────
# Entry Point
# ─────────────────────────────────────────────

if __name__ == "__main__":
    import os
    port = int(os.environ.get("PORT", 8080))
    print("=" * 60)
    print("  MediaVault — Local Media Downloader")
    print(f"  Running at: http://127.0.0.1:{port}")
    print("  Press CTRL+C to stop")
    print("=" * 60)
    app.run(host="0.0.0.0", port=port, debug=True, threaded=True)
