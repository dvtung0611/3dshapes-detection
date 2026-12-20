# pi_esp32_comm.py

import json
import time
import threading

try:
    import serial
    from serial.tools import list_ports
except ImportError:
    serial = None
    list_ports = None


# ==================================================
# CONFIGURATION
# ==================================================

BAUDRATE = 115200

CONFIRM_TIME = 0.35      # Object stable for 0.35 s -> fast confirmation while filtering single-frame noise
LOST_TIMEOUT = 0.20      # Object absent for 0.20 s => new object allowed

CLASS_NAMES = {
    0: "Cuboid",
    1: "Cube",
    2: "Cylinder",
}

# Fixed cylinder assignment matching ESP32 firmware:
#   Xilanh 1 -> Cuboid   (class_id 0)
#   Xilanh 2 -> Cylinder (class_id 2)
#   Xilanh 3 -> Cube     (class_id 1)
CLASS_TO_CYLINDER = {
    0: 1,
    1: 3,
    2: 2,
}
FIXED_CYLINDER_TO_CLASS = {
    cyl: cid for cid, cyl in CLASS_TO_CYLINDER.items()
}

# 3 Conveyor Speed Presets (% PWM)
SPEED_PRESETS = {
    "slow": 50,
    "medium": 65,
    "fast": 80,
}

# Vận tốc dài của băng tải (m/s) tương ứng tại 100% PWM.
# Với 0.20 m/s @ 100% PWM:
#   - Slow   (50% PWM) = 0.10 m/s
#   - Medium (65% PWM) = 0.13 m/s
#   - Fast   (80% PWM) = 0.16 m/s
# (Có thể chỉnh hằng số này theo thực tế đo trên băng tải)
MAX_SPEED_AT_100_PWM_MS = 0.20

# Thời gian trễ mô phỏng vật đi từ camera tới xilanh khi test không có ESP32 (giây)
VIRTUAL_PUSH_DELAY_SEC = 0.55


def pwm_to_ms(pwm_percent):
    """Quy đổi từ % PWM (0..100) sang vận tốc m/s."""
    return round((max(0.0, float(pwm_percent)) / 100.0) * MAX_SPEED_AT_100_PWM_MS, 3)


def speed_level_from_pwm(pwm_percent):
    """Xác định tên mức tốc độ (slow / medium / fast / stopped) từ % PWM."""
    pct = float(pwm_percent)
    if pct <= 0.5:
        return "stopped"
    closest = min(SPEED_PRESETS.items(), key=lambda kv: abs(pct - kv[1]))
    return closest[0]


# ==================================================
# USB PORT DETECTION (PRIORITIZE ESPRESSIF USB OTG)
# ==================================================

def find_esp32_port():
    """
    Ưu tiên nhận diện đúng cổng Native USB OTG của ESP32-S3 (Espressif VID 0x303A),
    sau đó mới fallback sang ttyACM / ttyUSB tổng quát.
    """
    if list_ports is None:
        return None

    try:
        ports = list(list_ports.comports())
    except Exception:
        return None

    # 1. Ưu tiên cao nhất: Espressif Native USB VID (0x303A) trên cổng ttyACM / COM
    for port in ports:
        if getattr(port, "vid", None) == 0x303A and "ttyACM" in str(port.device):
            return port.device

    for port in ports:
        if getattr(port, "vid", None) == 0x303A:
            return port.device

    # 2. Fallback trên Linux Raspberry Pi: cổng CDC ACM (/dev/ttyACM*)
    for port in ports:
        if "ttyACM" in str(port.device):
            return port.device

    # 3. Fallback cho bo dùng chip cầu USB-UART (/dev/ttyUSB*)
    for port in ports:
        if "ttyUSB" in str(port.device):
            return port.device

    return None


# ==================================================
# HELPER: PARSE CYLINDER PUSH FEEDBACK
# ==================================================

def parse_cylinder_feedback(line):
    """
    Parse ESP32 cylinder push feedback line, e.g.:
      "xilanh1:y, xilanh2:n, xilanh3:n, class_id:0"
      "xilanh1:n, xilanh2:y, xilanh3:n"
    Returns dict or None if line is not a cylinder feedback message.
    """
    lower = line.lower()
    if "xilanh1:" not in lower and "xilanh2:" not in lower and "xilanh3:" not in lower:
        return None

    cylinders = {
        "xilanh1": False,
        "xilanh2": False,
        "xilanh3": False,
    }
    class_id_raw = None

    parts = [part.strip() for part in line.split(",") if part.strip()]
    for part in parts:
        if ":" not in part:
            continue
        key, val = part.split(":", 1)
        key_clean = key.strip().lower()
        val_clean = val.strip().lower()

        if key_clean in cylinders:
            cylinders[key_clean] = val_clean in ("y", "yes", "1", "true")
        elif key_clean == "class_id":
            class_id_raw = val.strip()

    pushed_numbers = [
        idx for idx, name in enumerate(("xilanh1", "xilanh2", "xilanh3"), start=1)
        if cylinders[name]
    ]

    return {
        "cylinders": cylinders,
        "pushed_cylinders": pushed_numbers,
        "class_id_raw": class_id_raw,
        "raw": line,
    }


# ==================================================
# PI <-> ESP32 COMMUNICATION (USB HOTPLUG + VIRTUAL)
# ==================================================

class PiESP32Comm:

    def __init__(
        self,
        port=None,
        on_cylinder_push=None,
        on_telemetry=None,
        on_detection=None,
        on_connection_change=None,
        on_snapshot_capture=None,
        allow_virtual=True,
    ):
        self.on_cylinder_push = on_cylinder_push
        self.on_telemetry = on_telemetry
        self.on_detection = on_detection
        self.on_connection_change = on_connection_change
        self.on_snapshot_capture = on_snapshot_capture
        self.allow_virtual = allow_virtual
        self._fixed_port = port

        self.tx_lock = threading.Lock()
        self.state_lock = threading.RLock()
        self.virtual_wake_event = threading.Event()

        self.ser = None
        self.port = None
        self.virtual_mode = False
        self._ever_had_hardware = False

        # Detection state (hoạt động độc lập kể cả khi băng tải đang dừng!)
        self.detection_enabled = True
        self.candidate_class = None
        self.candidate_start = None
        self.object_confirmed = False
        self.sent_class = None
        self.confirmed_snapshot_url = None
        self.dispatched_to_belt = False
        self.lost_start = None
        self._last_metrics_push = 0.0
        self._last_vision_stage = "idle"

        # Pushed object counters & conveyor telemetry state
        self.pushed_counts = {
            "Cuboid": 0,
            "Cube": 0,
            "Cylinder": 0,
        }
        self.cylinder_to_class = dict(FIXED_CYLINDER_TO_CLASS)

        # Default preset: Medium (65% PWM)
        self.conveyor_speed = 0.0
        self.target_speed = SPEED_PRESETS["medium"]
        self.speed_level = "medium"
        self.system_mode = "stopped"
        self.system_running = False
        self._last_logged_mode = None
        self._last_logged_target = None

        self.running = True

        detected_port = port if port is not None else find_esp32_port()
        if detected_port is not None and serial is not None and self._open_serial_port(detected_port):
            self.virtual_mode = False
            self._ever_had_hardware = True
            print(f"[USB] Connected to ESP32-S3 on {self.port}")
        else:
            if not allow_virtual:
                raise RuntimeError(
                    "ESP32 USB serial port not found. Check USB OTG cable and ESP32 port."
                )
            self.virtual_mode = True
            self.port = "VIRTUAL_ESP32"
            self.conveyor_speed = float(SPEED_PRESETS["medium"])
            self.system_mode = "automatic"
            self.system_running = True
            print(
                "[VIRTUAL ESP32] Chưa cắm ESP32 -> Bật chế độ Giả lập ESP32 "
                "(Tự động chuyển sang mạch thật ngay khi bạn cắm cáp USB OTG!)."
            )

        # Luồng quản lý hợp nhất: đọc USB thật + tự động kết nối lại / cắm nóng (Hot-plug) + mô phỏng khi chưa cắm mạch
        self.comm_thread = threading.Thread(
            target=self._comm_manager_loop,
            daemon=True,
        )
        self.comm_thread.start()

    # --------------------------------------------------
    # SERIAL OPEN / CLOSE & HOTPLUG HELPERS
    # --------------------------------------------------

    def _open_serial_port(self, port_name):
        if serial is None or not port_name:
            return False
        try:
            ser = serial.Serial(
                port=port_name,
                baudrate=BAUDRATE,
                timeout=0.03,
                write_timeout=0.3,
                rtscts=False,
                dsrdtr=False,
            )
            # Cầu USB-UART CH343 (VID 0x1A86) nối RTS->EN, DTR->IO0 qua mạch auto-reset.
            # Nếu để RTS=True chip ESP32-S3 bị giữ ở trạng thái reset -> phải hạ cả RTS/DTR
            # để chip chạy bình thường từ flash. Native USB OTG (0x303A) không bị ảnh hưởng.
            try:
                ser.rts = False
            except Exception:
                pass
            try:
                ser.dtr = False
            except Exception:
                pass
            time.sleep(0.6)
            try:
                ser.reset_input_buffer()
            except Exception:
                pass

            with self.tx_lock:
                self.ser = ser
                self.port = port_name

            # Yêu cầu ESP32 gửi ngay bản tin trạng thái thực tế và đồng bộ mức tốc độ đã chọn
            self._send_json_command({"event": "get_status"})
            return True
        except Exception as err:
            print(f"[USB WARN] Không thể mở cổng {port_name}: {err}")
            return False

    def _close_serial_port(self):
        with self.tx_lock:
            ser = self.ser
            self.ser = None
        if ser is not None:
            try:
                ser.close()
            except Exception:
                pass

    def _notify_connection(self, connected, virtual=False):
        if self.on_connection_change is not None:
            try:
                self.on_connection_change(bool(connected), virtual=bool(virtual))
            except Exception as err:
                print(f"[CALLBACK ERROR] on_connection_change: {err}")

    # --------------------------------------------------
    # DETECTION EVENT CALLBACK HELPER
    # --------------------------------------------------

    def _emit_detection(
        self,
        stage,
        class_id=None,
        confidence=None,
        fps=None,
        inference_ms=None,
        conveyor_running=None,
        snapshot_url=None,
    ):
        self._last_vision_stage = stage
        if self.on_detection is None:
            return
        shape_name = CLASS_NAMES.get(class_id) if class_id in CLASS_NAMES else None
        target_cyl = CLASS_TO_CYLINDER.get(class_id) if class_id in CLASS_NAMES else None
        if conveyor_running is None:
            with self.state_lock:
                conveyor_running = bool(self.system_running)
        payload = {
            "stage": stage,
            "class_id": class_id,
            "shape": shape_name,
            "target_cylinder": target_cyl,
            "confidence": round(float(confidence), 3) if confidence is not None else None,
            "fps": round(float(fps), 1) if fps is not None else None,
            "inference_ms": round(float(inference_ms), 1) if inference_ms is not None else None,
            "conveyor_running": bool(conveyor_running),
            "snapshot_url": snapshot_url,
            "timestamp": time.time(),
        }
        try:
            self.on_detection(payload)
        except Exception as callback_err:
            print(f"[CALLBACK ERROR] on_detection: {callback_err}")

    # --------------------------------------------------
    # UNIFIED USB + HOTPLUG + VIRTUAL MANAGER LOOP
    # --------------------------------------------------

    def _comm_manager_loop(self):
        last_hotplug_scan = 0.0

        while self.running:
            # Chế độ 1: Đang ở chế độ Giả lập (chưa từng cắm ESP32 thật)
            if self.virtual_mode:
                now_mono = time.monotonic()
                # Cứ mỗi 2 giây quét xem người dùng có vừa cắm cáp USB ESP32-S3 thật vào Pi không
                if serial is not None and (now_mono - last_hotplug_scan) >= 2.0:
                    last_hotplug_scan = now_mono
                    candidate_port = self._fixed_port or find_esp32_port()
                    if candidate_port and self._open_serial_port(candidate_port):
                        with self.state_lock:
                            self.virtual_mode = False
                            self._ever_had_hardware = True
                            self.conveyor_speed = 0.0
                            self.system_running = False
                            self.system_mode = "stopped"
                            lvl = self.speed_level
                        print(f"[USB HOTPLUG] Phát hiện ESP32-S3 tại {candidate_port} -> Chuyển sang điều khiển phần cứng thật!")
                        self._notify_connection(True, virtual=False)
                        self.send_speed_level(lvl)
                        continue

                self._step_virtual_telemetry()
                continue

            # Chế độ 2: Đang làm việc với phần cứng ESP32-S3 thật (có tự động kết nối lại nếu lỏng cáp/nhiễu điện)
            if self.ser is None:
                candidate_port = self._fixed_port or find_esp32_port()
                if candidate_port and self._open_serial_port(candidate_port):
                    with self.state_lock:
                        lvl = self.speed_level
                    print(f"[USB RECONNECT] Đã kết nối lại ESP32-S3 tại {candidate_port}!")
                    self._notify_connection(True, virtual=False)
                    self.send_speed_level(lvl)
                else:
                    time.sleep(1.0)
                continue

            # Đọc dữ liệu phản hồi từ ESP32-S3 qua USB OTG
            try:
                line = self.ser.readline()
                if not line:
                    continue

                response = line.decode("utf-8", errors="ignore").strip()
                if not response:
                    continue

                if response.startswith("ACK:"):
                    print(f"[ACK] {response[4:]}")
                    continue

                cyl_parsed = parse_cylinder_feedback(response)
                if cyl_parsed is not None:
                    self._handle_cylinder_feedback(cyl_parsed)
                    continue

                try:
                    data = json.loads(response)
                    if isinstance(data, dict) and data.get("event") == "telemetry":
                        self._handle_telemetry(data)
                    else:
                        print(f"[ESP32 RX] {data}")
                except json.JSONDecodeError:
                    print(f"[ESP32 RX] {response}")

            except Exception as error:
                if not self.running:
                    break
                print(f"[USB DISCONNECTED] Mất kết nối tạm thời với ESP32 ({error}). Đang chờ kết nối lại...")
                self._close_serial_port()
                with self.state_lock:
                    self.conveyor_speed = 0.0
                    self.system_running = False
                    self.system_mode = "stopped"
                    self.dispatched_to_belt = False
                self._notify_connection(False, virtual=False)
                time.sleep(0.8)

    def _step_virtual_telemetry(self):
        with self.state_lock:
            configured_target = int(self.target_speed)
            effective_target = float(configured_target) if self.system_running else 0.0
            current = self.conveyor_speed

            step = 5.0
            if abs(effective_target - current) <= step:
                current = effective_target
            elif current < effective_target:
                current += step
            else:
                current -= step

            self.conveyor_speed = round(current, 1)
            running = self.system_running
            mode = "automatic" if running else "stopped"
            is_ramping = abs(effective_target - current) > 0.05

        self._handle_telemetry({
            "speed": current,
            "target_speed": configured_target,
            "mode": mode,
            "running": running,
        })

        wait_sec = 0.10 if is_ramping else 0.40
        self.virtual_wake_event.wait(timeout=wait_sec)
        self.virtual_wake_event.clear()

    def _simulate_virtual_push(self, class_id):
        """Mô phỏng xilanh đẩy vật sau khi Camera xác nhận vật thể (chỉ khi băng tải đang chạy ở chế độ Virtual)."""
        time.sleep(VIRTUAL_PUSH_DELAY_SEC)
        with self.state_lock:
            can_push = self.running and self.virtual_mode and self.system_running
        if not can_push:
            return
        cyl_num = CLASS_TO_CYLINDER[class_id]
        raw_line = (
            f"xilanh1:{'y' if cyl_num == 1 else 'n'}, "
            f"xilanh2:{'y' if cyl_num == 2 else 'n'}, "
            f"xilanh3:{'y' if cyl_num == 3 else 'n'}, "
            f"class_id:{class_id}"
        )
        parsed = parse_cylinder_feedback(raw_line)
        if parsed is not None:
            self._handle_cylinder_feedback(parsed)

    # --------------------------------------------------
    # LOW-LEVEL JSON SENDER
    # --------------------------------------------------

    def _send_json_command(self, payload):
        if self.virtual_mode:
            return True

        message = (json.dumps(payload, separators=(",", ":")) + "\n").encode("utf-8")

        with self.tx_lock:
            ser = self.ser
            if ser is None:
                return False
            try:
                ser.write(message)
                ser.flush()
                return True
            except Exception as error:
                print(f"[USB TX ERROR] {error}")
                try:
                    ser.close()
                except Exception:
                    pass
                self.ser = None

        self._notify_connection(False, virtual=False)
        return False

    def _send_json_command_async(self, payload, log_msg=None):
        """Gửi lệnh USB trên luồng riêng để phản hồi API tức thì không chờ I/O."""
        if self.virtual_mode:
            return True
        if self.ser is None:
            return False

        def _worker():
            if self._send_json_command(payload) and log_msg:
                print(log_msg)

        threading.Thread(target=_worker, daemon=True).start()
        return True

    # --------------------------------------------------
    # SEND OBJECT CLASS & CONVEYOR COMMANDS
    # --------------------------------------------------

    def send_object(self, class_id):
        if class_id not in CLASS_NAMES:
            print(f"[ERROR] Invalid class ID: {class_id}")
            return False

        with self.state_lock:
            if not self.detection_enabled or not self.system_running:
                return False
            is_virtual = self.virtual_mode

        if is_virtual:
            print(
                f"[VIRTUAL TX] {CLASS_NAMES[class_id]} "
                f"| class_id={class_id} -> Giả lập Xilanh {CLASS_TO_CYLINDER[class_id]} đẩy vật"
            )
            threading.Thread(
                target=self._simulate_virtual_push,
                args=(class_id,),
                daemon=True,
            ).start()
            return True

        payload = {
            "event": "new_object",
            "class_id": str(class_id),
        }

        if self._send_json_command(payload):
            print(
                f"[TX] {CLASS_NAMES[class_id]} "
                f"| class_id={class_id} -> Xilanh {CLASS_TO_CYLINDER[class_id]}"
            )
            return True

        return False

    def _dispatch_confirmed_waiting_object_if_any(self):
        """Nếu có vật vừa được Camera nhận diện lúc băng tải dừng và vẫn đang nằm dưới Camera khi băng tải chạy, gửi xuống ESP32 ngay."""
        waiting_cid = None
        with self.state_lock:
            if (
                self.detection_enabled
                and self.system_running
                and self.object_confirmed
                and not self.dispatched_to_belt
                and self.sent_class in CLASS_NAMES
            ):
                waiting_cid = self.sent_class
                self.dispatched_to_belt = True

        if waiting_cid is not None:
            if not self.send_object(waiting_cid):
                with self.state_lock:
                    self.dispatched_to_belt = False

    def send_speed_level(self, level):
        """
        Chỉnh tốc độ băng tải theo 3 mức:
          - 'slow'   -> 50% PWM (0.10 m/s)
          - 'medium' -> 65% PWM (0.13 m/s)
          - 'fast'   -> 80% PWM (0.16 m/s)
        """
        lvl = str(level).strip().lower()
        if lvl not in SPEED_PRESETS:
            print(f"[ERROR] Invalid speed level: {level} (expected slow, medium, fast)")
            return False

        pwm_val = SPEED_PRESETS[lvl]

        with self.state_lock:
            self.speed_level = lvl
            self.target_speed = pwm_val
            is_virtual = self.virtual_mode

        if is_virtual:
            self.virtual_wake_event.set()
            print(
                f"[VIRTUAL SPEED] Level={lvl.upper()} "
                f"({pwm_val}% PWM ~ {pwm_to_ms(pwm_val):.2f} m/s)"
            )
            return True

        payload = {
            "event": "set_speed",
            "level": lvl,
            "speed": pwm_val,
        }
        log_msg = (
            f"[TX] Set speed level = {lvl.upper()} "
            f"({pwm_val}% PWM ~ {pwm_to_ms(pwm_val):.2f} m/s)"
        )
        return self._send_json_command_async(payload, log_msg=log_msg)

    def send_speed(self, speed_or_level):
        """Hỗ trợ truyền tên mức ('slow'/'medium'/'fast') hoặc số % PWM (50/65/80)."""
        if isinstance(speed_or_level, str) and speed_or_level.strip().lower() in SPEED_PRESETS:
            return self.send_speed_level(speed_or_level)

        pct = float(speed_or_level)
        lvl = speed_level_from_pwm(pct)
        if lvl == "stopped":
            return self.send_running_state(False)
        return self.send_speed_level(lvl)

    def send_running_state(self, running):
        """
        Gửi lệnh chạy/dừng băng tải xuống ESP32.
        LƯU Ý QUAN TRỌNG: Dừng băng tải KHÔNG tắt hay xóa trạng thái nhận diện Camera AI!
        """
        run_bool = bool(running)

        with self.state_lock:
            if not self.virtual_mode and self.ser is None:
                print("[USB WARN] Không thể chạy/dừng băng tải vì ESP32 chưa kết nối USB.")
                return False
            self.system_running = run_bool
            self.system_mode = "automatic" if run_bool else "stopped"
            if not run_bool:
                self.dispatched_to_belt = False
            is_virtual = self.virtual_mode

        if is_virtual:
            self.virtual_wake_event.set()
            print(f"[VIRTUAL STATE] Conveyor running = {run_bool}")
            if run_bool:
                self._dispatch_confirmed_waiting_object_if_any()
            return True

        payload = {
            "event": "set_state",
            "running": run_bool,
        }
        ok = self._send_json_command(payload)
        if ok:
            print(f"[TX] Set conveyor running = {run_bool}")
            if run_bool:
                self._dispatch_confirmed_waiting_object_if_any()
        return ok

    def set_detection_enabled(self, enabled):
        """Bật / dừng nhận diện AI độc lập hoàn toàn với băng tải."""
        en_bool = bool(enabled)
        with self.state_lock:
            self.detection_enabled = en_bool
            self._reset_detection_unlocked()
            is_running = self.system_running
        status_label = "ENABLED" if en_bool else "PAUSED"
        print(f"[DETECT] Object recognition = {status_label} (Conveyor running={is_running})")
        self._emit_detection("idle" if en_bool else "paused", conveyor_running=is_running)
        return True

    def is_detection_enabled(self):
        with self.state_lock:
            return self.detection_enabled

    def reset_pushed_counts(self):
        with self.state_lock:
            for key in self.pushed_counts:
                self.pushed_counts[key] = 0
            self.confirmed_snapshot_url = None
            # Nếu băng tải đang dừng (hoặc vật chưa gửi lệnh đẩy), cho phép Camera chụp lại snapshot mới ngay cho mẻ mới
            if not self.system_running or not self.dispatched_to_belt:
                self._reset_detection_unlocked()
        print("[COUNTS] Reset pushed object counters & active snapshot reference")
        return True

    # --------------------------------------------------
    # HANDLE CYLINDER FEEDBACK & TELEMETRY
    # --------------------------------------------------

    def _handle_cylinder_feedback(self, parsed):
        pushed_cylinders = parsed["pushed_cylinders"]
        class_id_raw = parsed["class_id_raw"]
        shape_name = None
        is_manual = class_id_raw == "manual"

        with self.state_lock:
            if class_id_raw in ("0", "1", "2"):
                cid = int(class_id_raw)
                shape_name = CLASS_NAMES[cid]
            elif not is_manual and pushed_cylinders:
                mapped_cid = self.cylinder_to_class.get(pushed_cylinders[0])
                if mapped_cid in CLASS_NAMES:
                    shape_name = CLASS_NAMES[mapped_cid]

            if shape_name in self.pushed_counts:
                self.pushed_counts[shape_name] += 1

            counts_snapshot = dict(self.pushed_counts)

        cyl_summary = ", ".join(
            f"{k}:{'y' if v else 'n'}"
            for k, v in parsed["cylinders"].items()
        )
        pushed_label = (
            shape_name if shape_name
            else ("Manual" if is_manual else "Unknown")
        )
        print(
            f"[XILANH] {cyl_summary} | Pushed={pushed_label} | "
            f"Counts: Cube={counts_snapshot['Cube']}, "
            f"Cuboid={counts_snapshot['Cuboid']}, "
            f"Cylinder={counts_snapshot['Cylinder']}"
        )

        if self.on_cylinder_push is not None:
            try:
                self.on_cylinder_push({
                    "cylinders": parsed["cylinders"],
                    "pushed_cylinders": pushed_cylinders,
                    "shape": shape_name,
                    "manual": is_manual,
                    "raw": parsed["raw"],
                    "virtual": self.virtual_mode,
                    "timestamp": time.time(),
                })
            except Exception as callback_err:
                print(f"[CALLBACK ERROR] on_cylinder_push: {callback_err}")

    def _handle_telemetry(self, data):
        speed_pct = float(data.get("speed", 0.0))
        target_pct = int(data.get("target_speed", 0))
        mode = str(data.get("mode", "stopped"))
        running = bool(data.get("running", False))
        speed_ms = pwm_to_ms(speed_pct)
        target_ms = pwm_to_ms(target_pct)
        level = speed_level_from_pwm(target_pct if target_pct > 0 else speed_pct)

        just_started = False
        with self.state_lock:
            was_running = self.system_running
            self.conveyor_speed = speed_pct
            self.target_speed = target_pct
            self.system_mode = mode
            self.system_running = running
            if not running:
                self.dispatched_to_belt = False
            elif not was_running and running:
                just_started = True
            if level != "stopped":
                self.speed_level = level
            active_level = self.speed_level

        if just_started:
            # Nếu bấm nút cứng START trên tủ điện khi có vật đang nằm sẵn dưới Camera
            self._dispatch_confirmed_waiting_object_if_any()

        if (
            mode != self._last_logged_mode
            or target_pct != self._last_logged_target
        ):
            self._last_logged_mode = mode
            self._last_logged_target = target_pct
            print(
                f"[CONVEYOR] Mode={mode} | Level={active_level.upper()} | "
                f"Speed={speed_ms:.2f} m/s ({speed_pct:.1f}% PWM)"
            )

        if self.on_telemetry is not None:
            try:
                self.on_telemetry({
                    "speed_percent": speed_pct,
                    "target_percent": target_pct,
                    "speed_ms": speed_ms,
                    "target_ms": target_ms,
                    "level": active_level,
                    "mode": mode,
                    "running": running,
                    "virtual": self.virtual_mode,
                    "timestamp": time.time(),
                })
            except Exception as callback_err:
                print(f"[CALLBACK ERROR] on_telemetry: {callback_err}")

    # --------------------------------------------------
    # YOLO DETECTION STATE MACHINE (INDEPENDENT OF CONVEYOR)
    # Call once per inference frame
    # --------------------------------------------------

    def update_detection(
        self,
        class_id,
        confidence=None,
        fps=None,
        inference_ms=None,
        snapshot_fn=None,
    ):
        """
        Xử lý kết quả nhận diện theo từng khung hình Camera:
        - Hoạt động ĐỘC LẬP 100% kể cả khi băng tải đang dừng hay đang chạy!
        - Chỉ khi băng tải đang chạy (system_running=True) mới gửi lệnh kích hoạt hàng đợi xilanh.
        - Ngay khoảnh khắc vật thể được xác nhận (confirmed), gọi snapshot_fn chụp 1 bức ảnh đẩy lên Web.
        """
        emit_stage = None
        emit_cid = None
        emit_snap_url = None
        should_confirm = False
        elapsed = 0.0
        now = time.monotonic()

        with self.state_lock:
            is_running = bool(self.system_running)

            if not self.detection_enabled:
                if (
                    self.candidate_class is not None
                    or self.object_confirmed
                    or self.lost_start is not None
                ):
                    self._reset_detection_unlocked()
                    emit_stage = "paused"
            else:
                if class_id is None:
                    if self.object_confirmed:
                        if self.lost_start is None:
                            self.lost_start = now
                        if now - self.lost_start >= LOST_TIMEOUT:
                            self._reset_object()
                            emit_stage = "idle"
                    elif self.candidate_class is not None:
                        self.candidate_class = None
                        self.candidate_start = None
                        emit_stage = "idle"
                    elif (now - self._last_metrics_push) >= 2.0 and fps is not None:
                        self._last_metrics_push = now
                        emit_stage = "idle"
                elif class_id in CLASS_NAMES:
                    self.lost_start = None
                    # Nếu vật dưới Camera được đổi trực tiếp sang hình khối khác (ví dụ lúc dừng băng test bằng tay),
                    # chuyển ngay sang quét hình khối mới!
                    if self.object_confirmed and class_id != self.sent_class:
                        self._reset_detection_unlocked()

                    if not self.object_confirmed:
                        if class_id != self.candidate_class:
                            self.candidate_class = class_id
                            self.candidate_start = now
                            emit_stage = "scanning"
                            emit_cid = class_id
                            print(f"[DETECT] Candidate: {CLASS_NAMES[class_id]}")
                        else:
                            elapsed = now - self.candidate_start
                            should_confirm = elapsed >= CONFIRM_TIME
                    elif (now - self._last_metrics_push) >= 2.0 and fps is not None:
                        # Giữ cập nhật FPS/độ tin cậy mượt mà khi vật đang nằm yên dưới Camera lúc băng dừng
                        self._last_metrics_push = now
                        emit_stage = "confirmed"
                        emit_cid = self.sent_class
                        emit_snap_url = self.confirmed_snapshot_url

        if emit_stage is not None:
            self._emit_detection(
                emit_stage,
                class_id=emit_cid,
                confidence=confidence,
                fps=fps,
                inference_ms=inference_ms,
                conveyor_running=is_running,
                snapshot_url=emit_snap_url,
            )
            return

        if should_confirm:
            confirmed_now = False
            need_belt_send = False

            with self.state_lock:
                if self.detection_enabled and not self.object_confirmed:
                    self.object_confirmed = True
                    self.sent_class = class_id
                    self.confirmed_snapshot_url = None
                    self._last_metrics_push = now
                    is_running = bool(self.system_running)
                    need_belt_send = is_running
                    self.dispatched_to_belt = False
                    confirmed_now = True

            if need_belt_send:
                if self.send_object(class_id):
                    with self.state_lock:
                        self.dispatched_to_belt = True
                    print(
                        f"[CONFIRMED] {CLASS_NAMES[class_id]} after {elapsed:.2f}s "
                        f"-> Dispatched to Xilanh {CLASS_TO_CYLINDER[class_id]}"
                    )
                else:
                    print(
                        f"[CONFIRMED] {CLASS_NAMES[class_id]} after {elapsed:.2f}s "
                        f"(USB pending)"
                    )
            elif confirmed_now:
                print(
                    f"[CONFIRMED] {CLASS_NAMES[class_id]} after {elapsed:.2f}s "
                    f"(Conveyor stopped - live camera recognition active)"
                )

            if confirmed_now:
                captured_url = None
                snap_cb = snapshot_fn if snapshot_fn is not None else self.on_snapshot_capture
                if snap_cb is not None:
                    try:
                        captured_url = snap_cb(class_id, CLASS_NAMES.get(class_id), confidence)
                    except Exception as snap_err:
                        print(f"[SNAPSHOT ERROR] {snap_err}")
                    with self.state_lock:
                        if self.object_confirmed and self.sent_class == class_id:
                            self.confirmed_snapshot_url = captured_url

                self._emit_detection(
                    "confirmed",
                    class_id=class_id,
                    confidence=confidence,
                    fps=fps,
                    inference_ms=inference_ms,
                    conveyor_running=is_running,
                    snapshot_url=captured_url,
                )

    # --------------------------------------------------
    # RESET AFTER OBJECT LEAVES CAMERA
    # --------------------------------------------------

    def _reset_detection_unlocked(self):
        self.candidate_class = None
        self.candidate_start = None
        self.object_confirmed = False
        self.sent_class = None
        self.confirmed_snapshot_url = None
        self.dispatched_to_belt = False
        self.lost_start = None

    def _reset_object(self):
        print("[RESET] Object left detection zone")
        self._reset_detection_unlocked()

    # --------------------------------------------------
    # CLOSE USB
    # --------------------------------------------------

    def close(self):
        self.running = False
        self.virtual_wake_event.set()
        self._close_serial_port()
        print("[ESP32] Closed")
