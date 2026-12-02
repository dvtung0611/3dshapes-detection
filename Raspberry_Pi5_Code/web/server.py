# server.py - Backend Web Server cho Hệ Thống Phân Loại Vật Thể 3D trên Raspberry Pi 5

import argparse
from collections import deque
from datetime import datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import mimetypes
import os
from pathlib import Path
import queue
import random
import socket
import sys
import threading
import time
import urllib.error
import urllib.request


BASE_DIR = Path(__file__).resolve().parent
TEMPLATES_DIR = BASE_DIR / "templates"
STATIC_DIR = BASE_DIR / "static"

DEFAULT_HOST = "0.0.0.0"
DEFAULT_PORT = 8080
ESP32_STALE_SECONDS = 5.0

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
        self._pending_bridge_speed_level = None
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
            if handler is None:
                # Dành cho chế độ cầu nối 2 terminal (realtime_detectionv2.py sẽ lấy lệnh này)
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
        }

    def pop_pending_bridge_speed_level(self):
        with self._lock:
            lvl = self._pending_bridge_speed_level
            self._pending_bridge_speed_level = None
            return lvl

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
            for key in self._counts:
                self._counts[key] = 0
            for cyl in self._cylinders.values():
                cyl["push_count"] = 0
                cyl["last_pushed_at"] = None
            self._recent_events.clear()
            self._last_cylinder_message = None
            snapshot = self._build_snapshot_unlocked()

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


class DashboardHTTPRequestHandler(BaseHTTPRequestHandler):
    """Xử lý HTTP cho Frontend, REST API và Server-Sent Events (SSE)."""

    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        if self.path.startswith("/api/"):
            return
        super().log_message(fmt, *args)

    def _send_json(self, data, status=HTTPStatus.OK):
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self):
        self.send_response(HTTPStatus.NO_CONTENT)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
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

        if clean_path == "/api/events":
            self._handle_sse()
            return

        self._send_json({"error": "Not found"}, HTTPStatus.NOT_FOUND)

    def do_POST(self):
        clean_path = self.path.split("?", 1)[0]
        content_length = int(self.headers.get("Content-Length", "0"))
        raw_body = self.rfile.read(content_length) if content_length > 0 else b"{}"

        if clean_path == "/api/reset":
            snapshot = state_store.reset_counts()
            self._send_json({"ok": True, "state": snapshot})
            return

        if clean_path == "/api/speed":
            try:
                payload = json.loads(raw_body.decode("utf-8"))
            except json.JSONDecodeError:
                self._send_json({"error": "Invalid JSON"}, HTTPStatus.BAD_REQUEST)
                return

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

        if clean_path == "/api/internal/event":
            try:
                payload = json.loads(raw_body.decode("utf-8"))
            except json.JSONDecodeError:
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

            pending_lvl = state_store.pop_pending_bridge_speed_level()
            self._send_json({"ok": True, "pending_speed_level": pending_lvl})
            return

        self._send_json({"error": "Not found"}, HTTPStatus.NOT_FOUND)

    def _handle_sse(self):
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "keep-alive")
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


def _post_internal_event(base_url, event_type, data, speed_cb_holder):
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
            fn = speed_cb_holder.get("fn")
            if pending_lvl and fn is not None:
                fn(pending_lvl)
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
        speed_cb_holder = {"fn": None}
        print(
            f"[WEB] Phát hiện Web Server đã chạy sẵn tại cổng {port}. "
            f"Tự động đồng bộ dữ liệu tới http://{local_ip}:{port}"
        )

        def on_push_bridge(evt):
            threading.Thread(
                target=_post_internal_event,
                args=(bridge_url, "cylinder_push", evt, speed_cb_holder),
                daemon=True,
            ).start()

        def on_telemetry_bridge(tel):
            threading.Thread(
                target=_post_internal_event,
                args=(bridge_url, "telemetry", tel, speed_cb_holder),
                daemon=True,
            ).start()

        def set_connected_bridge(connected, virtual=False):
            threading.Thread(
                target=_post_internal_event,
                args=(
                    bridge_url,
                    "esp32_connected",
                    {"connected": connected, "virtual": virtual},
                    speed_cb_holder,
                ),
                daemon=True,
            ).start()

        def set_speed_bridge(fn):
            speed_cb_holder["fn"] = fn

        return {
            "server": None,
            "on_cylinder_push": on_push_bridge,
            "on_telemetry": on_telemetry_bridge,
            "set_esp32_connected": set_connected_bridge,
            "set_speed_handler": set_speed_bridge,
            "url": f"http://{local_ip}:{port}",
        }

    server_thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    server_thread.start()

    print(
        f"[WEB] Dashboard đang chạy tại: http://{local_ip}:{port} "
        f"(hoặc http://localhost:{port})"
    )

    return {
        "server": httpd,
        "on_cylinder_push": state_store.record_cylinder_push,
        "on_telemetry": state_store.record_telemetry,
        "set_esp32_connected": state_store.set_esp32_connected,
        "set_speed_handler": state_store.set_speed_handler,
        "url": f"http://{local_ip}:{port}",
    }


def _run_demo_simulation(stop_event):
    """Chế độ mô phỏng đầy đủ để test Web độc lập (hỗ trợ cả chỉnh tốc độ trên Web)."""
    shapes = [
        (0, "Cuboid", 1),
        (1, "Cube", 2),
        (2, "Cylinder", 3),
    ]
    demo_state = {
        "current_pwm": float(SPEED_PRESETS["medium"]),
        "target_pwm": SPEED_PRESETS["medium"],
        "level": "medium",
    }
    demo_lock = threading.Lock()

    def handle_demo_speed(lvl):
        lvl_clean = str(lvl).strip().lower()
        if lvl_clean not in SPEED_PRESETS:
            return False
        with demo_lock:
            demo_state["level"] = lvl_clean
            demo_state["target_pwm"] = SPEED_PRESETS[lvl_clean]
        return True

    state_store.set_speed_handler(handle_demo_speed)
    state_store.set_esp32_connected(True, virtual=True)

    tick = 0
    while not stop_event.is_set():
        with demo_lock:
            target = float(demo_state["target_pwm"])
            cur = demo_state["current_pwm"]
            lvl = demo_state["level"]
            if abs(target - cur) <= 2.5:
                cur = target
            elif cur < target:
                cur += 2.5
            else:
                cur -= 2.5
            demo_state["current_pwm"] = round(cur, 1)

        state_store.record_telemetry({
            "speed_percent": cur,
            "target_percent": int(target),
            "speed_ms": pwm_to_ms(cur),
            "target_ms": pwm_to_ms(target),
            "level": lvl,
            "mode": "automatic",
            "running": True,
            "virtual": True,
            "timestamp": time.time(),
        })

        # Cứ ~3.5 giây mô phỏng 1 vật thể được đẩy vào khay
        if tick > 0 and tick % 14 == 0:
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
        description="Web Server theo dõi từ xa Hệ Thống Phân Loại Vật Thể 3D"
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
    args = parser.parse_args()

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
    print("=" * 60)
    print(" HỆ THỐNG GIÁM SÁT PHÂN LOẠI VẬT THỂ 3D - WEB SERVER")
    print(f" Truy cập trên Pi : http://localhost:{args.port}")
    print(f" Truy cập từ xa   : http://{local_ip}:{args.port}")
    print(" Nhấn Ctrl+C để dừng server.")
    print("=" * 60)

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
