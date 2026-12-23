# server.py - Realtime web server backend (WebSocket + Chunked SSE + REST API)
# for the 3D Shape Sorting System on Raspberry Pi 5 (no third-party libraries required)

import argparse
import atexit
import base64
from collections import OrderedDict, deque
from datetime import datetime
import gzip
import hashlib
import hmac
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import itertools
import json
import mimetypes
import os
from pathlib import Path
import platform
import queue
import random
import re
import secrets
import shutil
import socket
import struct
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request


BASE_DIR = Path(__file__).resolve().parent
TEMPLATES_DIR = BASE_DIR / "templates"
STATIC_DIR = BASE_DIR / "static"
SNAPSHOTS_DIR = Path(
    os.environ.get("WEB_SNAPSHOTS_DIR") or (BASE_DIR.parent / "snapshots")
).resolve()
MAX_SNAPSHOTS = 10_000
MAX_EVENTS = 20_000
LIVE_INLINE_EVENTS = 64
LIVE_INLINE_SNAPSHOTS = 64
EVENTS_HISTORY_FILENAME = ".events_history.jsonl"
SNAPSHOT_EXTENSIONS = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
    ".svg": "image/svg+xml; charset=utf-8",
}
DESKTOP_DIR = Path.home() / "Desktop"
DESKTOP_AUTH_TXT = DESKTOP_DIR / "tai_khoan_web.txt"
DESKTOP_AUTH_JSON = DESKTOP_DIR / "tai_khoan_web.json"
USERS_FILE = BASE_DIR / "users.json"
TUNNEL_TOKEN_CANDIDATES = (
    DESKTOP_DIR / "cloudflare_token.txt",
    BASE_DIR.parent / "cloudflare_token.txt",
    BASE_DIR / "cloudflare_token.txt",
)

DEFAULT_HOST = "0.0.0.0"
DEFAULT_PORT = 8080
PUBLIC_DOMAIN_URL = os.environ.get("WEB_PUBLIC_URL", "https://3dshapes-detection.online")
ESP32_STALE_SECONDS = 5.0

# Credentials are never hard-coded in Git.
# They are read automatically from a local file on the Pi Desktop (~/Desktop/tai_khoan_web.txt),
# or from the WEB_ADMIN_USER / WEB_ADMIN_PASS environment variables, or from CLI flags.
ENV_ADMIN_USER = os.environ.get("WEB_ADMIN_USER")
ENV_ADMIN_PASS = os.environ.get("WEB_ADMIN_PASS")
ENV_AUTH_FILE = os.environ.get("WEB_AUTH_FILE")
SESSION_TTL_SECONDS = 12 * 3600
LOGIN_MAX_FAILURES = 10
LOGIN_WINDOW_SECONDS = 60.0
PBKDF2_ITERATIONS = 120_000

WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
SSE_PREAMBLE = (": stream-open " + ("." * 2048) + "\nretry: 1200\n\n").encode("ascii")

# Three fixed conveyor speed levels (% PWM) and the m/s conversion factor
SPEED_PRESETS = {
    "slow": 30,
    "medium": 60,
    "fast": 90,
}
MAX_SPEED_AT_100_PWM_MS = 0.20


def pwm_to_ms(pwm_percent):
    return round((max(0.0, float(pwm_percent)) / 100.0) * MAX_SPEED_AT_100_PWM_MS, 3)


def level_from_pwm(pwm_percent):
    pct = float(pwm_percent)
    if pct <= 0.5:
        return "stopped"
    return min(SPEED_PRESETS.items(), key=lambda kv: abs(pct - kv[1]))[0]


def get_local_ip():
    """Get the LAN IP address of the Raspberry Pi for remote access."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("8.8.8.8", 80))
        return sock.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        sock.close()


# ==================================================
# LOW-LEVEL RFC 6455 WEBSOCKET HELPERS (PURE STDLIB)
# ==================================================

def _read_exact(rfile, num_bytes):
    buf = bytearray()
    while len(buf) < num_bytes:
        chunk = rfile.read(num_bytes - len(buf))
        if not chunk:
            return None
        buf.extend(chunk)
    return bytes(buf)


def _ws_encode_frame(payload_bytes, opcode=0x1):
    length = len(payload_bytes)
    header = bytearray()
    header.append(0x80 | (opcode & 0x0F))
    if length < 126:
        header.append(length)
    elif length < 65536:
        header.append(126)
        header.extend(struct.pack("!H", length))
    else:
        header.append(127)
        header.extend(struct.pack("!Q", length))
    return bytes(header) + payload_bytes


def _ws_read_message(rfile):
    """Read one complete WebSocket message (fragmented frames supported)."""
    fragments = []
    msg_opcode = None

    while True:
        head = _read_exact(rfile, 2)
        if head is None:
            return None, None
        b1, b2 = head[0], head[1]
        fin = (b1 & 0x80) != 0
        opcode = b1 & 0x0F
        masked = (b2 & 0x80) != 0
        length = b2 & 0x7F

        if length == 126:
            ext = _read_exact(rfile, 2)
            if ext is None:
                return None, None
            length = struct.unpack("!H", ext)[0]
        elif length == 127:
            ext = _read_exact(rfile, 8)
            if ext is None:
                return None, None
            length = struct.unpack("!Q", ext)[0]

        if length > 262144:
            return 0x8, b""

        mask_key = _read_exact(rfile, 4) if masked else None
        if masked and mask_key is None:
            return None, None

        payload = _read_exact(rfile, length) if length > 0 else b""
        if payload is None:
            return None, None

        if masked and length > 0:
            payload = bytes(b ^ mask_key[i & 3] for i, b in enumerate(payload))

        # Control frames (Close=0x8, Ping=0x9, Pong=0xA) can arrive mid-fragment
        if opcode >= 0x8:
            return opcode, payload

        if opcode != 0x0:
            msg_opcode = opcode
            fragments = [payload]
        else:
            fragments.append(payload)

        if fin:
            return (msg_opcode or 0x1), b"".join(fragments)


# ==================================================
# STATIC ASSET GZIP & ETAG CACHE
# ==================================================

class StaticAssetCache:
    """In-RAM Gzip + ETag response cache that makes the UI load fast through an SSH tunnel."""

    def __init__(self):
        self._lock = threading.Lock()
        self._entries = {}

    def get(self, file_path, content_type=None):
        try:
            st = file_path.stat()
        except OSError:
            return None

        key = str(file_path)
        sig = (st.st_mtime_ns, st.st_size)

        with self._lock:
            cached = self._entries.get(key)
            if cached is not None and cached["sig"] == sig:
                return cached

        raw_bytes = file_path.read_bytes()
        if content_type is None:
            guessed, _ = mimetypes.guess_type(key)
            content_type = guessed or "application/octet-stream"
            if content_type.startswith("text/") or content_type in (
                "application/javascript",
                "application/json",
                "image/svg+xml",
            ):
                content_type += "; charset=utf-8"

        compressible = any(
            token in content_type
            for token in ("text/", "javascript", "json", "svg", "xml")
        )
        gzip_bytes = (
            gzip.compress(raw_bytes, compresslevel=6)
            if compressible and len(raw_bytes) >= 256
            else None
        )
        etag = f'W/"{st.st_mtime_ns:x}-{st.st_size:x}"'

        entry = {
            "sig": sig,
            "raw": raw_bytes,
            "gzip": gzip_bytes,
            "content_type": content_type,
            "etag": etag,
        }
        with self._lock:
            self._entries[key] = entry
        return entry


asset_cache = StaticAssetCache()


# ==================================================
# SNAPSHOT STORAGE MANAGER (FIFO 10,000 IMAGES CAP)
# ==================================================

# Fixed shape -> cylinder assignment matching ESP32 firmware (MASK1/MASK2/MASK3):
#   Xilanh 1 = Cube, Xilanh 2 = Cylinder, Xilanh 3 = Cuboid
SHAPE_TO_CYLINDER = {"Cuboid": 3, "Cube": 1, "Cylinder": 2}

class SnapshotManager:
    """
    Manages the dedicated object-snapshot folder (snapshots/) on the Raspberry Pi 5:
    - Creates snapshots/ automatically if missing.
    - Keeps at most 10,000 images (O(1) FIFO): beyond 10,000 the oldest image is deleted.
    - Stores full metadata per image to show the whole snapshot list and log on the web UI.
    - Clears the folder when the operator presses "Reset" (/api/reset).
    - Keeps the 16 newest images in RAM so they reach the web UI without touching the SD card.
    """

    _FNAME_PATTERN = re.compile(
        r"^snap_(\d{8}_\d{6})(?:_(\d+))?_(\d+)_([A-Za-z0-9]+)\.[A-Za-z0-9]+$"
    )
    _SHAPE_TO_CYL = SHAPE_TO_CYLINDER

    def __init__(self, snapshots_dir=SNAPSHOTS_DIR, max_files=MAX_SNAPSHOTS):
        self._lock = threading.Lock()
        self.snapshots_dir = Path(snapshots_dir).resolve()
        self.max_files = max(1, int(max_files))
        self._files = deque()
        self._meta = {}
        self._ram_cache = OrderedDict()
        self._ram_cache_limit = 16
        self._seq = 0
        self._capture_total = 0
        self._shape_counts = {}
        self._init_directory()

    def _parse_filename_meta(self, fname, mtime_ns=None):
        m = self._FNAME_PATTERN.match(fname)
        if m:
            ts_part, us_part, seq_part, shape_tag = (
                m.group(1),
                m.group(2),
                m.group(3),
                m.group(4),
            )
            try:
                if us_part:
                    dt = datetime.strptime(f"{ts_part}_{us_part[:6].ljust(6, '0')}", "%Y%m%d_%H%M%S_%f")
                else:
                    dt = datetime.strptime(ts_part, "%Y%m%d_%H%M%S")
                ts_val = round(dt.timestamp(), 3)
                time_str = dt.strftime("%H:%M:%S")
            except ValueError:
                now_dt = datetime.fromtimestamp(mtime_ns / 1e9) if mtime_ns else datetime.now()
                ts_val = round(now_dt.timestamp(), 3)
                time_str = now_dt.strftime("%H:%M:%S")
            try:
                parsed_seq = int(seq_part)
            except ValueError:
                parsed_seq = 0
            return shape_tag, ts_val, time_str, parsed_seq

        now_dt = datetime.fromtimestamp(mtime_ns / 1e9) if mtime_ns else datetime.now()
        return "Object", round(now_dt.timestamp(), 3), now_dt.strftime("%H:%M:%S"), 0

    def _build_record_unlocked(
        self,
        filename,
        shape_tag,
        ts_val,
        time_str,
        confidence=None,
        target_cylinder=None,
        conveyor_running=None,
    ):
        self._capture_total += 1
        prev_shape_cnt = self._shape_counts.get(shape_tag, 0) + 1
        self._shape_counts[shape_tag] = prev_shape_cnt
        cyl = (
            target_cylinder
            if target_cylinder is not None
            else self._SHAPE_TO_CYL.get(shape_tag)
        )
        rec = {
            "seq": self._capture_total,
            "filename": filename,
            "url": f"/snapshots/{filename}",
            "shape": shape_tag,
            "confidence": round(float(confidence), 3) if confidence is not None else None,
            "time": time_str,
            "timestamp": ts_val,
            "target_cylinder": cyl,
            "conveyor_running": conveyor_running,
            "capture_seq": prev_shape_cnt,
        }
        self._meta[filename] = rec
        return rec

    def _init_directory(self):
        with self._lock:
            self.snapshots_dir.mkdir(parents=True, exist_ok=True)
            existing = []
            try:
                with os.scandir(self.snapshots_dir) as it:
                    for entry in it:
                        if entry.name.startswith(".") or not entry.is_file():
                            continue
                        ext = Path(entry.name).suffix.lower()
                        if ext not in SNAPSHOT_EXTENSIONS:
                            continue
                        try:
                            st = entry.stat()
                            existing.append((st.st_mtime_ns, entry.name))
                        except OSError:
                            continue
            except OSError:
                existing = []

            existing.sort(key=lambda item: (item[0], item[1]))
            mtime_map = {name: m_ns for m_ns, name in existing}
            self._files = deque(name for _, name in existing)
            self._meta.clear()
            self._capture_total = 0
            self._shape_counts.clear()
            self._prune_excess_unlocked()

            max_parsed_seq = 0
            for fname in self._files:
                shape_tag, ts_val, time_str, parsed_seq = self._parse_filename_meta(
                    fname, mtime_ns=mtime_map.get(fname)
                )
                if parsed_seq > max_parsed_seq:
                    max_parsed_seq = parsed_seq
                self._build_record_unlocked(fname, shape_tag, ts_val, time_str)
            self._seq = max(max_parsed_seq, len(self._files)) % 1_000_000

    def _prune_excess_unlocked(self):
        while len(self._files) > self.max_files:
            oldest_name = self._files.popleft()
            self._ram_cache.pop(oldest_name, None)
            self._meta.pop(oldest_name, None)
            try:
                os.unlink(self.snapshots_dir / oldest_name)
            except OSError:
                pass

    def save_snapshot(
        self,
        image_bytes,
        shape_name="Object",
        ext=".jpg",
        confidence=None,
        target_cylinder=None,
        conveyor_running=None,
    ):
        if not image_bytes:
            return None

        ext_clean = str(ext or ".jpg").lower()
        if not ext_clean.startswith("."):
            ext_clean = "." + ext_clean
        if ext_clean not in SNAPSHOT_EXTENSIONS:
            ext_clean = ".jpg"

        shape_tag = re.sub(r"[^A-Za-z0-9]+", "", str(shape_name or "Object")) or "Object"
        content_type = SNAPSHOT_EXTENSIONS[ext_clean]
        raw_bytes = bytes(image_bytes)

        with self._lock:
            self.snapshots_dir.mkdir(parents=True, exist_ok=True)
            self._seq = (self._seq + 1) % 1_000_000
            now_dt = datetime.now()
            ts_str = now_dt.strftime("%Y%m%d_%H%M%S_%f")
            filename = f"snap_{ts_str}_{self._seq:06d}_{shape_tag}{ext_clean}"
            target_path = self.snapshots_dir / filename

            try:
                target_path.write_bytes(raw_bytes)
            except OSError as err:
                print(f"[SNAPSHOT ERROR] Could not save image {target_path}: {err}")
                return None

            self._files.append(filename)
            self._ram_cache[filename] = (raw_bytes, content_type)
            while len(self._ram_cache) > self._ram_cache_limit:
                self._ram_cache.popitem(last=False)

            rec = self._build_record_unlocked(
                filename,
                shape_tag,
                round(now_dt.timestamp(), 3),
                now_dt.strftime("%H:%M:%S"),
                confidence=confidence,
                target_cylinder=target_cylinder,
                conveyor_running=conveyor_running,
            )
            self._prune_excess_unlocked()
            total_now = len(self._files)

        return {
            "seq": rec["seq"],
            "filename": filename,
            "url": f"/snapshots/{filename}",
            "count": total_now,
            "max": self.max_files,
        }

    def get_snapshot_bytes(self, filename):
        clean_name = str(filename or "").strip()
        if (
            not clean_name
            or "/" in clean_name
            or "\\" in clean_name
            or ".." in clean_name
            or clean_name.startswith(".")
        ):
            return None

        ext = Path(clean_name).suffix.lower()
        content_type = SNAPSHOT_EXTENSIONS.get(ext)
        if content_type is None:
            return None

        with self._lock:
            cached = self._ram_cache.get(clean_name)
            if cached is not None:
                return cached

        target = (self.snapshots_dir / clean_name).resolve()
        if self.snapshots_dir not in target.parents or not target.is_file():
            return None

        try:
            raw_bytes = target.read_bytes()
        except OSError:
            return None

        return raw_bytes, content_type

    def clear_all(self):
        removed = 0
        with self._lock:
            self._files.clear()
            self._meta.clear()
            self._ram_cache.clear()
            self._seq = 0
            self._capture_total = 0
            self._shape_counts.clear()
            if self.snapshots_dir.is_dir():
                try:
                    with os.scandir(self.snapshots_dir) as it:
                        for entry in it:
                            if entry.name == EVENTS_HISTORY_FILENAME:
                                try:
                                    os.unlink(entry.path)
                                except OSError:
                                    pass
                                continue
                            if entry.name.startswith("."):
                                continue
                            try:
                                if entry.is_dir(follow_symlinks=False):
                                    shutil.rmtree(entry.path, ignore_errors=True)
                                else:
                                    os.unlink(entry.path)
                                    removed += 1
                            except OSError:
                                pass
                except OSError:
                    pass
            else:
                self.snapshots_dir.mkdir(parents=True, exist_ok=True)
        print(f"[SNAPSHOT] Cleared {removed} images in {self.snapshots_dir}")
        return removed

    def reset_memory_state(self):
        """Invalidate the camera process cache when running in two-process bridge mode."""
        with self._lock:
            self._files.clear()
            self._meta.clear()
            self._ram_cache.clear()
            self._seq = 0
            self._capture_total = 0
            self._shape_counts.clear()

    def _extract_clean_filename(self, snap_url):
        u = str(snap_url or "").strip()
        if u.startswith("/snapshots/"):
            clean_name = urllib.parse.unquote(u[len("/snapshots/"):]).split("?", 1)[0].strip()
        else:
            clean_name = u.split("?", 1)[0].strip()
        if (
            not clean_name
            or "/" in clean_name
            or "\\" in clean_name
            or ".." in clean_name
            or clean_name.startswith(".")
        ):
            return None
        return clean_name

    def update_snapshot_meta(self, snap_url, **fields):
        clean_name = self._extract_clean_filename(snap_url)
        if not clean_name:
            return None
        with self._lock:
            rec = self._meta.get(clean_name)
            if rec is None:
                return None
            for k, v in fields.items():
                if v is not None:
                    if k == "confidence":
                        rec[k] = round(float(v), 3)
                    else:
                        rec[k] = v
            return dict(rec)

    def sync_external_url(self, snap_url, **meta_updates):
        """
        Validate the /snapshots/<filename> path and sync the FIFO list when images are
        written by the bridge camera process (or reject images removed by Reset).
        """
        u = str(snap_url or "").strip()
        if not u.startswith("/snapshots/"):
            return True
        clean_name = self._extract_clean_filename(u)
        if not clean_name:
            return False

        with self._lock:
            already_tracked = clean_name in self._meta
            if not already_tracked:
                target = self.snapshots_dir / clean_name
                if not target.is_file():
                    return False
                try:
                    mtime_ns = target.stat().st_mtime_ns
                except OSError:
                    mtime_ns = None
                self._files.append(clean_name)
                shape_tag, ts_val, time_str, _ = self._parse_filename_meta(
                    clean_name, mtime_ns=mtime_ns
                )
                self._build_record_unlocked(clean_name, shape_tag, ts_val, time_str)
                self._prune_excess_unlocked()

            rec = self._meta.get(clean_name)
            if rec is not None and meta_updates:
                for k, v in meta_updates.items():
                    if v is not None:
                        rec[k] = round(float(v), 3) if k == "confidence" else v
            return True

    def list_snapshots(self, newest_first=True, limit=None, after_seq=0):
        min_seq = max(0, int(after_seq or 0))
        max_items = int(limit) if (limit is not None and int(limit) > 0) else None
        result = []
        with self._lock:
            iterable = reversed(self._files) if newest_first else self._files
            for fname in iterable:
                rec = self._meta.get(fname)
                if rec is None:
                    continue
                if min_seq > 0 and rec.get("seq", 0) <= min_seq:
                    if newest_first:
                        break
                    continue
                result.append(dict(rec))
                if max_items is not None and len(result) >= max_items:
                    break
        return result

    def inspect_existing_by_shape(self, valid_shapes=("Cuboid", "Cube", "Cylinder")):
        """Reload all images and the latest image per shape from snapshots/ at startup."""
        valid_set = set(valid_shapes)
        latest_overall = None
        latest_by_shape = {s: None for s in valid_shapes}
        counts_by_shape = {s: 0 for s in valid_shapes}

        all_recs = self.list_snapshots(newest_first=False)
        for rec in all_recs:
            shape_tag = rec.get("shape")
            if shape_tag in valid_set:
                counts_by_shape[shape_tag] += 1
                latest_by_shape[shape_tag] = rec
            latest_overall = rec

        return {
            "all_snapshots": all_recs,
            "latest_overall": latest_overall,
            "latest_by_shape": latest_by_shape,
            "counts_by_shape": counts_by_shape,
            "total": sum(counts_by_shape.values()),
        }

    def count(self):
        with self._lock:
            return len(self._files)


snapshot_manager = SnapshotManager()


# ==================================================
# AUTHENTICATION MANAGER
# ==================================================

class AuthManager:
    """Login management from a local file on the Pi with HMAC-signed tokens (sessions survive script restarts)."""

    def __init__(self):
        self._lock = threading.Lock()
        self._users = {}
        self._sessions = {}
        self._revoked_tokens = {}
        self._failed_attempts = {}
        self._override_user = None
        self._override_pass = None
        self._custom_auth_file = Path(ENV_AUTH_FILE).expanduser() if ENV_AUTH_FILE else None
        self._watched_sig = None
        self._loaded_sources = []
        self._host_tag = socket.gethostname()
        self.reload_users()

    def _hash_password(self, password, salt):
        return hashlib.pbkdf2_hmac(
            "sha256",
            str(password).encode("utf-8"),
            salt,
            PBKDF2_ITERATIONS,
        )

    def _strip_optional_quotes(self, val):
        text = str(val or "").strip()
        if len(text) >= 2 and text[0] == text[-1] and text[0] in ("'", '"'):
            return text[1:-1]
        return text

    def _register_user_unlocked(self, username, password, role="admin"):
        uname = self._strip_optional_quotes(username)
        if not uname or password is None:
            return False
        pw_clean = self._strip_optional_quotes(password)
        if not pw_clean:
            return False
        # Per-machine + per-username salt keeps the HMAC signature valid across Python restarts,
        # but immediately invalidates old tokens if the password in tai_khoan_web.txt changes
        salt = hashlib.sha256(
            f"pi3d-auth-v2:{self._host_tag}:{uname}".encode("utf-8")
        ).digest()[:16]
        pw_hash = self._hash_password(pw_clean, salt)
        self._users[uname] = {
            "username": uname,
            "role": str(role or "admin"),
            "salt": salt,
            "pw_hash": pw_hash,
        }
        return True

    def _candidate_files_unlocked(self):
        files = []
        if self._custom_auth_file is not None:
            files.append(self._custom_auth_file)
        files.extend([DESKTOP_AUTH_TXT, DESKTOP_AUTH_JSON, USERS_FILE])
        seen = set()
        unique_files = []
        for path in files:
            resolved = str(path)
            if resolved not in seen:
                seen.add(resolved)
                unique_files.append(path)
        return unique_files

    def _compute_files_signature_unlocked(self):
        sig = []
        for path in self._candidate_files_unlocked():
            try:
                st = path.stat()
                sig.append((str(path), True, st.st_mtime_ns, st.st_size))
            except OSError:
                sig.append((str(path), False, 0, 0))
        return tuple(sig)

    def _load_json_data_unlocked(self, raw):
        count = 0
        if isinstance(raw, dict):
            if "username" in raw and "password" in raw:
                if self._register_user_unlocked(
                    raw.get("username"),
                    raw.get("password"),
                    role=raw.get("role", "admin"),
                ):
                    count += 1
            else:
                for uname, pw in raw.items():
                    if isinstance(pw, dict):
                        ok = self._register_user_unlocked(
                            uname,
                            pw.get("password"),
                            role=pw.get("role", "operator"),
                        )
                    else:
                        ok = self._register_user_unlocked(uname, pw, role="operator")
                    if ok:
                        count += 1
        elif isinstance(raw, list):
            for item in raw:
                if isinstance(item, dict):
                    if self._register_user_unlocked(
                        item.get("username"),
                        item.get("password"),
                        role=item.get("role", "operator"),
                    ):
                        count += 1
        return count

    def _load_text_or_json_file_unlocked(self, file_path):
        content = file_path.read_text(encoding="utf-8-sig").strip()
        if not content:
            return 0

        if content[0] in ("{", "["):
            return self._load_json_data_unlocked(json.loads(content))

        lines = [
            ln.strip()
            for ln in content.splitlines()
            if ln.strip() and not ln.strip().startswith("#")
        ]
        if not lines:
            return 0

        kv_user = None
        kv_pass = None
        kv_role = "admin"
        colon_pairs = []

        for ln in lines:
            if "=" in ln:
                key, val = ln.split("=", 1)
                k_norm = key.strip().lower()
                if k_norm in ("username", "user", "tai_khoan", "taikhoan", "account"):
                    kv_user = val.strip()
                elif k_norm in ("password", "pass", "pwd", "mat_khau", "matkhau"):
                    kv_pass = val.strip()
                elif k_norm == "role":
                    kv_role = val.strip() or "admin"
            elif ":" in ln:
                u_part, p_part = ln.split(":", 1)
                colon_pairs.append((u_part.strip(), p_part.strip()))

        added = 0
        if kv_user is not None and kv_pass is not None:
            if self._register_user_unlocked(kv_user, kv_pass, role=kv_role):
                added += 1
        for u_part, p_part in colon_pairs:
            if self._register_user_unlocked(u_part, p_part, role="admin"):
                added += 1

        # Also supports the minimal 2-line format (line 1: username, line 2: password)
        if added == 0 and len(lines) == 2 and "=" not in lines[0] and ":" not in lines[0]:
            if self._register_user_unlocked(lines[0], lines[1], role="admin"):
                added += 1

        return added

    def _reload_unlocked(self):
        self._users.clear()
        self._loaded_sources = []

        # 1. Load from the local file on the Pi Desktop (~/Desktop/tai_khoan_web.txt, ...)
        for file_path in self._candidate_files_unlocked():
            if not file_path.is_file():
                continue
            try:
                added = self._load_text_or_json_file_unlocked(file_path)
                if added > 0:
                    self._loaded_sources.append(str(file_path))
            except Exception as err:
                print(f"[AUTH WARN] Could not read credentials file {file_path}: {err}")

        # 2. Load from environment variables or CLI flags (if passed directly)
        cli_or_env_user = self._override_user if self._override_user else ENV_ADMIN_USER
        cli_or_env_pass = (
            self._override_pass if self._override_pass is not None else ENV_ADMIN_PASS
        )
        if cli_or_env_user and cli_or_env_pass:
            if self._register_user_unlocked(cli_or_env_user, cli_or_env_pass, role="admin"):
                src = "CLI (--auth-user)" if self._override_user else "ENV (WEB_ADMIN_USER)"
                self._loaded_sources.append(src)

        self._watched_sig = self._compute_files_signature_unlocked()

    def reload_users(self, override_user=None, override_pass=None, auth_file=None):
        with self._lock:
            if override_user is not None:
                self._override_user = override_user
            if override_pass is not None:
                self._override_pass = override_pass
            if auth_file is not None:
                self._custom_auth_file = Path(auth_file).expanduser()
            self._reload_unlocked()

    def _refresh_if_changed_unlocked(self):
        current_sig = self._compute_files_signature_unlocked()
        if current_sig != self._watched_sig:
            self._reload_unlocked()

    def describe_status(self):
        with self._lock:
            self._refresh_if_changed_unlocked()
            count = len(self._users)
            if count > 0:
                sources_str = ", ".join(self._loaded_sources)
                return f"Loaded {count} control account(s) from: {sources_str}"
            target_path = self._custom_auth_file or DESKTOP_AUTH_TXT
            return (
                f"NO ACCOUNT CONFIGURED (create {target_path} "
                f"with two lines: username=... and password=...)"
            )

    def _cleanup_unlocked(self, now):
        expired_tokens = [
            tok for tok, sess in self._sessions.items()
            if sess["expires_at"] <= now
        ]
        for tok in expired_tokens:
            self._sessions.pop(tok, None)

        expired_revoked = [
            tok for tok, exp_at in self._revoked_tokens.items()
            if exp_at <= now
        ]
        for tok in expired_revoked:
            self._revoked_tokens.pop(tok, None)

        stale_ips = []
        for ip, timestamps in self._failed_attempts.items():
            while timestamps and (now - timestamps[0]) > LOGIN_WINDOW_SECONDS:
                timestamps.popleft()
            if not timestamps:
                stale_ips.append(ip)
        for ip in stale_ips:
            self._failed_attempts.pop(ip, None)

    def _issue_signed_token_unlocked(self, user_rec, now):
        exp_ts = int(now + SESSION_TTL_SECONDS)
        claims = {
            "u": user_rec["username"],
            "r": user_rec["role"],
            "exp": exp_ts,
            "n": secrets.token_hex(6),
        }
        claims_raw = json.dumps(claims, separators=(",", ":")).encode("utf-8")
        body_b64 = base64.urlsafe_b64encode(claims_raw).decode("ascii").rstrip("=")
        sig_bytes = hmac.new(
            user_rec["pw_hash"],
            body_b64.encode("ascii"),
            hashlib.sha256,
        ).digest()
        sig_b64 = base64.urlsafe_b64encode(sig_bytes).decode("ascii").rstrip("=")
        return f"{body_b64}.{sig_b64}", exp_ts

    def _verify_signed_token_unlocked(self, tok, now):
        if "." not in tok or tok in self._revoked_tokens:
            return None
        body_b64, sig_b64 = tok.split(".", 1)
        if not body_b64 or not sig_b64:
            return None
        try:
            pad = "=" * ((4 - (len(body_b64) % 4)) % 4)
            claims = json.loads(base64.urlsafe_b64decode((body_b64 + pad).encode("ascii")).decode("utf-8"))
        except Exception:
            return None
        if not isinstance(claims, dict):
            return None
        exp_ts = float(claims.get("exp") or 0)
        if exp_ts <= now:
            return None
        uname = str(claims.get("u") or "")
        user_rec = self._users.get(uname)
        if user_rec is None:
            return None
        expected_sig = hmac.new(
            user_rec["pw_hash"],
            body_b64.encode("ascii"),
            hashlib.sha256,
        ).digest()
        expected_b64 = base64.urlsafe_b64encode(expected_sig).decode("ascii").rstrip("=")
        if not hmac.compare_digest(sig_b64, expected_b64):
            return None
        return {
            "username": user_rec["username"],
            "role": user_rec["role"],
        }

    def authenticate(self, username, password, client_ip="unknown"):
        uname = str(username or "").strip()
        pw = str(password or "")
        now = time.time()

        with self._lock:
            self._refresh_if_changed_unlocked()
            self._cleanup_unlocked(now)

            if not self._users:
                target_path = self._custom_auth_file or DESKTOP_AUTH_TXT
                return (
                    None,
                    f"The Raspberry Pi has no local credentials file ({target_path}). Create it on the Pi Desktop.",
                    HTTPStatus.SERVICE_UNAVAILABLE,
                )

            attempts = self._failed_attempts.get(client_ip)
            if attempts and len(attempts) >= LOGIN_MAX_FAILURES:
                return (
                    None,
                    "Too many failed attempts. Please wait 1 minute and try again.",
                    HTTPStatus.TOO_MANY_REQUESTS,
                )

            user_rec = self._users.get(uname)
            valid = False
            if user_rec is not None:
                candidate_hash = self._hash_password(pw, user_rec["salt"])
                valid = hmac.compare_digest(candidate_hash, user_rec["pw_hash"])

            if not valid:
                if client_ip not in self._failed_attempts:
                    self._failed_attempts[client_ip] = deque()
                self._failed_attempts[client_ip].append(now)
                return (
                    None,
                    "Invalid username or password",
                    HTTPStatus.UNAUTHORIZED,
                )

            self._failed_attempts.pop(client_ip, None)
            token, exp_ts = self._issue_signed_token_unlocked(user_rec, now)
            session_user = {
                "username": user_rec["username"],
                "role": user_rec["role"],
            }
            self._sessions[token] = {
                "user": session_user,
                "expires_at": exp_ts,
            }

            return (
                {
                    "token": token,
                    "user": session_user,
                    "expires_in": SESSION_TTL_SECONDS,
                },
                None,
                HTTPStatus.OK,
            )

    def verify_token(self, token):
        tok = str(token or "").strip()
        if not tok:
            return None
        now = time.time()
        with self._lock:
            if tok in self._revoked_tokens:
                return None
            self._refresh_if_changed_unlocked()
            signed_user = self._verify_signed_token_unlocked(tok, now)
            if signed_user is not None:
                return signed_user
            sess = self._sessions.get(tok)
            if sess is None:
                return None
            if sess["expires_at"] <= now:
                self._sessions.pop(tok, None)
                return None
            return dict(sess["user"])

    def revoke_token(self, token):
        tok = str(token or "").strip()
        if not tok:
            return
        with self._lock:
            self._sessions.pop(tok, None)
            self._revoked_tokens[tok] = time.time() + SESSION_TTL_SECONDS


# ==================================================
# REAL-TIME SYSTEM STATE STORE
# ==================================================

class SystemStateStore:
    """Thread-safe realtime state store with packet debouncing and instant event broadcast."""

    def __init__(self):
        self._lock = threading.Lock()
        self._subscribers = set()
        self._event_seq = 0
        self._state_seq = 0
        self._batch_id = f"{int(time.time() * 1000)}-{secrets.token_hex(3)}"
        self._history_file = snapshot_manager.snapshots_dir / EVENTS_HISTORY_FILENAME

        self._counts = {
            "Cube": 0,
            "Cuboid": 0,
            "Cylinder": 0,
        }
        self._conveyor = {
            "speed_percent": 0.0,
            "target_percent": SPEED_PRESETS["medium"],
            "speed_ms": 0.0,
            "target_ms": pwm_to_ms(SPEED_PRESETS["medium"]),
            "max_speed_ms": MAX_SPEED_AT_100_PWM_MS,
            "level": "medium",
            "mode": "stopped",
            "running": False,
        }
        self._detection_enabled = True
        self._detected_by_shape = {
            "Cuboid": 0,
            "Cube": 0,
            "Cylinder": 0,
        }
        self._transit_snaps = {
            "Cuboid": deque(maxlen=MAX_SNAPSHOTS),
            "Cube": deque(maxlen=MAX_SNAPSHOTS),
            "Cylinder": deque(maxlen=MAX_SNAPSHOTS),
        }
        self._waiting_belt_snap = None
        self._vision = {
            "stage": "idle",        # "idle" | "scanning" | "confirmed" | "paused"
            "shape": None,          # "Cube" | "Cuboid" | "Cylinder" | None
            "class_id": None,
            "target_cylinder": None,
            "confidence": None,
            "fps": 0.0,
            "inference_ms": 0.0,
            "detected_total": 0,
            "detected_by_shape": dict(self._detected_by_shape),
            "in_transit_count": 0,
            "last_detected_shape": None,
            "last_detected_at": None,
            "snapshot_url": None,
            "last_snapshot_url": None,
            "last_snapshot_shape": None,
            "last_snapshot_confidence": None,
            "last_snapshot_at": None,
            "last_snapshot_time": None,
            "object_id": None,
            "active_objects": [],
        }
        self._counted_object_ids = set()
        self._shape_snapshots = {
            "Cuboid": None,
            "Cube": None,
            "Cylinder": None,
        }
        self._cylinders = {
            "xilanh1": {
                "push_count": 0,
                "mapped_class": "Cube",
                "last_pushed_at": None,
            },
            "xilanh2": {
                "push_count": 0,
                "mapped_class": "Cylinder",
                "last_pushed_at": None,
            },
            "xilanh3": {
                "push_count": 0,
                "mapped_class": "Cuboid",
                "last_pushed_at": None,
            },
        }
        self._speed_handler = None
        self._conveyor_handler = None
        self._detection_handler = None
        self._reset_handler = None

        self._pending_bridge_speed_level = None
        self._pending_bridge_conveyor_running = None
        self._pending_bridge_detection_enabled = None
        self._pending_bridge_reset = False

        # Prevent state flicker when a control command was just sent but stale telemetry is still in flight
        self._cmd_running_until = 0.0
        self._cmd_running_target = None
        self._cmd_speed_until = 0.0
        self._cmd_speed_target = None

        # Drop duplicate unchanged periodic telemetry to save SSH tunnel bandwidth
        self._last_tel_sig = None
        self._last_tel_broadcast_at = 0.0

        self._esp32_connected = False
        self._esp32_virtual = False
        self._last_esp32_seen = 0.0
        self._last_cylinder_message = None
        self._events = deque(maxlen=MAX_EVENTS)
        self._started_at = time.time()
        self._restore_existing_snapshots()

    def _append_event_to_disk_unlocked(self, evt):
        try:
            self._history_file.parent.mkdir(parents=True, exist_ok=True)
            line = json.dumps(evt, ensure_ascii=False, separators=(",", ":")) + "\n"
            with self._history_file.open("a", encoding="utf-8") as fp:
                fp.write(line)
            if self._event_seq > MAX_EVENTS and (self._event_seq % 2000) == 0:
                self._compact_history_file_unlocked()
        except OSError:
            pass

    def _compact_history_file_unlocked(self):
        try:
            tmp_file = self._history_file.with_suffix(".tmp")
            with tmp_file.open("w", encoding="utf-8") as fp:
                for item in reversed(self._events):
                    fp.write(json.dumps(item, ensure_ascii=False, separators=(",", ":")) + "\n")
            tmp_file.replace(self._history_file)
        except OSError:
            pass

    def _append_event_unlocked(self, evt, persist=True):
        self._events.appendleft(evt)
        if persist:
            self._append_event_to_disk_unlocked(evt)

    def _restore_existing_snapshots(self):
        shape_to_cyl = SHAPE_TO_CYLINDER
        restored = snapshot_manager.inspect_existing_by_shape()
        all_snaps = restored["all_snapshots"]
        existing_urls = {rec["url"] for rec in all_snaps}
        logged_detect_urls = set()

        if self._history_file.is_file():
            try:
                raw_lines = self._history_file.read_text(encoding="utf-8").splitlines()
            except OSError:
                raw_lines = []
            for raw_ln in raw_lines:
                ln = raw_ln.strip()
                if not ln:
                    continue
                try:
                    evt = json.loads(ln)
                except json.JSONDecodeError:
                    continue
                if not isinstance(evt, dict):
                    continue

                eid = int(evt.get("id") or 0)
                if eid <= 0:
                    eid = self._event_seq + 1
                    evt["id"] = eid
                if eid > self._event_seq:
                    self._event_seq = eid

                s_url = evt.get("snapshot_url")
                if (
                    isinstance(s_url, str)
                    and s_url.startswith("/snapshots/")
                    and s_url not in existing_urls
                ):
                    evt["snapshot_url"] = None
                    s_url = None

                kind = evt.get("kind")
                sh = evt.get("shape")
                if kind == "detect":
                    if sh in self._detected_by_shape:
                        self._detected_by_shape[sh] += 1
                        evt.setdefault("capture_seq", self._detected_by_shape[sh])
                    if s_url:
                        logged_detect_urls.add(s_url)
                        updated_rec = snapshot_manager.update_snapshot_meta(
                            s_url,
                            confidence=evt.get("confidence"),
                            target_cylinder=evt.get("target_cylinder"),
                            conveyor_running=evt.get("conveyor_running"),
                            capture_seq=evt.get("capture_seq") or self._detected_by_shape.get(sh, 1),
                            event_id=eid,
                        )
                        if sh in self._shape_snapshots and updated_rec is not None:
                            self._shape_snapshots[sh] = updated_rec
                elif kind == "push":
                    is_man = bool(evt.get("manual", False))
                    if sh in self._counts and not is_man:
                        self._counts[sh] += 1
                        evt.setdefault("push_seq", self._counts[sh])
                    for c_num in evt.get("cylinders") or []:
                        ck = f"xilanh{c_num}"
                        if ck in self._cylinders:
                            self._cylinders[ck]["push_count"] += 1
                            self._cylinders[ck]["last_pushed_at"] = evt.get("timestamp")
                    if evt.get("raw"):
                        self._last_cylinder_message = evt["raw"]

                self._events.appendleft(evt)

        # Rebuild log entries for snapshot files on disk that are missing from the event history
        backfilled = []
        for rec in all_snaps:
            sh = rec.get("shape") or "Object"
            if rec["url"] in logged_detect_urls:
                if sh in self._shape_snapshots and self._shape_snapshots[sh] is None:
                    self._shape_snapshots[sh] = dict(rec)
                continue

            if sh in self._detected_by_shape:
                self._detected_by_shape[sh] += 1
            cap_seq = self._detected_by_shape.get(sh, rec.get("capture_seq") or 1)
            tcyl = rec.get("target_cylinder") or shape_to_cyl.get(sh)
            self._event_seq += 1
            updated_rec = snapshot_manager.update_snapshot_meta(
                rec["url"],
                capture_seq=cap_seq,
                target_cylinder=tcyl,
                event_id=self._event_seq,
            )
            if sh in self._shape_snapshots:
                self._shape_snapshots[sh] = updated_rec or dict(
                    rec, capture_seq=cap_seq, target_cylinder=tcyl
                )

            bf_evt = {
                "id": self._event_seq,
                "kind": "detect",
                "time": rec.get("time") or "",
                "timestamp": rec.get("timestamp") or time.time(),
                "cylinders": [],
                "target_cylinder": tcyl,
                "conveyor_running": rec.get("conveyor_running"),
                "shape": sh,
                "confidence": rec.get("confidence"),
                "capture_seq": cap_seq,
                "snapshot_url": rec["url"],
                "manual": False,
                "virtual": False,
                "raw": f"camera:{sh.lower()}" + (f" -> khay {tcyl}" if tcyl else ""),
            }
            self._events.appendleft(bf_evt)
            backfilled.append(bf_evt)

        for bf_evt in backfilled:
            self._append_event_to_disk_unlocked(bf_evt)

        for skey, srec in restored["latest_by_shape"].items():
            if self._shape_snapshots.get(skey) is None and srec is not None:
                self._shape_snapshots[skey] = dict(srec)

        self._vision["detected_by_shape"] = dict(self._detected_by_shape)
        self._vision["detected_total"] = sum(self._detected_by_shape.values())
        latest_all = snapshot_manager.list_snapshots(newest_first=True, limit=1)
        overall = latest_all[0] if latest_all else restored["latest_overall"]
        if overall is not None:
            self._vision["last_snapshot_url"] = overall["url"]
            self._vision["last_snapshot_shape"] = overall["shape"]
            self._vision["last_snapshot_confidence"] = overall.get("confidence")
            self._vision["last_snapshot_at"] = overall["timestamp"]
            self._vision["last_snapshot_time"] = overall["time"]

    def set_speed_handler(self, handler):
        with self._lock:
            self._speed_handler = handler

    def set_conveyor_handler(self, handler):
        with self._lock:
            self._conveyor_handler = handler

    def set_detection_handler(self, handler):
        with self._lock:
            self._detection_handler = handler

    def set_reset_handler(self, handler):
        with self._lock:
            self._reset_handler = handler

    def request_conveyor_speed_level(self, level):
        lvl = str(level).strip().lower()
        if lvl not in SPEED_PRESETS:
            return None

        pwm_val = SPEED_PRESETS[lvl]
        target_ms = pwm_to_ms(pwm_val)
        mono_now = time.monotonic()

        with self._lock:
            handler = self._speed_handler
            self._conveyor["level"] = lvl
            self._conveyor["target_percent"] = pwm_val
            self._conveyor["target_ms"] = target_ms
            self._cmd_speed_until = mono_now + 0.9
            self._cmd_speed_target = (lvl, pwm_val, target_ms)
            self._last_tel_sig = None
            is_running = bool(self._conveyor["running"])
            if handler is None:
                self._pending_bridge_speed_level = lvl
            snapshot = self._build_snapshot_unlocked(bump_seq=True)

        # Broadcast to the web UI immediately before waiting for the hardware callback
        self._broadcast(snapshot)

        ok = True
        if handler is not None:
            ok = bool(handler(lvl))

        return {
            "ok": ok,
            "level": lvl,
            "pwm_percent": pwm_val,
            "speed_ms": target_ms,
            "running": is_running,
            "state": snapshot,
        }

    def request_conveyor_running(self, running):
        """
        Start / stop the conveyor.
        NOTE: stopping the conveyor does NOT disable or clear AI camera detection!
        """
        run_bool = bool(running)
        mono_now = time.monotonic()

        with self._lock:
            handler = self._conveyor_handler
            prev_running = bool(self._conveyor["running"])
            self._conveyor["running"] = run_bool
            self._conveyor["mode"] = "automatic" if run_bool else "stopped"
            if not run_bool:
                self._vision["in_transit_count"] = 0
            self._cmd_running_until = mono_now + 0.9
            self._cmd_running_target = run_bool
            self._last_tel_sig = None
            if handler is None:
                self._pending_bridge_conveyor_running = run_bool
            snapshot = self._build_snapshot_unlocked(bump_seq=True)

        # Broadcast to the web UI immediately (0 ms USB wait)
        self._broadcast(snapshot)

        ok = True
        if handler is not None:
            ok = bool(handler(run_bool))

        if not ok:
            with self._lock:
                self._conveyor["running"] = prev_running
                self._conveyor["mode"] = "automatic" if prev_running else "stopped"
                self._cmd_running_until = 0.0
                snapshot = self._build_snapshot_unlocked(bump_seq=True)
            self._broadcast(snapshot)
            return {
                "ok": False,
                "error": "The ESP32 is not connected over the USB OTG cable (cannot control the conveyor).",
                "running": prev_running,
                "state": snapshot,
            }

        return {
            "ok": True,
            "running": run_bool,
            "state": snapshot,
        }

    def request_detection_enabled(self, enabled):
        """Enable / pause AI object detection (the conveyor keeps running normally)."""
        en_bool = bool(enabled)

        with self._lock:
            handler = self._detection_handler
            self._detection_enabled = en_bool
            self._vision["stage"] = "idle" if en_bool else "paused"
            if not en_bool:
                self._vision["shape"] = None
                self._vision["class_id"] = None
                self._vision["target_cylinder"] = None
                self._vision["confidence"] = None
                self._vision["snapshot_url"] = None
                self._vision["object_id"] = None
                self._vision["active_objects"] = []
            if handler is None:
                self._pending_bridge_detection_enabled = en_bool
            snapshot = self._build_snapshot_unlocked(bump_seq=True)

        self._broadcast(snapshot)

        ok = True
        if handler is not None:
            ok = bool(handler(en_bool))

        return {
            "ok": ok,
            "detection_enabled": en_bool,
            "state": snapshot,
        }

    def pop_pending_bridge_commands(self):
        with self._lock:
            cmds = {
                "pending_speed_level": self._pending_bridge_speed_level,
                "pending_conveyor_running": self._pending_bridge_conveyor_running,
                "pending_detection_enabled": self._pending_bridge_detection_enabled,
                "pending_reset_counts": self._pending_bridge_reset,
            }
            self._pending_bridge_speed_level = None
            self._pending_bridge_conveyor_running = None
            self._pending_bridge_detection_enabled = None
            self._pending_bridge_reset = False
            return cmds

    def set_esp32_connected(self, connected, virtual=False):
        with self._lock:
            self._esp32_connected = bool(connected)
            self._esp32_virtual = bool(virtual)
            if connected:
                self._last_esp32_seen = time.time()
            self._last_tel_sig = None
            snapshot = self._build_snapshot_unlocked(bump_seq=True)
        self._broadcast(snapshot)

    def record_detection(self, det):
        """Instantly update the AI camera state for 3D object detection (before the object reaches a cylinder)."""
        now = float(det.get("timestamp") or time.time())
        stage = str(det.get("stage") or "idle")
        shape = det.get("shape")
        class_id = det.get("class_id")
        target_cyl = det.get("target_cylinder")
        confidence = det.get("confidence")
        fps = det.get("fps")
        inference_ms = det.get("inference_ms")
        snap_url = det.get("snapshot_url")
        if isinstance(snap_url, str):
            snap_url = snap_url.strip() or None
        else:
            snap_url = None

        if snap_url and not snapshot_manager.sync_external_url(snap_url):
            snap_url = None

        object_id = det.get("object_id")
        update_kind = det.get("update_kind")
        active_objects = det.get("active_objects")

        should_broadcast = False
        with self._lock:
            if isinstance(active_objects, list):
                self._vision["active_objects"] = [
                    dict(o) for o in active_objects if isinstance(o, dict)
                ]
            if not self._detection_enabled and stage != "paused":
                stage = "paused"
                shape = None
                class_id = None
                target_cyl = None
                confidence = None
                snap_url = None

            prev_stage = self._vision["stage"]
            prev_shape = self._vision["shape"]
            prev_last_snap = self._vision.get("last_snapshot_url")
            prev_object_id = self._vision.get("object_id")

            self._vision["object_id"] = object_id
            self._vision["stage"] = stage
            self._vision["shape"] = shape
            self._vision["class_id"] = class_id
            self._vision["target_cylinder"] = target_cyl
            self._vision["confidence"] = confidence
            if stage != "confirmed":
                self._vision["snapshot_url"] = None
            elif snap_url is not None:
                self._vision["snapshot_url"] = snap_url

            if fps is not None:
                self._vision["fps"] = round(float(fps), 1)
            if inference_ms is not None:
                self._vision["inference_ms"] = round(float(inference_ms), 1)

            if update_kind == "progress":
                is_new_confirmation = False
            elif object_id is not None:
                is_new_confirmation = bool(
                    stage == "confirmed"
                    and shape
                    and object_id not in self._counted_object_ids
                )
            else:
                is_new_confirmation = bool(
                    stage == "confirmed"
                    and shape
                    and (
                        prev_stage != "confirmed"
                        or prev_shape != shape
                        or (snap_url is not None and snap_url != prev_last_snap)
                    )
                )

            if is_new_confirmation and object_id is not None:
                self._counted_object_ids.add(object_id)

            if is_new_confirmation:
                belt_running = bool(
                    det.get("conveyor_running")
                    if "conveyor_running" in det and det.get("conveyor_running") is not None
                    else self._conveyor["running"]
                )
                self._vision["detected_total"] += 1
                if shape in self._detected_by_shape:
                    self._detected_by_shape[shape] += 1
                    self._vision["detected_by_shape"] = dict(self._detected_by_shape)
                if belt_running:
                    self._vision["in_transit_count"] = min(16, self._vision["in_transit_count"] + 1)
                self._vision["last_detected_shape"] = shape
                self._vision["last_detected_at"] = now

                self._event_seq += 1
                cap_seq = self._detected_by_shape.get(shape, self._vision["detected_total"])
                time_str = datetime.fromtimestamp(now).strftime("%H:%M:%S")
                if snap_url:
                    self._vision["last_snapshot_url"] = snap_url
                    self._vision["last_snapshot_shape"] = shape
                    self._vision["last_snapshot_confidence"] = confidence
                    self._vision["last_snapshot_at"] = now
                    self._vision["last_snapshot_time"] = time_str
                    updated_snap_rec = snapshot_manager.update_snapshot_meta(
                        snap_url,
                        shape=shape,
                        confidence=confidence,
                        time=time_str,
                        timestamp=round(now, 3),
                        target_cylinder=target_cyl,
                        conveyor_running=belt_running,
                        capture_seq=cap_seq,
                        event_id=self._event_seq,
                    )
                    if shape in self._shape_snapshots:
                        self._shape_snapshots[shape] = updated_snap_rec or {
                            "url": snap_url,
                            "shape": shape,
                            "confidence": confidence,
                            "time": time_str,
                            "timestamp": now,
                            "target_cylinder": target_cyl,
                            "conveyor_running": belt_running,
                            "capture_seq": cap_seq,
                        }
                    if belt_running and shape in self._transit_snaps:
                        self._transit_snaps[shape].append(snap_url)
                        self._waiting_belt_snap = None
                    elif not belt_running:
                        self._waiting_belt_snap = (shape, snap_url)

                conf_pct = f"{round(float(confidence) * 100)}%" if confidence is not None else ""
                if belt_running and target_cyl:
                    dest_suffix = f" -> tray {target_cyl}"
                else:
                    dest_suffix = " [belt stopped]"
                raw_desc = (
                    f"camera:{shape.lower()}"
                    + (f" ({conf_pct})" if conf_pct else "")
                    + dest_suffix
                )
                self._append_event_unlocked({
                    "id": self._event_seq,
                    "kind": "detect",
                    "time": time_str,
                    "timestamp": now,
                    "cylinders": [],
                    "target_cylinder": target_cyl,
                    "conveyor_running": belt_running,
                    "shape": shape,
                    "confidence": confidence,
                    "capture_seq": cap_seq,
                    "snapshot_url": snap_url,
                    "manual": False,
                    "virtual": self._esp32_virtual,
                    "object_id": object_id,
                    "raw": raw_desc,
                })
                should_broadcast = True
            elif update_kind == "progress":
                should_broadcast = True
            elif stage != prev_stage or shape != prev_shape:
                should_broadcast = True
            elif fps is not None:
                # Lightweight periodic FPS refresh broadcast
                should_broadcast = True

            if should_broadcast:
                snapshot = self._build_snapshot_unlocked(bump_seq=True)

        if should_broadcast:
            self._broadcast(snapshot)

    def record_cylinder_push(self, event):
        now = float(event.get("timestamp") or time.time())
        shape = event.get("shape")
        is_manual = bool(event.get("manual", False))
        is_virtual = bool(event.get("virtual", self._esp32_virtual))
        pushed_cylinders = event.get("pushed_cylinders") or []
        raw_msg = event.get("raw") or ""
        is_miss = bool(event.get("miss", False))
        miss_cylinder = event.get("miss_cylinder")
        object_id = event.get("object_id")

        with self._lock:
            self._esp32_connected = True
            self._esp32_virtual = is_virtual
            self._last_esp32_seen = now
            if raw_msg:
                self._last_cylinder_message = raw_msg

            active_list = self._vision.get("active_objects") or []
            if object_id is not None and active_list:
                self._vision["active_objects"] = [
                    o for o in active_list if o.get("id") != object_id
                ]

            pushed_snap_url = None
            push_seq = None
            if is_miss:
                pass
            elif shape in self._counts and not is_manual:
                self._counts[shape] += 1
                push_seq = self._counts[shape]
                if shape in self._transit_snaps and self._transit_snaps[shape]:
                    pushed_snap_url = self._transit_snaps[shape].popleft()
                elif (
                    self._waiting_belt_snap is not None
                    and self._waiting_belt_snap[0] == shape
                ):
                    pushed_snap_url = self._waiting_belt_snap[1]
                    self._waiting_belt_snap = None
                elif isinstance(self._shape_snapshots.get(shape), dict):
                    pushed_snap_url = self._shape_snapshots[shape].get("url")
            if self._vision["in_transit_count"] > 0:
                self._vision["in_transit_count"] -= 1

            for cyl_num in ([] if is_miss else pushed_cylinders):
                cyl_key = f"xilanh{cyl_num}"
                if cyl_key in self._cylinders:
                    self._cylinders[cyl_key]["push_count"] += 1
                    self._cylinders[cyl_key]["last_pushed_at"] = now
                    if shape in self._counts and not is_manual:
                        self._cylinders[cyl_key]["mapped_class"] = shape

            self._event_seq += 1
            time_str = datetime.fromtimestamp(now).strftime("%H:%M:%S")
            self._append_event_unlocked({
                "id": self._event_seq,
                "kind": "miss" if is_miss else "push",
                "time": time_str,
                "timestamp": now,
                "cylinders": [] if is_miss else pushed_cylinders,
                "target_cylinder": miss_cylinder if is_miss else (pushed_cylinders[0] if pushed_cylinders else None),
                "shape": shape if shape else ("Manual" if is_manual else "Unknown"),
                "push_seq": push_seq,
                "object_id": object_id,
                "miss_cylinder": miss_cylinder if is_miss else None,
                "snapshot_url": None if is_miss else pushed_snap_url,
                "manual": is_manual,
                "virtual": is_virtual,
                "raw": raw_msg,
            })

            snapshot = self._build_snapshot_unlocked(bump_seq=True)

        self._broadcast(snapshot)

    def record_telemetry(self, telemetry):
        now = float(telemetry.get("timestamp") or time.time())
        mono_now = time.monotonic()
        speed_pct = max(0.0, min(100.0, round(float(telemetry.get("speed_percent", 0.0)), 1)))
        target_pct = max(0, min(100, int(telemetry.get("target_percent", 0))))
        mode = str(telemetry.get("mode", "stopped"))
        running = bool(telemetry.get("running", False))
        is_virtual = bool(telemetry.get("virtual", self._esp32_virtual))

        speed_ms = telemetry.get("speed_ms")
        if speed_ms is None:
            speed_ms = pwm_to_ms(speed_pct)
        else:
            speed_ms = round(float(speed_ms), 3)

        target_ms = telemetry.get("target_ms")
        if target_ms is None:
            target_ms = pwm_to_ms(target_pct)
        else:
            target_ms = round(float(target_ms), 3)

        lvl = telemetry.get("level") or level_from_pwm(target_pct if target_pct > 0 else speed_pct)

        snapshot = None
        with self._lock:
            was_connected = (
                self._esp32_connected
                and (now - self._last_esp32_seen) <= ESP32_STALE_SECONDS
            )
            self._esp32_connected = True
            self._esp32_virtual = is_virtual
            self._last_esp32_seen = now

            # Prevent stale in-flight USB telemetry from overriding a command just clicked on the web UI
            if mono_now < self._cmd_running_until and self._cmd_running_target is not None:
                if running == self._cmd_running_target:
                    self._cmd_running_until = 0.0
                else:
                    running = self._cmd_running_target
                    mode = "automatic" if running else "stopped"

            if mono_now < self._cmd_speed_until and self._cmd_speed_target is not None:
                exp_lvl, exp_pwm, exp_ms = self._cmd_speed_target
                if target_pct == exp_pwm:
                    self._cmd_speed_until = 0.0
                else:
                    lvl = exp_lvl
                    target_pct = exp_pwm
                    target_ms = exp_ms

            self._conveyor["speed_percent"] = speed_pct
            self._conveyor["target_percent"] = target_pct
            self._conveyor["speed_ms"] = speed_ms
            self._conveyor["target_ms"] = target_ms
            if lvl in SPEED_PRESETS:
                self._conveyor["level"] = lvl
            self._conveyor["mode"] = mode
            self._conveyor["running"] = running

            tel_sig = (
                speed_pct,
                target_pct,
                running,
                mode,
                self._conveyor["level"],
                is_virtual,
            )
            changed = tel_sig != self._last_tel_sig
            if (
                not was_connected
                or changed
                or (mono_now - self._last_tel_broadcast_at) >= 3.0
            ):
                self._last_tel_sig = tel_sig
                self._last_tel_broadcast_at = mono_now
                snapshot = self._build_snapshot_unlocked(bump_seq=changed)

        if snapshot is not None:
            self._broadcast(snapshot)

    def reset_counts(self):
        """Reset all pushed-object counters to 0 and clear the snapshot store on the Pi."""
        snapshot_manager.clear_all()
        with self._lock:
            reset_handler = self._reset_handler
            for key in self._counts:
                self._counts[key] = 0
            for key in self._detected_by_shape:
                self._detected_by_shape[key] = 0
            for tq in self._transit_snaps.values():
                tq.clear()
            for cyl in self._cylinders.values():
                cyl["push_count"] = 0
                cyl["last_pushed_at"] = None
            for skey in self._shape_snapshots:
                self._shape_snapshots[skey] = None
            self._vision["detected_total"] = 0
            self._vision["detected_by_shape"] = dict(self._detected_by_shape)
            self._vision["in_transit_count"] = 0
            self._vision["active_objects"] = []
            self._vision["object_id"] = None
            self._counted_object_ids.clear()
            self._vision["last_detected_shape"] = None
            self._vision["last_detected_at"] = None
            self._vision["snapshot_url"] = None
            self._vision["last_snapshot_url"] = None
            self._vision["last_snapshot_shape"] = None
            self._vision["last_snapshot_confidence"] = None
            self._vision["last_snapshot_at"] = None
            self._vision["last_snapshot_time"] = None
            if self._vision["stage"] == "confirmed":
                self._vision["stage"] = "idle" if self._detection_enabled else "paused"
                self._vision["shape"] = None
                self._vision["class_id"] = None
                self._vision["target_cylinder"] = None
                self._vision["confidence"] = None
            self._waiting_belt_snap = None
            self._events.clear()
            self._event_seq = 0
            self._batch_id = f"{int(time.time() * 1000)}-{secrets.token_hex(3)}"
            self._last_cylinder_message = None
            if reset_handler is None:
                self._pending_bridge_reset = True
            snapshot = self._build_snapshot_unlocked(bump_seq=True)

        self._broadcast(snapshot)

        if reset_handler is not None:
            try:
                reset_handler()
            except Exception:
                pass

        return snapshot

    def get_snapshot(self):
        with self._lock:
            return self._build_snapshot_unlocked()

    def get_full_history(self, after_event_id=0, after_snap_seq=0):
        """Return the full event log & snapshot history (or only the increment after after_id)."""
        after_eid = max(0, int(after_event_id or 0))
        after_sseq = max(0, int(after_snap_seq or 0))
        with self._lock:
            batch_id = self._batch_id
            events_total = len(self._events)
            last_eid = self._event_seq
            if after_eid <= 0:
                events_list = list(self._events)
            else:
                events_list = []
                for evt in self._events:
                    if int(evt.get("id") or 0) > after_eid:
                        events_list.append(evt)
                    else:
                        break
        snaps_list = snapshot_manager.list_snapshots(
            newest_first=True,
            after_seq=after_sseq,
        )
        return {
            "ok": True,
            "batch_id": batch_id,
            "incremental": bool(after_eid > 0 or after_sseq > 0),
            "events_total": events_total,
            "last_event_id": last_eid,
            "snapshots_total": snapshot_manager.count(),
            "snapshots_max": snapshot_manager.max_files,
            "events": events_list,
            "snapshots": snaps_list,
        }

    def _build_snapshot_unlocked(self, bump_seq=False):
        if bump_seq:
            self._state_seq += 1
        now = time.time()
        is_fresh = (
            self._esp32_connected
            and (now - self._last_esp32_seen) <= ESP32_STALE_SECONDS
        )
        total = sum(self._counts.values())
        recent_events_slice = list(itertools.islice(self._events, LIVE_INLINE_EVENTS))
        recent_snaps_slice = snapshot_manager.list_snapshots(
            newest_first=True,
            limit=LIVE_INLINE_SNAPSHOTS,
        )
        return {
            "seq": self._state_seq,
            "batch_id": self._batch_id,
            "counts": {
                "Cube": self._counts["Cube"],
                "Cuboid": self._counts["Cuboid"],
                "Cylinder": self._counts["Cylinder"],
                "total": total,
            },
            "conveyor": dict(self._conveyor),
            "detection": {
                "enabled": bool(self._detection_enabled),
            },
            "detection_enabled": bool(self._detection_enabled),
            "vision": dict(self._vision),
            "shape_snapshots": {
                k: (dict(v) if isinstance(v, dict) else None)
                for k, v in self._shape_snapshots.items()
            },
            "snapshot_storage": {
                "count": snapshot_manager.count(),
                "max": snapshot_manager.max_files,
            },
            "presets": {
                k: {"pwm_percent": v, "speed_ms": pwm_to_ms(v)}
                for k, v in SPEED_PRESETS.items()
            },
            "cylinders": {
                key: dict(val) for key, val in self._cylinders.items()
            },
            "esp32_connected": is_fresh,
            "esp32_virtual": bool(self._esp32_virtual and is_fresh),
            "last_cylinder_message": self._last_cylinder_message,
            "events_total": len(self._events),
            "last_event_id": self._event_seq,
            "recent_events": recent_events_slice,
            "recent_snapshots": recent_snaps_slice,
            "uptime_seconds": int(now - self._started_at),
            "updated_at": round(now, 3),
        }

    def subscribe(self):
        q = queue.Queue(maxsize=16)
        with self._lock:
            self._subscribers.add(q)
        return q

    def unsubscribe(self, q):
        with self._lock:
            self._subscribers.discard(q)

    def _broadcast(self, snapshot):
        payload = json.dumps(snapshot, ensure_ascii=False, separators=(",", ":"))
        with self._lock:
            subscribers = list(self._subscribers)

        for q in subscribers:
            try:
                q.put_nowait(payload)
            except queue.Full:
                try:
                    q.get_nowait()
                    q.put_nowait(payload)
                except queue.Empty:
                    pass


state_store = SystemStateStore()
auth_manager = AuthManager()


# ==================================================
# HTTP + WEBSOCKET + CHUNKED SSE REQUEST HANDLER
# ==================================================

class DashboardHTTPRequestHandler(BaseHTTPRequestHandler):
    """HTTP handler: preflight-free REST API, bidirectional WebSocket (/api/ws) & chunked SSE (/api/events)."""

    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        if self.path.startswith("/api/") or self.path.startswith("/snapshots/"):
            return
        super().log_message(fmt, *args)

    def _get_real_client_ip(self):
        cf_ip = self.headers.get("CF-Connecting-IP", "").strip()
        if cf_ip:
            return cf_ip
        xff = self.headers.get("X-Forwarded-For", "").strip()
        if xff:
            return xff.split(",", 1)[0].strip()
        return self.client_address[0] if self.client_address else "unknown"

    def _extract_bearer_token(self, payload=None):
        auth_header = self.headers.get("Authorization", "").strip()
        if auth_header.lower().startswith("bearer "):
            tok = auth_header[7:].strip()
            if tok:
                return tok
        if isinstance(payload, dict):
            body_tok = str(payload.get("token") or payload.get("_token") or "").strip()
            if body_tok:
                return body_tok
        if "?" in self.path:
            query_part = self.path.split("?", 1)[1]
            parsed_qs = urllib.parse.parse_qs(query_part)
            tok_list = parsed_qs.get("token")
            if tok_list and tok_list[0].strip():
                return tok_list[0].strip()
        return ""

    def _require_auth(self, payload=None):
        token = self._extract_bearer_token(payload)
        user = auth_manager.verify_token(token)
        if user is None:
            self._send_json(
                {
                    "ok": False,
                    "error": "Only signed-in users may use the control functions.",
                },
                HTTPStatus.UNAUTHORIZED,
            )
            return None
        return user

    def _send_cors_headers(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization")
        self.send_header("Access-Control-Max-Age", "86400")
        self.send_header("Access-Control-Allow-Private-Network", "true")

    def _send_json(self, data, status=HTTPStatus.OK):
        raw_body = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        accept_enc = self.headers.get("Accept-Encoding", "").lower()
        use_gzip = len(raw_body) >= 1024 and "gzip" in accept_enc
        body = gzip.compress(raw_body, compresslevel=5) if use_gzip else raw_body
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            if use_gzip:
                self.send_header("Content-Encoding", "gzip")
                self.send_header("Vary", "Accept-Encoding")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "private, no-store, no-cache, max-age=0")
            self.send_header("CDN-Cache-Control", "no-store")
            self._send_cors_headers()
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            pass

    def do_OPTIONS(self):
        self.send_response(HTTPStatus.NO_CONTENT)
        self._send_cors_headers()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _serve_file(self, file_path, content_type=None):
        entry = asset_cache.get(file_path, content_type=content_type)
        if entry is None:
            self._send_json({"error": "File not found"}, HTTPStatus.NOT_FOUND)
            return

        client_etag = self.headers.get("If-None-Match", "").strip()
        if client_etag and client_etag == entry["etag"]:
            self.send_response(HTTPStatus.NOT_MODIFIED)
            self.send_header("ETag", entry["etag"])
            self.send_header("Cache-Control", "public, no-cache, must-revalidate")
            self.end_headers()
            return

        accept_enc = self.headers.get("Accept-Encoding", "").lower()
        use_gzip = entry["gzip"] is not None and "gzip" in accept_enc
        body = entry["gzip"] if use_gzip else entry["raw"]

        try:
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", entry["content_type"])
            if use_gzip:
                self.send_header("Content-Encoding", "gzip")
                self.send_header("Vary", "Accept-Encoding")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("ETag", entry["etag"])
            self.send_header("Cache-Control", "public, no-cache, must-revalidate")
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            pass

    def do_GET(self):
        clean_path = self.path.split("?", 1)[0]

        if clean_path in ("/", "/index.html"):
            self._serve_file(
                TEMPLATES_DIR / "index.html",
                content_type="text/html; charset=utf-8",
            )
            return

        if clean_path.startswith("/static/"):
            rel_path = clean_path[len("/static/"):]
            target = (STATIC_DIR / rel_path).resolve()
            if STATIC_DIR not in target.parents and target != STATIC_DIR:
                self._send_json({"error": "Forbidden"}, HTTPStatus.FORBIDDEN)
                return
            self._serve_file(target)
            return

        if clean_path.startswith("/snapshots/"):
            rel_name = urllib.parse.unquote(clean_path[len("/snapshots/"):]).strip()
            snap_entry = snapshot_manager.get_snapshot_bytes(rel_name)
            if snap_entry is None:
                self._send_json({"error": "Snapshot not found"}, HTTPStatus.NOT_FOUND)
                return
            snap_bytes, snap_ctype = snap_entry
            try:
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", snap_ctype)
                self.send_header("Content-Length", str(len(snap_bytes)))
                self.send_header("Cache-Control", "private, max-age=3600")
                self.send_header("X-Content-Type-Options", "nosniff")
                self._send_cors_headers()
                self.end_headers()
                self.wfile.write(snap_bytes)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                pass
            return

        if clean_path == "/api/ws":
            if "websocket" in self.headers.get("Upgrade", "").lower():
                self._handle_websocket()
                return
            self._send_json({"error": "Upgrade to websocket required"}, HTTPStatus.UPGRADE_REQUIRED)
            return

        if clean_path == "/api/status":
            self._send_json(state_store.get_snapshot())
            return

        if clean_path == "/api/history":
            after_eid = 0
            after_sseq = 0
            if "?" in self.path:
                parsed_qs = urllib.parse.parse_qs(self.path.split("?", 1)[1])
                try:
                    after_eid = int((parsed_qs.get("after_id") or ["0"])[0])
                except (ValueError, TypeError):
                    after_eid = 0
                try:
                    after_sseq = int((parsed_qs.get("after_snap_seq") or ["0"])[0])
                except (ValueError, TypeError):
                    after_sseq = 0
            self._send_json(
                state_store.get_full_history(
                    after_event_id=after_eid,
                    after_snap_seq=after_sseq,
                )
            )
            return

        if clean_path == "/api/auth/me":
            token = self._extract_bearer_token()
            user = auth_manager.verify_token(token)
            self._send_json({
                "authenticated": user is not None,
                "user": user,
            })
            return

        if clean_path == "/api/events":
            self._handle_sse()
            return

        self._send_json({"error": "Not found"}, HTTPStatus.NOT_FOUND)

    def _parse_json_body(self, raw_body):
        try:
            payload = json.loads(raw_body.decode("utf-8"))
            return payload if isinstance(payload, dict) else {}
        except json.JSONDecodeError:
            return None

    def _dispatch_control_action(self, action_name, payload):
        """Shared command executor for REST POST and bidirectional WebSocket."""
        if action_name == "reset":
            before_count = snapshot_manager.count()
            snapshot = state_store.reset_counts()
            return {
                "ok": True,
                "removed_snapshots": before_count,
                "state": snapshot,
            }, HTTPStatus.OK

        if action_name == "speed":
            req_level = payload.get("level")
            if not req_level and "speed" in payload:
                try:
                    req_level = level_from_pwm(float(payload["speed"]))
                except (ValueError, TypeError):
                    req_level = None

            result = state_store.request_conveyor_speed_level(req_level or "")
            if result is None:
                return (
                    {"ok": False, "error": "Invalid speed level (choose slow, medium or fast)"},
                    HTTPStatus.BAD_REQUEST,
                )
            return result, HTTPStatus.OK

        if action_name == "conveyor":
            sub_action = str(payload.get("action") or "").strip().lower()
            if "running" in payload and isinstance(payload["running"], bool):
                target_running = payload["running"]
            elif sub_action in ("start", "run"):
                target_running = True
            elif sub_action == "stop":
                target_running = False
            elif sub_action == "toggle":
                cur = state_store.get_snapshot()["conveyor"]["running"]
                target_running = not bool(cur)
            else:
                return (
                    {"ok": False, "error": "Missing parameter running (true/false) or action (start/stop)"},
                    HTTPStatus.BAD_REQUEST,
                )
            return state_store.request_conveyor_running(target_running), HTTPStatus.OK

        if action_name == "detection":
            sub_action = str(payload.get("action") or "").strip().lower()
            if "enabled" in payload and isinstance(payload["enabled"], bool):
                target_enabled = payload["enabled"]
            elif sub_action in ("start", "resume", "enable"):
                target_enabled = True
            elif sub_action in ("stop", "pause", "disable"):
                target_enabled = False
            elif sub_action == "toggle":
                cur = state_store.get_snapshot()["detection_enabled"]
                target_enabled = not bool(cur)
            else:
                return (
                    {"ok": False, "error": "Missing parameter enabled (true/false) or action (start/stop)"},
                    HTTPStatus.BAD_REQUEST,
                )
            return state_store.request_detection_enabled(target_enabled), HTTPStatus.OK

        return {"ok": False, "error": "Unknown control action"}, HTTPStatus.BAD_REQUEST

    def do_POST(self):
        clean_path = self.path.split("?", 1)[0]
        content_length = int(self.headers.get("Content-Length", "0"))
        raw_body = self.rfile.read(content_length) if content_length > 0 else b"{}"

        # 1. Account authentication & logout
        if clean_path == "/api/login":
            payload = self._parse_json_body(raw_body)
            if payload is None:
                self._send_json({"ok": False, "error": "Invalid JSON"}, HTTPStatus.BAD_REQUEST)
                return

            client_ip = self._get_real_client_ip()
            session_data, err_msg, status_code = auth_manager.authenticate(
                payload.get("username"),
                payload.get("password"),
                client_ip=client_ip,
            )
            if err_msg is not None:
                self._send_json({"ok": False, "error": err_msg}, status_code)
                return

            self._send_json({"ok": True, **session_data}, HTTPStatus.OK)
            return

        if clean_path == "/api/logout":
            payload = self._parse_json_body(raw_body) or {}
            token = self._extract_bearer_token(payload)
            auth_manager.revoke_token(token)
            self._send_json({"ok": True})
            return

        # 2. Internal bridge events on localhost (blocks all requests coming from outside via Cloudflare Tunnel)
        if clean_path == "/api/internal/event":
            client_ip = self.client_address[0] if self.client_address else ""
            is_tunneled = bool(
                self.headers.get("CF-Connecting-IP")
                or self.headers.get("CF-Ray")
                or self.headers.get("X-Forwarded-For")
            )
            if is_tunneled or client_ip not in ("127.0.0.1", "::1", "::ffff:127.0.0.1"):
                self._send_json({"error": "Forbidden"}, HTTPStatus.FORBIDDEN)
                return

            payload = self._parse_json_body(raw_body)
            if payload is None:
                self._send_json({"error": "Invalid JSON"}, HTTPStatus.BAD_REQUEST)
                return

            evt_type = payload.get("type")
            evt_data = payload.get("data") or {}
            if evt_type == "cylinder_push":
                state_store.record_cylinder_push(evt_data)
            elif evt_type == "telemetry":
                state_store.record_telemetry(evt_data)
            elif evt_type == "detection":
                state_store.record_detection(evt_data)
            elif evt_type == "esp32_connected":
                state_store.set_esp32_connected(
                    bool(evt_data.get("connected", False)),
                    virtual=bool(evt_data.get("virtual", False)),
                )
            else:
                self._send_json({"error": "Unknown event type"}, HTTPStatus.BAD_REQUEST)
                return

            pending_cmds = state_store.pop_pending_bridge_commands()
            self._send_json({"ok": True, **pending_cmds})
            return

        # 3. Control functions (LOGIN REQUIRED)
        route_to_action = {
            "/api/reset": "reset",
            "/api/speed": "speed",
            "/api/conveyor": "conveyor",
            "/api/detection": "detection",
        }
        if clean_path in route_to_action:
            payload = self._parse_json_body(raw_body)
            if payload is None:
                self._send_json({"error": "Invalid JSON"}, HTTPStatus.BAD_REQUEST)
                return

            user = self._require_auth(payload)
            if user is None:
                return

            result, status_code = self._dispatch_control_action(route_to_action[clean_path], payload)
            self._send_json(result, status_code)
            return

        self._send_json({"error": "Not found"}, HTTPStatus.NOT_FOUND)

    # --------------------------------------------------
    # FULL-DUPLEX WEBSOCKET (/api/ws) - ZERO TUNNEL BUFFERING
    # --------------------------------------------------

    def _handle_websocket(self):
        ws_key = self.headers.get("Sec-WebSocket-Key", "").strip()
        if not ws_key:
            self._send_json({"error": "Missing Sec-WebSocket-Key"}, HTTPStatus.BAD_REQUEST)
            return

        accept_key = base64.b64encode(
            hashlib.sha1((ws_key + WS_GUID).encode("ascii")).digest()
        ).decode("ascii")

        self.close_connection = True
        self.send_response(HTTPStatus.SWITCHING_PROTOCOLS)
        self.send_header("Upgrade", "websocket")
        self.send_header("Connection", "Upgrade")
        self.send_header("Sec-WebSocket-Accept", accept_key)
        self.end_headers()
        self.wfile.flush()

        try:
            self.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            self.connection.settimeout(None)
        except OSError:
            pass

        write_lock = threading.Lock()
        closed_event = threading.Event()
        subscriber_queue = state_store.subscribe()

        def ws_send_raw(frame_bytes):
            if closed_event.is_set():
                return False
            try:
                with write_lock:
                    self.wfile.write(frame_bytes)
                    self.wfile.flush()
                return True
            except OSError:
                closed_event.set()
                return False

        def ws_send_text(text_str):
            return ws_send_raw(_ws_encode_frame(text_str.encode("utf-8"), opcode=0x1))

        def ws_send_json(obj):
            return ws_send_text(json.dumps(obj, ensure_ascii=False, separators=(",", ":")))

        def reader_loop():
            try:
                while not closed_event.is_set():
                    opcode, payload_bytes = _ws_read_message(self.rfile)
                    if opcode is None or opcode == 0x8:
                        break
                    if opcode == 0x9:
                        ws_send_raw(_ws_encode_frame(payload_bytes, opcode=0xA))
                        continue
                    if opcode != 0x1:
                        continue

                    try:
                        msg = json.loads(payload_bytes.decode("utf-8"))
                    except (UnicodeDecodeError, json.JSONDecodeError):
                        continue
                    if not isinstance(msg, dict):
                        continue

                    msg_type = msg.get("type")
                    if msg_type == "ping":
                        ws_send_json({
                            "type": "pong",
                            "client_ts": msg.get("client_ts"),
                            "server_ts": round(time.time() * 1000),
                        })
                    elif msg_type == "cmd":
                        req_id = msg.get("req_id")
                        cmd_action = str(msg.get("action") or "").strip().lower()
                        cmd_payload = msg.get("payload") if isinstance(msg.get("payload"), dict) else msg
                        tok = str(msg.get("token") or cmd_payload.get("token") or "").strip()
                        user = auth_manager.verify_token(tok)
                        if user is None:
                            ws_send_json({
                                "type": "cmd_ack",
                                "req_id": req_id,
                                "ok": False,
                                "status": 401,
                                "error": "Only signed-in users may use the control functions.",
                            })
                            continue

                        result, status_code = self._dispatch_control_action(cmd_action, cmd_payload)
                        ws_send_json({
                            "type": "cmd_ack",
                            "req_id": req_id,
                            "status": int(status_code),
                            **result,
                        })
            except OSError:
                pass
            finally:
                closed_event.set()
                try:
                    subscriber_queue.put_nowait(None)
                except queue.Full:
                    pass

        reader_thread = threading.Thread(target=reader_loop, daemon=True)
        reader_thread.start()

        try:
            init_snap = json.dumps(
                state_store.get_snapshot(),
                ensure_ascii=False,
                separators=(",", ":"),
            )
            ws_send_text(f'{{"type":"state","state":{init_snap}}}')

            while not closed_event.is_set():
                try:
                    snap_json = subscriber_queue.get(timeout=15.0)
                    if snap_json is None or closed_event.is_set():
                        break
                    if not ws_send_text(f'{{"type":"state","state":{snap_json}}}'):
                        break
                except queue.Empty:
                    if not ws_send_raw(_ws_encode_frame(b"ka", opcode=0x9)):
                        break
        finally:
            closed_event.set()
            state_store.unsubscribe(subscriber_queue)
            try:
                self.connection.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    # --------------------------------------------------
    # HTTP/1.1 CHUNKED SSE (/api/events) - ANTI-PROXY-BUFFERING
    # --------------------------------------------------

    def _write_sse_chunk(self, raw_bytes):
        if not raw_bytes:
            return
        chunk = f"{len(raw_bytes):x}\r\n".encode("ascii") + raw_bytes + b"\r\n"
        self.wfile.write(chunk)
        self.wfile.flush()

    def _handle_sse(self):
        try:
            self.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except OSError:
            pass

        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Transfer-Encoding", "chunked")
        self.send_header("Cache-Control", "no-cache, no-store, no-transform")
        self.send_header("CDN-Cache-Control", "no-store")
        self.send_header("Connection", "keep-alive")
        self.send_header("X-Accel-Buffering", "no")
        self.send_header("Content-Encoding", "identity")
        self._send_cors_headers()
        self.end_headers()
        self.wfile.flush()

        subscriber_queue = state_store.subscribe()
        try:
            # Send a 2 KB preamble to flush the initial buffers of reverse proxies / tunnels (localhost.run, cloudflared)
            self._write_sse_chunk(SSE_PREAMBLE)

            initial_json = json.dumps(
                state_store.get_snapshot(),
                ensure_ascii=False,
                separators=(",", ":"),
            )
            self._write_sse_chunk(f"data: {initial_json}\n\n".encode("utf-8"))

            while True:
                try:
                    msg = subscriber_queue.get(timeout=12.0)
                    if msg is None:
                        continue
                    self._write_sse_chunk(f"data: {msg}\n\n".encode("utf-8"))
                except queue.Empty:
                    self._write_sse_chunk(b": ping\n\n")
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            pass
        finally:
            state_store.unsubscribe(subscriber_queue)


class ReusableThreadingHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = os.name != "nt"
    daemon_threads = True

    def get_request(self):
        conn, addr = super().get_request()
        try:
            conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except OSError:
            pass
        return conn, addr


# ==================================================
# AUTO CLOUDFLARE TUNNEL & WIFI LOW-LATENCY MANAGER
# ==================================================

def _optimize_linux_wifi_power_save():
    """Disable Wi-Fi power save on the Raspberry Pi 5 (when passwordless sudo is available)."""
    if not sys.platform.startswith("linux"):
        return
    try:
        subprocess.run(
            ["sudo", "-n", "iw", "dev", "wlan0", "set", "power_save", "off"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=2.0,
            check=False,
        )
    except Exception:
        pass


class CloudflareTunnelManager:
    """
    Automatically exposes https://3dshapes-detection.online as soon as realtime_detectionv2.py runs.
    The token is read from a local file (never stored in Git) and cloudflared is downloaded if missing.
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._proc = None
        self._stopping = False
        atexit.register(self.stop)

    def _read_local_token(self):
        env_tok = os.environ.get("CLOUDFLARE_TUNNEL_TOKEN", "").strip()
        if env_tok:
            m = re.search(r"(eyJ[A-Za-z0-9_-]{30,})", env_tok)
            if m:
                return m.group(1)

        for path in TUNNEL_TOKEN_CANDIDATES:
            if not path.is_file():
                continue
            try:
                raw = path.read_text(encoding="utf-8-sig").strip()
                m = re.search(r"(eyJ[A-Za-z0-9_-]{30,})", raw)
                if m:
                    return m.group(1)
            except OSError:
                continue
        return ""

    def _is_systemd_cloudflared_running(self):
        if not sys.platform.startswith("linux"):
            return False
        try:
            res = subprocess.run(
                ["systemctl", "is-active", "--quiet", "cloudflared"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=2.0,
                check=False,
            )
            return res.returncode == 0
        except Exception:
            return False

    def _ensure_cloudflared_binary(self):
        found = shutil.which("cloudflared")
        if found:
            return found

        local_bin = Path.home() / ".local" / "bin" / "cloudflared"
        if local_bin.is_file() and os.access(str(local_bin), os.X_OK):
            return str(local_bin)

        if not sys.platform.startswith("linux"):
            return None

        arch = platform.machine().lower()
        if arch in ("aarch64", "arm64"):
            asset_name = "cloudflared-linux-arm64"
        elif arch.startswith("arm"):
            asset_name = "cloudflared-linux-arm"
        elif arch in ("x86_64", "amd64"):
            asset_name = "cloudflared-linux-amd64"
        else:
            return None

        url = f"https://github.com/cloudflare/cloudflared/releases/latest/download/{asset_name}"
        try:
            local_bin.parent.mkdir(parents=True, exist_ok=True)
            tmp_path = local_bin.with_suffix(".tmp")
            print(f"[TUNNEL] First run: downloading the Cloudflare tunnel tool ({asset_name})...")
            req = urllib.request.Request(url, headers={"User-Agent": "Pi5-Sorting-Hub/1.0"})
            with urllib.request.urlopen(req, timeout=45.0) as resp, tmp_path.open("wb") as out_f:
                shutil.copyfileobj(resp, out_f)
            tmp_path.chmod(0o755)
            tmp_path.replace(local_bin)
            return str(local_bin)
        except Exception as err:
            print(f"[TUNNEL WARN] Could not download cloudflared automatically: {err}")
            return None

    def start_auto(self):
        if not sys.platform.startswith("linux") and os.environ.get("FORCE_CLOUDFLARE_TUNNEL") != "1":
            return

        def _worker():
            _optimize_linux_wifi_power_save()

            if self._is_systemd_cloudflared_running():
                print(f"[TUNNEL] cloudflared service already running -> {PUBLIC_DOMAIN_URL}")
                return

            token = self._read_local_token()
            if not token:
                return

            cf_bin = self._ensure_cloudflared_binary()
            if not cf_bin:
                return

            with self._lock:
                if self._stopping or (self._proc is not None and self._proc.poll() is None):
                    return
                try:
                    proc = subprocess.Popen(
                        [cf_bin, "tunnel", "--no-autoupdate", "run", "--token", token],
                        stdin=subprocess.DEVNULL,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.PIPE,
                        text=True,
                    )
                    self._proc = proc
                except Exception as err:
                    print(f"[TUNNEL WARN] Could not start cloudflared: {err}")
                    return

            announced = False
            try:
                if proc.stderr is not None:
                    for line in proc.stderr:
                        if self._stopping:
                            break
                        if not announced and "Registered tunnel connection" in line:
                            announced = True
                            print(f"[TUNNEL] Internet tunnel is up: {PUBLIC_DOMAIN_URL} (Online!)")
            except Exception:
                pass

        threading.Thread(target=_worker, daemon=True).start()

    def stop(self):
        with self._lock:
            self._stopping = True
            proc = self._proc
            self._proc = None
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=2.0)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass


tunnel_manager = CloudflareTunnelManager()


def _post_internal_event(base_url, event_type, data, callbacks, timeout_sec=2.0):
    body = json.dumps({"type": event_type, "data": data}, separators=(",", ":")).encode("utf-8")
    max_attempts = 2 if event_type in ("detection", "cylinder_push") else 1
    for attempt in range(max_attempts):
        req = urllib.request.Request(
            f"{base_url}/api/internal/event",
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
                reply = json.loads(resp.read().decode("utf-8"))

                pending_lvl = reply.get("pending_speed_level")
                speed_fn = callbacks.get("speed")
                if pending_lvl and speed_fn is not None:
                    speed_fn(pending_lvl)

                pending_run = reply.get("pending_conveyor_running")
                conveyor_fn = callbacks.get("conveyor")
                if pending_run is not None and conveyor_fn is not None:
                    conveyor_fn(bool(pending_run))

                pending_det = reply.get("pending_detection_enabled")
                detection_fn = callbacks.get("detection")
                if pending_det is not None and detection_fn is not None:
                    detection_fn(bool(pending_det))

                pending_rst = reply.get("pending_reset_counts")
                if pending_rst:
                    snapshot_manager.reset_memory_state()
                    reset_fn = callbacks.get("reset")
                    if reset_fn is not None:
                        reset_fn()
                return True
        except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError):
            if attempt + 1 < max_attempts:
                time.sleep(0.05)
    return False


def start_background_web_server(host=DEFAULT_HOST, port=DEFAULT_PORT):
    """
    Start the web server in a background thread (used by realtime_detectionv2.py).
    If web/server.py is already listening on the port, switch automatically to a
    bidirectional HTTP bridge with a sequential queue (no dropped or reordered log).
    """
    local_ip = get_local_ip()

    try:
        httpd = ReusableThreadingHTTPServer((host, port), DashboardHTTPRequestHandler)
    except OSError:
        bridge_url = f"http://127.0.0.1:{port}"
        callbacks = {
            "speed": None,
            "conveyor": None,
            "detection": None,
            "reset": None,
        }
        bridge_queue = queue.Queue(maxsize=4096)
        latest_tel_lock = threading.Lock()
        latest_tel_holder = {"pending": False, "data": None}

        print(
            f"[WEB] Web server already running on port {port}. "
            f"Syncing data automatically to http://{local_ip}:{port}"
        )

        def _bridge_worker():
            while True:
                item = bridge_queue.get()
                if item is None:
                    break
                evt_type, evt_payload = item
                if evt_type == "telemetry":
                    with latest_tel_lock:
                        evt_payload = latest_tel_holder["data"] or evt_payload
                        latest_tel_holder["pending"] = False
                _post_internal_event(bridge_url, evt_type, evt_payload, callbacks)

        threading.Thread(target=_bridge_worker, daemon=True).start()

        def _enqueue_bridge_event(evt_type, payload):
            if evt_type == "telemetry":
                with latest_tel_lock:
                    latest_tel_holder["data"] = payload
                    if latest_tel_holder["pending"]:
                        return
                    latest_tel_holder["pending"] = True
            try:
                bridge_queue.put_nowait((evt_type, payload))
            except queue.Full:
                if evt_type in ("detection", "cylinder_push"):
                    threading.Thread(
                        target=_post_internal_event,
                        args=(bridge_url, evt_type, payload, callbacks),
                        daemon=True,
                    ).start()

        def on_push_bridge(evt):
            _enqueue_bridge_event("cylinder_push", evt)

        def on_telemetry_bridge(tel):
            _enqueue_bridge_event("telemetry", tel)

        def on_detection_bridge(det):
            _enqueue_bridge_event("detection", det)

        def set_connected_bridge(connected, virtual=False):
            _enqueue_bridge_event(
                "esp32_connected",
                {"connected": connected, "virtual": virtual},
            )

        def set_speed_bridge(fn):
            callbacks["speed"] = fn

        def set_conveyor_bridge(fn):
            callbacks["conveyor"] = fn

        def set_detection_bridge(fn):
            callbacks["detection"] = fn

        def set_reset_bridge(fn):
            callbacks["reset"] = fn

        return {
            "server": None,
            "save_snapshot": snapshot_manager.save_snapshot,
            "clear_snapshots": snapshot_manager.clear_all,
            "snapshots_dir": str(snapshot_manager.snapshots_dir),
            "on_cylinder_push": on_push_bridge,
            "on_telemetry": on_telemetry_bridge,
            "on_detection": on_detection_bridge,
            "set_esp32_connected": set_connected_bridge,
            "set_speed_handler": set_speed_bridge,
            "set_conveyor_handler": set_conveyor_bridge,
            "set_detection_handler": set_detection_bridge,
            "set_reset_handler": set_reset_bridge,
            "url": f"http://{local_ip}:{port}",
        }

    server_thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    server_thread.start()

    print(
        f"[WEB] Public domain       : {PUBLIC_DOMAIN_URL}\n"
        f"[WEB] Local network (LAN) : http://{local_ip}:{port} (or http://localhost:{port})\n"
        f"[WEB] Snapshot folder     : {snapshot_manager.snapshots_dir} (max {snapshot_manager.max_files} images)"
    )
    print(f"[AUTH] {auth_manager.describe_status()}")
    tunnel_manager.start_auto()

    return {
        "server": httpd,
        "stop_tunnel": tunnel_manager.stop,
        "save_snapshot": snapshot_manager.save_snapshot,
        "clear_snapshots": snapshot_manager.clear_all,
        "snapshots_dir": str(snapshot_manager.snapshots_dir),
        "on_cylinder_push": state_store.record_cylinder_push,
        "on_telemetry": state_store.record_telemetry,
        "on_detection": state_store.record_detection,
        "set_esp32_connected": state_store.set_esp32_connected,
        "set_speed_handler": state_store.set_speed_handler,
        "set_conveyor_handler": state_store.set_conveyor_handler,
        "set_detection_handler": state_store.set_detection_handler,
        "set_reset_handler": state_store.set_reset_handler,
        "url": f"http://{local_ip}:{port}",
    }


def build_demo_svg_bytes(shape_name, conf_val, time_str):
    palette = {
        "Cuboid": ("#7c3aed", "Cuboid - Rectangular prism", '<polygon points="150,56 260,96 260,174 190,210 90,170 90,92" fill="rgba(124,58,237,0.32)" stroke="#a78bfa" stroke-width="3"/>'),
        "Cube": ("#0284c7", "Cube - Square prism", '<polygon points="175,54 248,96 248,178 175,220 102,178 102,96" fill="rgba(2,132,199,0.32)" stroke="#38bdf8" stroke-width="3"/>'),
        "Cylinder": ("#059669", "Cylinder - Circular cylinder", '<ellipse cx="175" cy="82" rx="64" ry="24" fill="rgba(5,150,105,0.4)" stroke="#34d399" stroke-width="3"/><path d="M111 82V186C111 200 140 212 175 212C210 212 239 200 239 186V82" fill="rgba(5,150,105,0.28)" stroke="#34d399" stroke-width="3"/>'),
    }
    color, label_text, shape_svg = palette.get(shape_name, palette["Cube"])
    conf_pct = round(float(conf_val or 0.96) * 100)
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 350 250">'
        '<defs><linearGradient id="bg" x1="0" y1="0" x2="1" y2="1">'
        '<stop offset="0%" stop-color="#0f172a"/><stop offset="100%" stop-color="#1e293b"/>'
        '</linearGradient></defs>'
        '<rect width="350" height="250" fill="url(#bg)"/>'
        '<line x1="0" y1="62" x2="350" y2="62" stroke="rgba(148,163,184,0.14)" stroke-dasharray="6 6"/>'
        '<line x1="0" y1="196" x2="350" y2="196" stroke="rgba(148,163,184,0.14)" stroke-dasharray="6 6"/>'
        f'{shape_svg}'
        f'<rect x="74" y="40" width="202" height="186" rx="8" fill="none" stroke="{color}" stroke-width="2.5"/>'
        f'<rect x="74" y="20" width="178" height="22" rx="5" fill="{color}"/>'
        f'<text x="82" y="35" fill="#fff" font-family="monospace" font-size="11" font-weight="bold">{shape_name} {conf_pct}%</text>'
        f'<text x="14" y="238" fill="#94a3b8" font-family="sans-serif" font-size="11">SNAPSHOT • {label_text} • {time_str}</text>'
        '</svg>'
    )
    return svg.encode("utf-8")


def _build_demo_svg_data_url(shape_name, conf_val, time_str):
    svg = build_demo_svg_bytes(shape_name, conf_val, time_str).decode("utf-8")
    return "data:image/svg+xml;utf8," + urllib.parse.quote(svg)


def _run_demo_simulation(stop_event):
    """Full demo simulation (AI camera scan -> confirm -> cylinder pushes into the tray)."""
    shapes = [
        (0, "Cuboid", 3),
        (1, "Cube", 1),
        (2, "Cylinder", 2),
    ]
    demo_state = {
        "current_pwm": float(SPEED_PRESETS["medium"]),
        "configured_pwm": SPEED_PRESETS["medium"],
        "level": "medium",
        "running": True,
        "detection_enabled": True,
    }
    demo_lock = threading.Lock()
    demo_wake = threading.Event()
    active_item = None

    def handle_demo_speed(lvl):
        lvl_clean = str(lvl).strip().lower()
        if lvl_clean not in SPEED_PRESETS:
            return False
        with demo_lock:
            demo_state["level"] = lvl_clean
            demo_state["configured_pwm"] = SPEED_PRESETS[lvl_clean]
        demo_wake.set()
        return True

    def handle_demo_conveyor(running):
        with demo_lock:
            demo_state["running"] = bool(running)
        demo_wake.set()
        return True

    def handle_demo_detection(enabled):
        with demo_lock:
            demo_state["detection_enabled"] = bool(enabled)
        demo_wake.set()
        return True

    state_store.set_speed_handler(handle_demo_speed)
    state_store.set_conveyor_handler(handle_demo_conveyor)
    state_store.set_detection_handler(handle_demo_detection)
    state_store.set_esp32_connected(True, virtual=True)

    tick = 0
    while not stop_event.is_set():
        with demo_lock:
            running = demo_state["running"]
            det_enabled = demo_state["detection_enabled"]
            configured_pwm = int(demo_state["configured_pwm"])
            effective_target = float(configured_pwm) if running else 0.0
            cur = demo_state["current_pwm"]
            lvl = demo_state["level"]

            if abs(effective_target - cur) <= 4.0:
                cur = effective_target
            elif cur < effective_target:
                cur += 4.0
            else:
                cur -= 4.0
            demo_state["current_pwm"] = round(cur, 1)

        state_store.record_telemetry({
            "speed_percent": cur,
            "target_percent": configured_pwm,
            "speed_ms": pwm_to_ms(cur),
            "target_ms": pwm_to_ms(configured_pwm),
            "level": lvl,
            "mode": "automatic" if running else "stopped",
            "running": running,
            "virtual": True,
            "timestamp": time.time(),
        })

        # 16-tick simulation cycle (~4.0 s): the AI camera keeps scanning even when the belt is stopped;
        # the cylinder pushes the object into the tray only while the belt is running (running=True).
        cycle = tick % 16
        if det_enabled and tick >= 4:
            if cycle == 4:
                active_item = random.choice(shapes)
                cid, shape_name, cyl_num = active_item
                state_store.record_detection({
                    "stage": "scanning",
                    "class_id": cid,
                    "shape": shape_name,
                    "target_cylinder": cyl_num,
                    "confidence": round(random.uniform(0.84, 0.93), 2),
                    "fps": round(random.uniform(22.0, 27.5), 1),
                    "inference_ms": round(random.uniform(24.0, 32.0), 1),
                    "conveyor_running": running,
                    "timestamp": time.time(),
                })
            elif cycle == 6 and active_item is not None:
                cid, shape_name, cyl_num = active_item
                now_ts = time.time()
                conf_val = round(random.uniform(0.93, 0.99), 2)
                t_str = datetime.fromtimestamp(now_ts).strftime("%H:%M:%S")
                svg_bytes = build_demo_svg_bytes(shape_name, conf_val, t_str)
                saved_demo = snapshot_manager.save_snapshot(svg_bytes, shape_name, ext=".svg")
                demo_snap_url = (
                    saved_demo["url"]
                    if saved_demo
                    else _build_demo_svg_data_url(shape_name, conf_val, t_str)
                )
                state_store.record_detection({
                    "stage": "confirmed",
                    "class_id": cid,
                    "shape": shape_name,
                    "target_cylinder": cyl_num,
                    "confidence": conf_val,
                    "fps": round(random.uniform(23.0, 28.0), 1),
                    "inference_ms": round(random.uniform(23.0, 30.0), 1),
                    "conveyor_running": running,
                    "snapshot_url": demo_snap_url,
                    "timestamp": now_ts,
                })
            elif cycle == 9 and active_item is not None:
                state_store.record_detection({
                    "stage": "idle",
                    "fps": round(random.uniform(23.0, 28.0), 1),
                    "inference_ms": round(random.uniform(23.0, 30.0), 1),
                    "conveyor_running": running,
                    "timestamp": time.time(),
                })
            elif cycle == 12 and active_item is not None:
                if running:
                    cid, shape_name, cyl_num = active_item
                    cyl_dict = {
                        "xilanh1": cyl_num == 1,
                        "xilanh2": cyl_num == 2,
                        "xilanh3": cyl_num == 3,
                    }
                    raw_line = (
                        f"xilanh1:{'y' if cyl_dict['xilanh1'] else 'n'}, "
                        f"xilanh2:{'y' if cyl_dict['xilanh2'] else 'n'}, "
                        f"xilanh3:{'y' if cyl_dict['xilanh3'] else 'n'}, "
                        f"class_id:{cid}"
                    )
                    state_store.record_cylinder_push({
                        "cylinders": cyl_dict,
                        "pushed_cylinders": [cyl_num],
                        "shape": shape_name,
                        "manual": False,
                        "virtual": True,
                        "raw": raw_line,
                        "timestamp": time.time(),
                    })
                active_item = None
        else:
            active_item = None

        tick += 1
        demo_wake.wait(timeout=0.25)
        demo_wake.clear()


def main():
    parser = argparse.ArgumentParser(
        description="Remote monitoring & control web server for the 3D Shape Sorting System"
    )
    parser.add_argument("--host", default=DEFAULT_HOST, help="Listen address (default: 0.0.0.0)")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="HTTP port (default: 8080)")
    parser.add_argument(
        "--esp32",
        action="store_true",
        help="Connect directly to the ESP32 (or Virtual ESP32) without the camera",
    )
    parser.add_argument(
        "--demo",
        action="store_true",
        help="Run automatic demo data to preview the web UI",
    )
    parser.add_argument(
        "--auth-file",
        default=None,
        help=f"Local credentials file path (default: {DESKTOP_AUTH_TXT})",
    )
    parser.add_argument(
        "--auth-user",
        default=None,
        help="Control login username (optional; the Desktop file takes priority)",
    )
    parser.add_argument(
        "--auth-pass",
        default=None,
        help="Control login password (optional; the Desktop file takes priority)",
    )
    args = parser.parse_args()

    if args.auth_file or args.auth_user or args.auth_pass is not None:
        auth_manager.reload_users(
            override_user=args.auth_user,
            override_pass=args.auth_pass,
            auth_file=args.auth_file,
        )

    stop_event = threading.Event()
    esp32_comm = None

    if args.esp32:
        parent_dir = str(BASE_DIR.parent)
        if parent_dir not in sys.path:
            sys.path.insert(0, parent_dir)
        from pi_esp32_comm import PiESP32Comm

        esp32_comm = PiESP32Comm(
            on_cylinder_push=state_store.record_cylinder_push,
            on_telemetry=state_store.record_telemetry,
            on_detection=state_store.record_detection,
            on_connection_change=state_store.set_esp32_connected,
        )
        state_store.set_speed_handler(esp32_comm.send_speed)
        state_store.set_conveyor_handler(esp32_comm.send_running_state)
        state_store.set_detection_handler(esp32_comm.set_detection_enabled)
        state_store.set_reset_handler(esp32_comm.reset_pushed_counts)
        state_store.set_esp32_connected(
            esp32_comm.virtual_mode or esp32_comm.ser is not None,
            virtual=esp32_comm.virtual_mode,
        )
    elif args.demo:
        print("[DEMO] Running the conveyor, AI camera & cylinder simulation...")
        sim_thread = threading.Thread(
            target=_run_demo_simulation,
            args=(stop_event,),
            daemon=True,
        )
        sim_thread.start()

    httpd = ReusableThreadingHTTPServer(
        (args.host, args.port),
        DashboardHTTPRequestHandler,
    )
    local_ip = get_local_ip()
    print("=" * 64)
    print(" 3D SHAPE SORTING MONITORING SYSTEM - WEB SERVER (REALTIME)")
    print(f" Public domain      : {PUBLIC_DOMAIN_URL}")
    print(f" LAN access         : http://{local_ip}:{args.port}")
    print(f" On the Pi          : http://localhost:{args.port}")
    print(f" Fast protocols     : WebSocket (/api/ws) + Chunked SSE (/api/events)")
    print(f" Snapshot folder    : {snapshot_manager.snapshots_dir} (max {snapshot_manager.max_files} images)")
    print(f" Access control     : {auth_manager.describe_status()}")
    print(" Press Ctrl+C to stop the server.")
    print("=" * 64)
    tunnel_manager.start_auto()

    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n[WEB] Stopping server...")
    finally:
        stop_event.set()
        tunnel_manager.stop()
        httpd.server_close()
        if esp32_comm is not None:
            esp32_comm.close()


if __name__ == "__main__":
    main()
