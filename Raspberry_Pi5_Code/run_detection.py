import os

from pathlib import Path
import threading
import time
import cv2
import numpy as np
from picamera2 import Picamera2
from libcamera import controls
import libcamera

try:
    import ncnn
except ImportError:
    ncnn = None

from pi_esp32_comm import CLASS_NAMES, PiESP32Comm
from web.server import start_background_web_server


# ==========================================
# 1. CONFIGURATION
# ==========================================

BASE_DIR = Path(__file__).resolve().parent
MODEL_PATH = str(BASE_DIR / "best_ncnn_model")
WEB_PORT = 8080

CONF_THRESHOLD = 0.25
IOU_THRESHOLD = 0.45
MAX_DETECTIONS = 10

CAMERA_WIDTH = 640
CAMERA_HEIGHT = 480
CAMERA_FPS_MIN = 56
CAMERA_FPS_MAX = 56

SHOW_MASKS = False
SHOW_LABELS = True
SHOW_CONFIDENCE = True
SNAPSHOT_JPEG_QUALITY = 85
SHOW_GUI = os.name == "nt" or bool(
    os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")
)

# On Raspberry Pi 5 (4x Cortex-A76):
# For a 320x320 input, 3 NEON FP16 threads give the best end-to-end throughput
# (~54-55 fps) while leaving 1 core for camera ISP, VNC and the web server.
# NCNN_THREADS can be overridden from the environment to benchmark 2 vs 3 vs 4.
NCNN_THREADS = int(os.environ.get("NCNN_THREADS") or 3)
NCNN_USE_FP16 = os.environ.get("NCNN_FP16", "1") != "0"

# Keep OpenCV single-threaded for the small resize so it does not compete with NCNN
try:
    cv2.setNumThreads(1)
except Exception:
    pass

# Crisp BGR colours for each 3D shape class
SHAPE_COLORS_BGR = {
    0: (235, 88, 145),   # Cuboid   - violet
    1: (230, 152, 12),   # Cube     - blue
    2: (118, 196, 24),   # Cylinder - green
}


# ==========================================
# 1.5 STATUS LED (GPIO 26 = header pin 37)
# ==========================================

LED_GPIO_PIN = 26      # BCM GPIO 26 -> physical pin 37
LED_HOLD_TIME = 0.3    # keep LED on briefly so a single missed frame does not flicker it


class StatusLED:
    """LED that is lit while the camera is detecting at least one object."""

    def __init__(self, pin):
        self._led = None
        self._state = False
        try:
            from gpiozero import LED
            self._led = LED(pin)
            self._led.off()
        except Exception as e:
            print(f"[LED] GPIO {pin} unavailable ({e}) - LED disabled")

    @property
    def is_on(self):
        return self._state

    def set(self, on):
        on = bool(on)
        if on == self._state:
            return
        self._state = on
        if self._led is not None:
            try:
                self._led.on() if on else self._led.off()
            except Exception as e:
                print(f"[LED] Error: {e}")
        print(f"[LED] {'ON' if on else 'OFF'}")

    def close(self):
        if self._led is not None:
            try:
                self._led.off()
                self._led.close()
            except Exception:
                pass


# ==========================================
# 2. FAST NATIVE NCNN DETECTOR (SKIP UNUSED SEG HEAD)
# ==========================================

def _parse_ncnn_metadata(model_dir):
    imgsz = 320
    names = dict(CLASS_NAMES)
    meta_file = Path(model_dir) / "metadata.yaml"
    if not meta_file.is_file():
        return imgsz, names

    try:
        in_imgsz = False
        in_names = False
        parsed_names = {}
        for raw_line in meta_file.read_text(encoding="utf-8").splitlines():
            stripped = raw_line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            if not raw_line.startswith(" "):
                in_imgsz = stripped.startswith("imgsz:")
                in_names = stripped.startswith("names:")
                continue
            if in_imgsz and stripped.startswith("-"):
                val = stripped.lstrip("-").strip()
                if val.isdigit():
                    imgsz = int(val)
                    in_imgsz = False
            elif in_names and ":" in stripped:
                k_part, v_part = stripped.split(":", 1)
                if k_part.strip().isdigit():
                    parsed_names[int(k_part.strip())] = v_part.strip().strip("'\"")
        if parsed_names:
            names = parsed_names
    except Exception:
        pass

    return imgsz, names


class FastNCNNDetector:
    """
    Direct C++ NCNN inference engine tuned for the Raspberry Pi 5 (ARMv8.2 Cortex-A76):
    - Enables hardware FP16 instructions + lightmode over L2/L3 cache.
    - Reuses a fixed letterbox buffer (no RAM allocation per frame).
    - Extracts only the bounding-box branch ('out0') and skips the segmentation branch
      ('out1') when SHOW_MASKS=False, which is 2.5-3x faster while keeping 100% of the
      detection accuracy.
    """

    def __init__(self, model_dir, num_threads=2, use_fp16=True):
        self.imgsz, self.names = _parse_ncnn_metadata(model_dir)
        self.num_classes = len(self.names)

        self.net = ncnn.Net()
        self.net.opt.use_vulkan_compute = False
        self.net.opt.lightmode = True
        self.net.opt.num_threads = max(1, int(num_threads))
        self.net.opt.use_fp16_packed = bool(use_fp16)
        self.net.opt.use_fp16_storage = bool(use_fp16)
        self.net.opt.use_fp16_arithmetic = bool(use_fp16)
        # Winograd GEMM conv is slow on Cortex-A76 NEON; plain conv is ~7% faster
        self.net.opt.use_sgemm_convolution = False

        param_path = str(Path(model_dir) / "model.ncnn.param")
        bin_path = str(Path(model_dir) / "model.ncnn.bin")
        self.net.load_param(param_path)
        self.net.load_model(bin_path)

        self._cached_hw = None
        self._pad_buf = None
        self._scale = 1.0
        self._pad_x = 0
        self._pad_y = 0
        self._new_unpad = (self.imgsz, self.imgsz)

    def _prepare_letterbox(self, h, w):
        if self._cached_hw == (h, w):
            return
        r = min(self.imgsz / h, self.imgsz / w)
        new_w = int(round(w * r))
        new_h = int(round(h * r))
        dw = (self.imgsz - new_w) * 0.5
        dh = (self.imgsz - new_h) * 0.5
        self._scale = r
        self._pad_x = int(round(dw - 0.1))
        self._pad_y = int(round(dh - 0.1))
        self._new_unpad = (new_w, new_h)
        self._pad_buf = np.full((self.imgsz, self.imgsz, 3), 114, dtype=np.uint8)
        self._cached_hw = (h, w)

    def predict(self, frame, conf_thres=CONF_THRESHOLD, iou_thres=IOU_THRESHOLD, max_det=MAX_DETECTIONS):
        h, w = frame.shape[:2]
        self._prepare_letterbox(h, w)
        nw, nh = self._new_unpad
        px, py = self._pad_x, self._pad_y

        cv2.resize(
            frame,
            (nw, nh),
            dst=self._pad_buf[py : py + nh, px : px + nw],
            interpolation=cv2.INTER_LINEAR,
        )

        mat_in = ncnn.Mat.from_pixels(
            self._pad_buf,
            ncnn.Mat.PixelType.PIXEL_BGR2RGB,
            self.imgsz,
            self.imgsz,
        )
        mat_in.substract_mean_normalize(
            [0.0, 0.0, 0.0],
            [1.0 / 255.0, 1.0 / 255.0, 1.0 / 255.0],
        )

        with self.net.create_extractor() as ex:
            ex.input("in0", mat_in)
            _, out0 = ex.extract("out0")
            arr = np.array(out0)

        cls_scores = arr[4 : 4 + self.num_classes, :]
        max_scores = cls_scores.max(axis=0)
        keep_mask = max_scores >= conf_thres
        if not np.any(keep_mask):
            return []

        boxes_cxcywh = arr[:4, keep_mask].T
        scores_kept = max_scores[keep_mask]
        cls_ids = cls_scores[:, keep_mask].argmax(axis=0)

        cx = boxes_cxcywh[:, 0]
        cy = boxes_cxcywh[:, 1]
        bw = boxes_cxcywh[:, 2]
        bh = boxes_cxcywh[:, 3]

        inv_scale = 1.0 / self._scale
        x1 = np.clip((cx - 0.5 * bw - px) * inv_scale, 0.0, float(w))
        y1 = np.clip((cy - 0.5 * bh - py) * inv_scale, 0.0, float(h))
        x2 = np.clip((cx + 0.5 * bw - px) * inv_scale, 0.0, float(w))
        y2 = np.clip((cy + 0.5 * bh - py) * inv_scale, 0.0, float(h))

        nms_boxes = np.stack([x1, y1, x2 - x1, y2 - y1], axis=1).tolist()
        indices = cv2.dnn.NMSBoxes(
            nms_boxes,
            scores_kept.tolist(),
            float(conf_thres),
            float(iou_thres),
        )
        if len(indices) == 0:
            return []

        idx_flat = np.array(indices, dtype=np.int32).reshape(-1)
        idx_flat = idx_flat[np.argsort(-scores_kept[idx_flat])][:max_det]

        detections = []
        for idx in idx_flat:
            cid = int(cls_ids[idx])
            detections.append({
                "class_id": cid,
                "name": self.names.get(cid, f"Class_{cid}"),
                "conf": float(scores_kept[idx]),
                "xyxy": (
                    int(round(x1[idx])),
                    int(round(y1[idx])),
                    int(round(x2[idx])),
                    int(round(y2[idx])),
                ),
            })
        return detections


def draw_detections_fast(
    image,
    detections,
    show_labels=SHOW_LABELS,
    show_conf=SHOW_CONFIDENCE,
    line_width=2,
):
    """Draw detection boxes directly with C++ OpenCV (< 0.2 ms, ~25x faster than the Ultralytics annotator)."""
    canvas = image.copy()
    for det in detections:
        x1, y1, x2, y2 = det["xyxy"]
        cid = det["class_id"]
        color = SHAPE_COLORS_BGR.get(cid, (0, 220, 120))
        cv2.rectangle(canvas, (x1, y1), (x2, y2), color, line_width, cv2.LINE_AA)

        if show_labels or show_conf:
            parts = []
            if show_labels:
                parts.append(det["name"])
            if show_conf:
                parts.append(f"{det['conf']:.2f}")
            label = " ".join(parts)
            (tw, th), _ = cv2.getTextSize(label, cv2.FONT_HERSHEY_SIMPLEX, 0.55, 2)
            ty1 = max(0, y1 - th - 10)
            ty2 = ty1 + th + 10
            cv2.rectangle(canvas, (x1, ty1), (x1 + tw + 12, ty2), color, -1)
            cv2.putText(
                canvas,
                label,
                (x1 + 6, ty2 - 6),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.55,
                (255, 255, 255),
                2,
                cv2.LINE_AA,
            )
    return canvas


print("Loading NCNN model...")

use_fast_ncnn = (
    ncnn is not None
    and not SHOW_MASKS
    and (Path(MODEL_PATH) / "model.ncnn.param").is_file()
)

if use_fast_ncnn:
    detector = FastNCNNDetector(
        MODEL_PATH,
        num_threads=NCNN_THREADS,
        use_fp16=NCNN_USE_FP16,
    )
    yolo_fallback = None
    print(
        f"Fast NCNN engine loaded! (imgsz={detector.imgsz}, "
        f"threads={NCNN_THREADS}, fp16={NCNN_USE_FP16})"
    )
    print("Classes:", detector.names)
else:
    from ultralytics import YOLO

    yolo_fallback = YOLO(MODEL_PATH)
    detector = None
    print("Ultralytics model loaded!")
    print("Classes:", yolo_fallback.names)


# ==========================================
# 3. INITIALIZE CAMERA (HIGH-FPS BINNED SENSOR MODE)
# ==========================================

picam2 = Picamera2()

# Automatically pick the 2x2-binned sensor mode that keeps the full field of view
# (e.g. 2304x1296 @ 56 fps on the IMX708), avoiding the narrow crop of the 1536x864
# mode and the heavy readout of 4608x2592.
fast_sensor_size = None
try:
    modes = list(picam2.sensor_modes)
    max_crop_w = max(
        ((m.get("crop_limits") or (0, 0, 0, 0))[2] for m in modes),
        default=0,
    )
    for mode in modes:
        sz = mode.get("size")
        fps_cap = mode.get("fps") or 0
        crop_w = (mode.get("crop_limits") or (0, 0, 0, 0))[2]
        is_full_fov = (max_crop_w <= 0) or (crop_w >= max_crop_w * 0.95)
        if (
            is_full_fov
            and sz
            and sz[0] >= CAMERA_WIDTH
            and sz[1] >= CAMERA_HEIGHT
            and fps_cap >= CAMERA_FPS_MAX
        ):
            if fast_sensor_size is None or (sz[0] * sz[1] < fast_sensor_size[0] * fast_sensor_size[1]):
                fast_sensor_size = sz
except Exception:
    fast_sensor_size = None

cam_cfg_kwargs = {
    "main": {
        "size": (CAMERA_WIDTH, CAMERA_HEIGHT),
        "format": "RGB888",
    },
    "transform": libcamera.Transform(
        hflip=True,
        vflip=True,
    ),
    "buffer_count": 4,
    "queue": True,
}
if fast_sensor_size is not None:
    cam_cfg_kwargs["sensor"] = {"output_size": fast_sensor_size}

try:
    config = picam2.create_video_configuration(**cam_cfg_kwargs)
except Exception:
    cam_cfg_kwargs.pop("sensor", None)
    config = picam2.create_preview_configuration(**cam_cfg_kwargs)

picam2.configure(config)
picam2.start()

min_frame_us = int(round(1_000_000 / CAMERA_FPS_MAX))
max_frame_us = int(round(1_000_000 / CAMERA_FPS_MIN))
try:
    picam2.set_controls({
        "AfMode": controls.AfModeEnum.Continuous,
        "FrameDurationLimits": (min_frame_us, max_frame_us),
    })
except Exception:
    try:
        picam2.set_controls({
            "AfMode": controls.AfModeEnum.Continuous,
        })
    except Exception:
        pass

time.sleep(0.8)

print(
    f"Camera started! (Target: {CAMERA_FPS_MIN}-{CAMERA_FPS_MAX} FPS"
    + (f", Sensor mode: {fast_sensor_size}" if fast_sensor_size else "")
    + ")"
)


# ==========================================
# 3.5 INITIALIZE WEB SERVER & ESP32 COMM
# ==========================================

web_ctx = start_background_web_server(port=WEB_PORT)
save_snapshot_fn = web_ctx.get("save_snapshot")

esp32 = PiESP32Comm(
    on_cylinder_push=web_ctx["on_cylinder_push"],
    on_telemetry=web_ctx["on_telemetry"],
    on_detection=web_ctx.get("on_detection"),
    on_connection_change=web_ctx["set_esp32_connected"],
)
web_ctx["set_speed_handler"](esp32.send_speed)
web_ctx["set_conveyor_handler"](esp32.send_running_state)
web_ctx["set_detection_handler"](esp32.set_detection_enabled)
web_ctx["set_reset_handler"](esp32.reset_pushed_counts)
web_ctx["set_esp32_connected"](
    esp32.virtual_mode or esp32.ser is not None,
    virtual=esp32.virtual_mode,
)

print("ESP32 communication & Web Dashboard ready!")

status_led = StatusLED(LED_GPIO_PIN)


# ==========================================
# 4. ASYNC PIPELINE THREADS (CAPTURE + GUI DISPLAY)
# ==========================================

latest_frame = None
latest_frame_seq = 0
frame_cond = threading.Condition()
stop_event = threading.Event()

gui_cond = threading.Condition()
gui_payload = None
gui_seq = 0


def camera_capture():
    global latest_frame, latest_frame_seq

    while not stop_event.is_set():
        try:
            frame = picam2.capture_array()
            with frame_cond:
                latest_frame = frame
                latest_frame_seq += 1
                frame_cond.notify_all()
        except Exception as e:
            if stop_event.is_set():
                break
            print("Camera error:", e)
            time.sleep(0.01)


def gui_display_worker():
    """Independent OpenCV window thread so XWayland/VNC never slows down the AI loop."""
    rendered_seq = 0

    while not stop_event.is_set():
        with gui_cond:
            if gui_seq == rendered_seq:
                gui_cond.wait(timeout=0.05)
            if stop_event.is_set():
                break
            if gui_payload is None or gui_seq == rendered_seq:
                continue
            item = gui_payload
            rendered_seq = gui_seq

        raw_frame, det_list, fallback_plot, paused_flag, cur_fps, cur_inf_ms = item

        if paused_flag:
            vis = raw_frame.copy()
            cv2.putText(
                vis,
                "DETECTION PAUSED (Conveyor still running)",
                (10, 32),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.65,
                (0, 180, 255),
                2,
            )
        elif fallback_plot is not None:
            vis = fallback_plot.copy()
        else:
            vis = draw_detections_fast(raw_frame, det_list, line_width=2)

        if not paused_flag:
            cv2.putText(
                vis,
                f"FPS: {cur_fps:.1f}",
                (10, 30),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.7,
                (0, 255, 0),
                2,
            )
            cv2.putText(
                vis,
                f"Inference: {cur_inf_ms:.1f} ms",
                (10, 60),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.6,
                (0, 255, 255),
                2,
            )

        cv2.imshow("3D Shapes Detection", vis)
        key = cv2.waitKey(1) & 0xFF
        if key == ord("q"):
            stop_event.set()
            with frame_cond:
                frame_cond.notify_all()
            break


capture_thread = threading.Thread(target=camera_capture, daemon=True)
capture_thread.start()

gui_thread = None
if SHOW_GUI:
    gui_thread = threading.Thread(target=gui_display_worker, daemon=True)
    gui_thread.start()


# ==========================================
# 5. WAIT FOR CAMERA & WARM-UP MODEL
# ==========================================

with frame_cond:
    frame_cond.wait_for(lambda: latest_frame is not None or stop_event.is_set(), timeout=5.0)
    warmup_frame = latest_frame.copy() if latest_frame is not None else None

print("Warming up model...")

if warmup_frame is not None:
    if detector is not None:
        for _ in range(3):
            detector.predict(warmup_frame)
    elif yolo_fallback is not None:
        yolo_fallback.predict(
            source=warmup_frame,
            conf=CONF_THRESHOLD,
            device="cpu",
            verbose=False,
            max_det=MAX_DETECTIONS,
        )

print("Warm-up completed!")
if SHOW_GUI:
    print("Press Q in window (or Ctrl+C) to quit.")
else:
    print("[HEADLESS] No GUI display detected (SSH mode). Press Ctrl+C to quit.")


# ==========================================
# 6. REAL-TIME INFERENCE LOOP (NON-BLOCKING)
# ==========================================

fps_counter = 0
fps_start = time.perf_counter()

display_fps = 0.0
inference_ms = 0.0
processed_seq = 0
led_last_seen = 0.0


def _publish_gui_frame(raw_frame, det_list, fallback_plot, paused_flag):
    global gui_payload, gui_seq
    if not SHOW_GUI:
        return
    with gui_cond:
        gui_payload = (
            raw_frame,
            det_list,
            fallback_plot,
            paused_flag,
            display_fps,
            inference_ms,
        )
        gui_seq += 1
        gui_cond.notify()


try:

    while not stop_event.is_set():

        # 1. Wait for a new frame from the camera thread
        with frame_cond:
            if latest_frame_seq == processed_seq:
                frame_cond.wait(timeout=0.02)
            if stop_event.is_set():
                break
            if latest_frame is None or latest_frame_seq == processed_seq:
                continue
            frame = latest_frame
            processed_seq = latest_frame_seq

        # 2. Check AI enable/pause state coming from the web dashboard
        if not esp32.is_detection_enabled():
            status_led.set(False)
            _publish_gui_frame(frame, [], None, True)
            time.sleep(0.03)
            fps_counter = 0
            fps_start = time.perf_counter()
            continue

        # 3. High-speed AI inference (all objects in the frame)
        t0 = time.perf_counter()

        detections = []
        fallback_results = None

        if detector is not None:
            detections = detector.predict(
                frame,
                conf_thres=CONF_THRESHOLD,
                iou_thres=IOU_THRESHOLD,
                max_det=MAX_DETECTIONS,
            )
        else:
            fallback_results = yolo_fallback.predict(
                source=frame,
                conf=CONF_THRESHOLD,
                device="cpu",
                verbose=False,
                max_det=MAX_DETECTIONS,
            )
            boxes = fallback_results[0].boxes
            if boxes is not None and len(boxes) > 0:
                for i in range(len(boxes)):
                    cf = float(boxes.conf[i].item())
                    if cf < CONF_THRESHOLD:
                        continue
                    xyxy = boxes.xyxy[i].tolist()
                    cid = int(boxes.cls[i].item())
                    detections.append({
                        "class_id": cid,
                        "name": CLASS_NAMES.get(cid, f"Class_{cid}"),
                        "conf": cf,
                        "xyxy": (int(xyxy[0]), int(xyxy[1]), int(xyxy[2]), int(xyxy[3])),
                    })
                detections.sort(key=lambda d: d["conf"], reverse=True)

        t1 = time.perf_counter()
        inference_ms = (t1 - t0) * 1000.0

        # 4. Actual FPS measurement
        fps_counter += 1
        elapsed = time.perf_counter() - fps_start
        if elapsed >= 1.0:
            display_fps = fps_counter / elapsed
            fps_counter = 0
            fps_start = time.perf_counter()

        # 5. Update tracker/ESP32 and capture a per-object snapshot on confirmation
        def capture_confirmed_snapshot(_cid, shape_name, conf_val, object_id=None, xyxy=None):
            if save_snapshot_fn is None:
                return None
            if detector is not None:
                if xyxy is not None:
                    match = dict(
                        class_id=_cid,
                        name=shape_name or CLASS_NAMES.get(_cid, "Object"),
                        conf=float(conf_val or 0.0),
                        xyxy=tuple(xyxy),
                    )
                    snap_dets = [match]
                else:
                    snap_dets = detections[:1] if detections else []
                snap_vis = draw_detections_fast(frame, snap_dets, line_width=2)
                if object_id is not None and snap_dets:
                    x1, y1, x2, y2 = snap_dets[0]["xyxy"]
                    color = SHAPE_COLORS_BGR.get(_cid, (0, 220, 120))
                    id_text = f"ID #{object_id}"
                    (iw, ih), _ = cv2.getTextSize(id_text, cv2.FONT_HERSHEY_SIMPLEX, 0.55, 2)
                    cv2.rectangle(snap_vis, (x1, min(y2 + ih + 10, snap_vis.shape[0] - 1)), (x1 + iw + 12, min(y2 + ih + 12, snap_vis.shape[0])), color, -1)
                    cv2.putText(snap_vis, id_text, (x1 + 6, min(y2 + ih + 6, snap_vis.shape[0] - 2)), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 255, 255), 2, cv2.LINE_AA)
            else:
                snap_vis = fallback_results[0].plot(
                    boxes=True,
                    masks=SHOW_MASKS,
                    labels=SHOW_LABELS,
                    conf=SHOW_CONFIDENCE,
                    line_width=2,
                )

            h_img, w_img = snap_vis.shape[:2]
            conf_pct = int(round(float(conf_val or 0.0) * 100))
            id_part = f" #{object_id}" if object_id is not None else ""
            stamp_text = f"{shape_name or 'Object'}{id_part} ({conf_pct}%) | {time.strftime('%d/%m/%Y %H:%M:%S')}"
            overlay = snap_vis.copy()
            cv2.rectangle(overlay, (0, max(0, h_img - 28)), (w_img, h_img), (15, 23, 42), -1)
            cv2.addWeighted(overlay, 0.68, snap_vis, 0.32, 0, snap_vis)
            cv2.putText(
                snap_vis,
                stamp_text,
                (10, h_img - 8),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.48,
                (248, 250, 252),
                1,
                cv2.LINE_AA,
            )

            ok_jpg, jpg_buf = cv2.imencode(
                ".jpg",
                snap_vis,
                [int(cv2.IMWRITE_JPEG_QUALITY), SNAPSHOT_JPEG_QUALITY],
            )
            if not ok_jpg:
                return None
            saved = save_snapshot_fn(jpg_buf.tobytes(), shape_name or "Object", ext=".jpg")
            if not saved:
                return None
            print(
                f"[SNAPSHOT] {saved['filename']} -> Web "
                f"(Saved: {saved['count']}/{saved['max']})"
            )
            return saved["url"]

        esp32.update_detection(
            detections,
            fps=display_fps if display_fps > 0 else None,
            inference_ms=inference_ms,
            snapshot_fn=capture_confirmed_snapshot,
        )

        # 5.5 Status LED: on while the camera sees any object, off when none
        now_led = time.perf_counter()
        if detections:
            led_last_seen = now_led
            status_led.set(True)
        elif status_led.is_on and (now_led - led_last_seen) >= LED_HOLD_TIME:
            status_led.set(False)

        # 6. Hand off to the GUI thread asynchronously (0 ms wait on XWayland/VNC)
        if SHOW_GUI:
            fb_plot = (
                fallback_results[0].plot(
                    boxes=True,
                    masks=SHOW_MASKS,
                    labels=SHOW_LABELS,
                    conf=SHOW_CONFIDENCE,
                    line_width=1,
                )
                if fallback_results is not None
                else None
            )
            _publish_gui_frame(frame, detections, fb_plot, False)


except KeyboardInterrupt:

    print("\nInterrupted by user.")


# ==========================================
# 7. CLEANUP
# ==========================================

finally:

    print("Stopping program...")

    stop_event.set()
    with frame_cond:
        frame_cond.notify_all()
    with gui_cond:
        gui_cond.notify_all()

    capture_thread.join(timeout=2)
    if gui_thread is not None:
        gui_thread.join(timeout=2)

    picam2.stop()

    web_ctx["set_esp32_connected"](False)
    if web_ctx.get("stop_tunnel") is not None:
        web_ctx["stop_tunnel"]()
    if web_ctx["server"] is not None:
        web_ctx["server"].shutdown()

    esp32.close()
    status_led.close()

    if SHOW_GUI:
        cv2.destroyAllWindows()

    print("Program terminated.")
