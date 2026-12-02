# server.py - Backend Web Server cho Hệ Thống Phân Loại Vật Thể 3D trên Raspberry Pi 5

import argparse
from collections import deque
from datetime import datetime
import hashlib
import hmac
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import mimetypes
import os
from pathlib import Path
import queue
import random
import secrets
import socket
import sys
import threading
import time
import urllib.error
import urllib.request


BASE_DIR = Path(__file__).resolve().parent
TEMPLATES_DIR = BASE_DIR / "templates"
STATIC_DIR = BASE_DIR / "static"
DESKTOP_DIR = Path.home() / "Desktop"
DESKTOP_AUTH_TXT = DESKTOP_DIR / "tai_khoan_web.txt"
DESKTOP_AUTH_JSON = DESKTOP_DIR / "tai_khoan_web.json"
USERS_FILE = BASE_DIR / "users.json"

DEFAULT_HOST = "0.0.0.0"
DEFAULT_PORT = 8080
ESP32_STALE_SECONDS = 5.0

# Không lưu cứng tài khoản/mật khẩu trong mã nguồn Git.
# Tài khoản được đọc tự động từ file local trên Desktop của Pi (~/Desktop/tai_khoan_web.txt),
# hoặc qua biến môi trường WEB_ADMIN_USER / WEB_ADMIN_PASS, hoặc cờ dòng lệnh.
ENV_ADMIN_USER = os.environ.get("WEB_ADMIN_USER")
ENV_ADMIN_PASS = os.environ.get("WEB_ADMIN_PASS")
ENV_AUTH_FILE = os.environ.get("WEB_AUTH_FILE")
SESSION_TTL_SECONDS = 12 * 3600
LOGIN_MAX_FAILURES = 10
LOGIN_WINDOW_SECONDS = 60.0
PBKDF2_ITERATIONS = 120_000

# 3 mức tốc độ băng tải cố định (% PWM) và hệ số quy đổi m/s
SPEED_PRESETS = {
    "slow": 50,
    "medium": 65,
    "fast": 80,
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
    """Lấy địa chỉ IP mạng LAN của Raspberry Pi để truy cập từ xa."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("8.8.8.8", 80))
        return sock.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        sock.close()


class AuthManager:
    """Quản lý đăng nhập tài khoản/mật khẩu từ file local trên Pi (Thread-safe)."""

    def __init__(self):
        self._lock = threading.Lock()
        self._users = {}
        self._sessions = {}
        self._failed_attempts = {}
        self._override_user = None
        self._override_pass = None
        self._custom_auth_file = Path(ENV_AUTH_FILE).expanduser() if ENV_AUTH_FILE else None
        self._watched_sig = None
        self._loaded_sources = []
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
        salt = secrets.token_bytes(16)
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

        # Hỗ trợ định dạng tối giản 2 dòng (Dòng 1: tài khoản, Dòng 2: mật khẩu)
        if added == 0 and len(lines) == 2 and "=" not in lines[0] and ":" not in lines[0]:
            if self._register_user_unlocked(lines[0], lines[1], role="admin"):
                added += 1

        return added

    def _reload_unlocked(self):
        self._users.clear()
        self._loaded_sources = []

        # 1. Nạp từ file local trên Desktop Pi (~/Desktop/tai_khoan_web.txt, ...)
        for file_path in self._candidate_files_unlocked():
            if not file_path.is_file():
                continue
            try:
                added = self._load_text_or_json_file_unlocked(file_path)
                if added > 0:
                    self._loaded_sources.append(str(file_path))
            except Exception as err:
                print(f"[AUTH WARN] Không thể đọc file tài khoản {file_path}: {err}")

        # 2. Nạp từ biến môi trường hoặc cờ dòng lệnh (nếu người dùng truyền trực tiếp)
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
                return f"Đã nạp {count} tài khoản điều khiển từ: {sources_str}"
            target_path = self._custom_auth_file or DESKTOP_AUTH_TXT
            return (
                f"CHƯA CẤU HÌNH TÀI KHOẢN (Hãy tạo file {target_path} "
                f"gồm 2 dòng username=... và password=...)"
            )

    def _cleanup_unlocked(self, now):
        expired_tokens = [
            tok for tok, sess in self._sessions.items()
            if sess["expires_at"] <= now
        ]
        for tok in expired_tokens:
            self._sessions.pop(tok, None)

        stale_ips = []
        for ip, timestamps in self._failed_attempts.items():
            while timestamps and (now - timestamps[0]) > LOGIN_WINDOW_SECONDS:
                timestamps.popleft()
            if not timestamps:
                stale_ips.append(ip)
        for ip in stale_ips:
            self._failed_attempts.pop(ip, None)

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
                    f"Raspberry Pi chưa có file tài khoản local ({target_path}). Hãy tạo file này trên Desktop của Pi.",
                    HTTPStatus.SERVICE_UNAVAILABLE,
                )

            attempts = self._failed_attempts.get(client_ip)
            if attempts and len(attempts) >= LOGIN_MAX_FAILURES:
                return (
                    None,
                    "Nhập sai quá nhiều lần. Vui lòng đợi 1 phút rồi thử lại.",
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
                    "Sai tài khoản hoặc mật khẩu",
                    HTTPStatus.UNAUTHORIZED,
                )

            self._failed_attempts.pop(client_ip, None)
            token = secrets.token_urlsafe(32)
            session_user = {
                "username": user_rec["username"],
                "role": user_rec["role"],
            }
            self._sessions[token] = {
                "user": session_user,
                "expires_at": now + SESSION_TTL_SECONDS,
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


class SystemStateStore:
    """Lưu trữ trạng thái thời gian thực (Thread-safe) và phát sự kiện SSE."""

    def __init__(self):
        self._lock = threading.Lock()
        self._subscribers = set()
        self._event_seq = 0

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
        self._cylinders = {
            "xilanh1": {
                "push_count": 0,
                "mapped_class": "Cuboid",
                "last_pushed_at": None,
            },
            "xilanh2": {
                "push_count": 0,
                "mapped_class": "Cube",
                "last_pushed_at": None,
            },
            "xilanh3": {
                "push_count": 0,
                "mapped_class": "Cylinder",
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

        self._esp32_connected = False
        self._esp32_virtual = False
        self._last_esp32_seen = 0.0
        self._last_cylinder_message = None
        self._recent_events = deque(maxlen=12)
        self._started_at = time.time()

    def set_speed_handler(self, handler):
        """Đăng ký hàm gửi lệnh chỉnh tốc độ băng tải xuống ESP32 (hoặc Virtual ESP32)."""
        with self._lock:
            self._speed_handler = handler

    def set_conveyor_handler(self, handler):
        """Đăng ký hàm chạy / dừng băng tải xuống ESP32 (hoặc Virtual ESP32)."""
        with self._lock:
            self._conveyor_handler = handler

    def set_detection_handler(self, handler):
        """Đăng ký hàm bật / dừng nhận diện vật thể AI trên Raspberry Pi."""
        with self._lock:
            self._detection_handler = handler

    def set_reset_handler(self, handler):
        """Đăng ký hàm đồng bộ khi đặt lại bộ đếm."""
        with self._lock:
            self._reset_handler = handler

    def request_conveyor_speed_level(self, level):
        lvl = str(level).strip().lower()
        if lvl not in SPEED_PRESETS:
            return None

        pwm_val = SPEED_PRESETS[lvl]
        target_ms = pwm_to_ms(pwm_val)

        with self._lock:
            handler = self._speed_handler
            self._conveyor["level"] = lvl
            self._conveyor["target_percent"] = pwm_val
            self._conveyor["target_ms"] = target_ms
            is_running = bool(self._conveyor["running"])
            if handler is None:
                self._pending_bridge_speed_level = lvl
            snapshot = self._build_snapshot_unlocked()

        ok = True
        if handler is not None:
            ok = bool(handler(lvl))

        self._broadcast(snapshot)
        return {
            "ok": ok,
            "level": lvl,
            "pwm_percent": pwm_val,
            "speed_ms": target_ms,
            "running": is_running,
        }

    def request_conveyor_running(self, running):
        run_bool = bool(running)

        with self._lock:
            handler = self._conveyor_handler
            self._conveyor["running"] = run_bool
            self._conveyor["mode"] = "automatic" if run_bool else "stopped"
            if handler is None:
                self._pending_bridge_conveyor_running = run_bool
            snapshot = self._build_snapshot_unlocked()

        ok = True
        if handler is not None:
            ok = bool(handler(run_bool))

        with self._lock:
            snapshot = self._build_snapshot_unlocked()

        self._broadcast(snapshot)
        return {
            "ok": ok,
            "running": run_bool,
            "state": snapshot,
        }

    def request_detection_enabled(self, enabled):
        """Bật / dừng nhận diện vật thể AI (băng tải vẫn chạy bình thường)."""
        en_bool = bool(enabled)

        with self._lock:
            handler = self._detection_handler
            self._detection_enabled = en_bool
            if handler is None:
                self._pending_bridge_detection_enabled = en_bool
            snapshot = self._build_snapshot_unlocked()

        ok = True
        if handler is not None:
            ok = bool(handler(en_bool))

        self._broadcast(snapshot)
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
            snapshot = self._build_snapshot_unlocked()
        self._broadcast(snapshot)

    def record_cylinder_push(self, event):
        now = float(event.get("timestamp") or time.time())
        shape = event.get("shape")
        is_manual = bool(event.get("manual", False))
        is_virtual = bool(event.get("virtual", self._esp32_virtual))
        pushed_cylinders = event.get("pushed_cylinders") or []
        raw_msg = event.get("raw") or ""

        with self._lock:
            self._esp32_connected = True
            self._esp32_virtual = is_virtual
            self._last_esp32_seen = now
            if raw_msg:
                self._last_cylinder_message = raw_msg

            if shape in self._counts and not is_manual:
                self._counts[shape] += 1

            for cyl_num in pushed_cylinders:
                cyl_key = f"xilanh{cyl_num}"
                if cyl_key in self._cylinders:
                    self._cylinders[cyl_key]["push_count"] += 1
                    self._cylinders[cyl_key]["last_pushed_at"] = now
                    if shape in self._counts and not is_manual:
                        self._cylinders[cyl_key]["mapped_class"] = shape

            self._event_seq += 1
            time_str = datetime.fromtimestamp(now).strftime("%H:%M:%S")
            self._recent_events.appendleft({
                "id": self._event_seq,
                "time": time_str,
                "timestamp": now,
                "cylinders": pushed_cylinders,
                "shape": shape if shape else ("Thủ công" if is_manual else "Không rõ"),
                "manual": is_manual,
                "virtual": is_virtual,
                "raw": raw_msg,
            })

            snapshot = self._build_snapshot_unlocked()

        self._broadcast(snapshot)

    def record_telemetry(self, telemetry):
        now = float(telemetry.get("timestamp") or time.time())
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

        with self._lock:
            self._esp32_connected = True
            self._esp32_virtual = is_virtual
            self._last_esp32_seen = now
            self._conveyor["speed_percent"] = speed_pct
            self._conveyor["target_percent"] = target_pct
            self._conveyor["speed_ms"] = speed_ms
            self._conveyor["target_ms"] = target_ms
            if lvl in SPEED_PRESETS:
                self._conveyor["level"] = lvl
            self._conveyor["mode"] = mode
            self._conveyor["running"] = running
            snapshot = self._build_snapshot_unlocked()

        self._broadcast(snapshot)

    def reset_counts(self):
        """Đặt lại bộ đếm số lượng vật thể đã đẩy về 0."""
        with self._lock:
            reset_handler = self._reset_handler
            for key in self._counts:
                self._counts[key] = 0
            for cyl in self._cylinders.values():
                cyl["push_count"] = 0
                cyl["last_pushed_at"] = None
            self._recent_events.clear()
            self._last_cylinder_message = None
            if reset_handler is None:
                self._pending_bridge_reset = True
            snapshot = self._build_snapshot_unlocked()

        if reset_handler is not None:
            try:
                reset_handler()
            except Exception:
                pass

        self._broadcast(snapshot)
        return snapshot

    def get_snapshot(self):
        with self._lock:
            return self._build_snapshot_unlocked()

    def _build_snapshot_unlocked(self):
        now = time.time()
        is_fresh = (
            self._esp32_connected
            and (now - self._last_esp32_seen) <= ESP32_STALE_SECONDS
        )
        total = sum(self._counts.values())
        return {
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
            "recent_events": list(self._recent_events),
            "uptime_seconds": int(now - self._started_at),
            "updated_at": now,
        }

    def subscribe(self):
        q = queue.Queue(maxsize=32)
        with self._lock:
            self._subscribers.add(q)
        return q

    def unsubscribe(self, q):
        with self._lock:
            self._subscribers.discard(q)

    def _broadcast(self, snapshot):
        payload = json.dumps(snapshot, ensure_ascii=False)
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


class DashboardHTTPRequestHandler(BaseHTTPRequestHandler):
    """Xử lý HTTP cho Frontend, REST API, Đăng nhập phân quyền và Server-Sent Events (SSE)."""

    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        if self.path.startswith("/api/"):
            return
        super().log_message(fmt, *args)

    def _extract_bearer_token(self):
        auth_header = self.headers.get("Authorization", "").strip()
        if auth_header.lower().startswith("bearer "):
            return auth_header[7:].strip()
        return ""

    def _require_auth(self):
        token = self._extract_bearer_token()
        user = auth_manager.verify_token(token)
        if user is None:
            self._send_json(
                {
                    "ok": False,
                    "error": "Chỉ người dùng đã đăng nhập mới được phép sử dụng các chức năng điều khiển.",
                },
                HTTPStatus.UNAUTHORIZED,
            )
            return None
        return user

    def _send_json(self, data, status=HTTPStatus.OK):
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization")
        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self):
        self.send_response(HTTPStatus.NO_CONTENT)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization")
        self.end_headers()

    def _serve_file(self, file_path, content_type=None):
        if not file_path.is_file():
            self._send_json({"error": "File not found"}, HTTPStatus.NOT_FOUND)
            return

        data = file_path.read_bytes()
        if content_type is None:
            guessed, _ = mimetypes.guess_type(str(file_path))
            content_type = guessed or "application/octet-stream"
            if content_type.startswith("text/") or content_type == "application/javascript":
                content_type += "; charset=utf-8"

        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(data)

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

        if clean_path == "/api/status":
            self._send_json(state_store.get_snapshot())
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

    def do_POST(self):
        clean_path = self.path.split("?", 1)[0]
        content_length = int(self.headers.get("Content-Length", "0"))
        raw_body = self.rfile.read(content_length) if content_length > 0 else b"{}"

        # 1. Xác thực tài khoản & đăng xuất
        if clean_path == "/api/login":
            payload = self._parse_json_body(raw_body)
            if payload is None:
                self._send_json({"ok": False, "error": "Invalid JSON"}, HTTPStatus.BAD_REQUEST)
                return

            client_ip = self.client_address[0] if self.client_address else "unknown"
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
            token = self._extract_bearer_token()
            if not token:
                payload = self._parse_json_body(raw_body) or {}
                token = str(payload.get("token") or "")
            auth_manager.revoke_token(token)
            self._send_json({"ok": True})
            return

        # 2. Sự kiện cầu nối nội bộ trên localhost (chỉ cho phép loopback 127.0.0.1 / ::1)
        if clean_path == "/api/internal/event":
            client_ip = self.client_address[0] if self.client_address else ""
            if client_ip not in ("127.0.0.1", "::1", "::ffff:127.0.0.1"):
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

        # 3. Các chức năng điều khiển (BẮT BUỘC ĐĂNG NHẬP)
        if clean_path in ("/api/reset", "/api/speed", "/api/conveyor", "/api/detection"):
            user = self._require_auth()
            if user is None:
                return

            if clean_path == "/api/reset":
                snapshot = state_store.reset_counts()
                self._send_json({"ok": True, "state": snapshot})
                return

            payload = self._parse_json_body(raw_body)
            if payload is None:
                self._send_json({"error": "Invalid JSON"}, HTTPStatus.BAD_REQUEST)
                return

            if clean_path == "/api/speed":
                req_level = payload.get("level")
                if not req_level and "speed" in payload:
                    try:
                        req_level = level_from_pwm(float(payload["speed"]))
                    except (ValueError, TypeError):
                        req_level = None

                result = state_store.request_conveyor_speed_level(req_level or "")
                if result is None:
                    self._send_json(
                        {"error": "Mức tốc độ không hợp lệ (chọn slow, medium hoặc fast)"},
                        HTTPStatus.BAD_REQUEST,
                    )
                    return

                self._send_json(result)
                return

            if clean_path == "/api/conveyor":
                action = str(payload.get("action") or "").strip().lower()
                if "running" in payload and isinstance(payload["running"], bool):
                    target_running = payload["running"]
                elif action in ("start", "run"):
                    target_running = True
                elif action == "stop":
                    target_running = False
                elif action == "toggle":
                    cur = state_store.get_snapshot()["conveyor"]["running"]
                    target_running = not bool(cur)
                else:
                    self._send_json(
                        {"error": "Thiếu tham số running (true/false) hoặc action (start/stop)"},
                        HTTPStatus.BAD_REQUEST,
                    )
                    return

                result = state_store.request_conveyor_running(target_running)
                self._send_json(result)
                return

            if clean_path == "/api/detection":
                action = str(payload.get("action") or "").strip().lower()
                if "enabled" in payload and isinstance(payload["enabled"], bool):
                    target_enabled = payload["enabled"]
                elif action in ("start", "resume", "enable"):
                    target_enabled = True
                elif action in ("stop", "pause", "disable"):
                    target_enabled = False
                elif action == "toggle":
                    cur = state_store.get_snapshot()["detection_enabled"]
                    target_enabled = not bool(cur)
                else:
                    self._send_json(
                        {"error": "Thiếu tham số enabled (true/false) hoặc action (start/stop)"},
                        HTTPStatus.BAD_REQUEST,
                    )
                    return

                result = state_store.request_detection_enabled(target_enabled)
                self._send_json(result)
                return

        self._send_json({"error": "Not found"}, HTTPStatus.NOT_FOUND)

    def _handle_sse(self):
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "keep-alive")
        self.send_header("X-Accel-Buffering", "no")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()

        subscriber_queue = state_store.subscribe()
        try:
            initial_json = json.dumps(state_store.get_snapshot(), ensure_ascii=False)
            self.wfile.write(f"data: {initial_json}\n\n".encode("utf-8"))
            self.wfile.flush()

            while True:
                try:
                    msg = subscriber_queue.get(timeout=2.5)
                    self.wfile.write(f"data: {msg}\n\n".encode("utf-8"))
                    self.wfile.flush()
                except queue.Empty:
                    heartbeat_json = json.dumps(
                        state_store.get_snapshot(),
                        ensure_ascii=False,
                    )
                    self.wfile.write(f"data: {heartbeat_json}\n\n".encode("utf-8"))
                    self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            pass
        finally:
            state_store.unsubscribe(subscriber_queue)


class ReusableThreadingHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = os.name != "nt"
    daemon_threads = True


def _post_internal_event(base_url, event_type, data, callbacks):
    body = json.dumps({"type": event_type, "data": data}).encode("utf-8")
    req = urllib.request.Request(
        f"{base_url}/api/internal/event",
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=0.5) as resp:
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
            reset_fn = callbacks.get("reset")
            if pending_rst and reset_fn is not None:
                reset_fn()
    except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError):
        pass


def start_background_web_server(host=DEFAULT_HOST, port=DEFAULT_PORT):
    """
    Khởi chạy Web Server trong luồng nền (dùng trong realtime_detectionv2.py).
    Nếu cổng đã có tiến trình web/server.py chạy sẵn, tự động chuyển sang
    chế độ cầu nối HTTP 2 chiều.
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
        print(
            f"[WEB] Phát hiện Web Server đã chạy sẵn tại cổng {port}. "
            f"Tự động đồng bộ dữ liệu tới http://{local_ip}:{port}"
        )

        def on_push_bridge(evt):
            threading.Thread(
                target=_post_internal_event,
                args=(bridge_url, "cylinder_push", evt, callbacks),
                daemon=True,
            ).start()

        def on_telemetry_bridge(tel):
            threading.Thread(
                target=_post_internal_event,
                args=(bridge_url, "telemetry", tel, callbacks),
                daemon=True,
            ).start()

        def set_connected_bridge(connected, virtual=False):
            threading.Thread(
                target=_post_internal_event,
                args=(
                    bridge_url,
                    "esp32_connected",
                    {"connected": connected, "virtual": virtual},
                    callbacks,
                ),
                daemon=True,
            ).start()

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
            "on_cylinder_push": on_push_bridge,
            "on_telemetry": on_telemetry_bridge,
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
        f"[WEB] Dashboard đang chạy tại: http://{local_ip}:{port} "
        f"(hoặc http://localhost:{port})"
    )
    print(f"[AUTH] {auth_manager.describe_status()}")

    return {
        "server": httpd,
        "on_cylinder_push": state_store.record_cylinder_push,
        "on_telemetry": state_store.record_telemetry,
        "set_esp32_connected": state_store.set_esp32_connected,
        "set_speed_handler": state_store.set_speed_handler,
        "set_conveyor_handler": state_store.set_conveyor_handler,
        "set_detection_handler": state_store.set_detection_handler,
        "set_reset_handler": state_store.set_reset_handler,
        "url": f"http://{local_ip}:{port}",
    }


def _run_demo_simulation(stop_event):
    """Chế độ mô phỏng đầy đủ để test Web độc lập (hỗ trợ tốc độ, dừng băng tải & dừng nhận diện)."""
    shapes = [
        (0, "Cuboid", 1),
        (1, "Cube", 2),
        (2, "Cylinder", 3),
    ]
    demo_state = {
        "current_pwm": float(SPEED_PRESETS["medium"]),
        "configured_pwm": SPEED_PRESETS["medium"],
        "level": "medium",
        "running": True,
        "detection_enabled": True,
    }
    demo_lock = threading.Lock()

    def handle_demo_speed(lvl):
        lvl_clean = str(lvl).strip().lower()
        if lvl_clean not in SPEED_PRESETS:
            return False
        with demo_lock:
            demo_state["level"] = lvl_clean
            demo_state["configured_pwm"] = SPEED_PRESETS[lvl_clean]
        return True

    def handle_demo_conveyor(running):
        with demo_lock:
            demo_state["running"] = bool(running)
        return True

    def handle_demo_detection(enabled):
        with demo_lock:
            demo_state["detection_enabled"] = bool(enabled)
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

            if abs(effective_target - cur) <= 2.5:
                cur = effective_target
            elif cur < effective_target:
                cur += 2.5
            else:
                cur -= 2.5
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

        # Cứ ~3.5 giây mô phỏng 1 vật thể được đẩy vào khay (chỉ khi băng tải chạy VÀ đang bật nhận diện)
        if running and det_enabled and tick > 0 and tick % 14 == 0:
            cid, shape_name, cyl_num = random.choice(shapes)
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

        tick += 1
        stop_event.wait(0.25)


def main():
    parser = argparse.ArgumentParser(
        description="Web Server theo dõi & điều khiển từ xa Hệ Thống Phân Loại Vật Thể 3D"
    )
    parser.add_argument("--host", default=DEFAULT_HOST, help="Địa chỉ lắng nghe (mặc định: 0.0.0.0)")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="Cổng HTTP (mặc định: 8080)")
    parser.add_argument(
        "--esp32",
        action="store_true",
        help="Kết nối trực tiếp tới ESP32 (hoặc Virtual ESP32) mà không bật Camera",
    )
    parser.add_argument(
        "--demo",
        action="store_true",
        help="Chạy dữ liệu mô phỏng tự động để xem thử giao diện Web",
    )
    parser.add_argument(
        "--auth-file",
        default=None,
        help=f"Đường dẫn file tài khoản local (mặc định: {DESKTOP_AUTH_TXT})",
    )
    parser.add_argument(
        "--auth-user",
        default=None,
        help="Tài khoản đăng nhập điều khiển (tùy chọn, ưu tiên dùng file trên Desktop)",
    )
    parser.add_argument(
        "--auth-pass",
        default=None,
        help="Mật khẩu đăng nhập điều khiển (tùy chọn, ưu tiên dùng file trên Desktop)",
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
        )
        state_store.set_speed_handler(esp32_comm.send_speed)
        state_store.set_conveyor_handler(esp32_comm.send_running_state)
        state_store.set_detection_handler(esp32_comm.set_detection_enabled)
        state_store.set_reset_handler(esp32_comm.reset_pushed_counts)
        state_store.set_esp32_connected(True, virtual=esp32_comm.virtual_mode)
    elif args.demo:
        print("[DEMO] Đang chạy chế độ mô phỏng băng tải & xilanh tự động...")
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
    print(" HỆ THỐNG GIÁM SÁT PHÂN LOẠI VẬT THỂ 3D - WEB SERVER")
    print(f" Truy cập trên Pi   : http://localhost:{args.port}")
    print(f" Truy cập từ xa     : http://{local_ip}:{args.port}")
    print(f" Phân quyền         : {auth_manager.describe_status()}")
    print(" Nhấn Ctrl+C để dừng server.")
    print("=" * 64)

    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n[WEB] Đang dừng server...")
    finally:
        stop_event.set()
        httpd.server_close()
        if esp32_comm is not None:
            esp32_comm.close()


if __name__ == "__main__":
    main()
