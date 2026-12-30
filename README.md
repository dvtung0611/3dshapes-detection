# Automatic 3D Shape Sorting System — `3dshapes-detection.online`

**Demo Video (YouTube):** https://youtu.be/DkWsWiTQlc0

[![Watch the demo video on YouTube](https://img.youtube.com/vi/DkWsWiTQlc0/hqdefault.jpg)](https://youtu.be/DkWsWiTQlc0)

The system uses a **Camera on a Raspberry Pi 5** with a **YOLO11n-seg (NCNN)** model to detect three types of 3D shapes in real time (**Cuboid**, **Cube**, **Cylinder**), sends commands over **USB OTG** to an **ESP32-S3** that drives the conveyor (one fixed speed) and 3 pneumatic cylinders to push each shape into its tray, and runs an **all-in-one web server directly on the Raspberry Pi 5** behind the domain **`https://3dshapes-detection.online`** (Cloudflare Tunnel + low-latency bidirectional WebSocket + login protection).

Source code: https://github.com/dvtung0611/3dshapes-detection

---

## 1. System Conventions & Key Features

### Fixed tray / cylinder mapping
| Class (`class_id`) | 3D shape | Detection sensor | Push arm |
| :---: | :--- | :---: | :--- |
| `0` | **Cuboid** | Sensor 3 (`GPIO 39`) | **Tray 3 — Cylinder 3** (`GPIO 42`) |
| `1` | **Cube** | Sensor 1 (`GPIO 1`) | **Tray 1 — Cylinder 1** (`GPIO 40`) |
| `2` | **Cylinder** | Sensor 2 (`GPIO 21`) | **Tray 2 — Cylinder 2** (`GPIO 41`) |

> The shape → cylinder assignment is controlled by the bitmask macros `MASK1`, `MASK2`, `MASK3` in `ESP32_Code/esp32_main.c` (bit `N` = `class_id "N"`). After editing them, update `CLASS_TO_CYLINDER` in `pi_esp32_comm.py` and `SHAPE_TO_CYLINDER` in the web UI to match.

### Conveyor speed — one fixed "Standard" speed
* The belt runs at a **single fixed speed**: the motor output (`GPIO 47`) is held **plain `HIGH`** while running (no PWM, no MCPWM). The old `Slow / Medium / Fast` presets, the `m/s` gauge, `set_speed`, `POST /api/speed` and the `MAX_SPEED_AT_100_PWM_MS` calibration were all removed — the web UI now only offers **Run / Stop**.
* The firmware ignores any `set_speed` command still in flight from an older client. To change the belt speed, change it in hardware (motor gearing / driver) or re-introduce a PWM output in `ESP32_Code/esp32_main.c`.

### Multi-object detection with sequential IDs and countdown pushing
* The camera pipeline processes **every detection in each frame** (not only the first one), so several shapes can be on the belt at the same time.
* Each confirmed shape is assigned a **sequential ID by order of appearance** (1, 2, 3, ...). A shape is confirmed after it has been continuously tracked for **`CONFIRM_TIME = 0.5 s`** (reduces false positives from noise and motion).
* **Detection confirmation at Sensor 1 is merged with the Sensor 1 pass.** The camera confirms the shape right at the Sensor 1 boundary (Cylinder 1), so as soon as the object is confirmed the ESP32 counts Sensor 1 as passed **without waiting for a Sensor 1 beam break or a LOW → HIGH release** (the beam may already be HIGH by then). The `object_progress` message for Sensor 1 is emitted immediately on `new_object`.
* Every object carries a **`count` = target cylinder − 1** (Cube = 0, Cylinder = 1, Cuboid = 2) — the remaining sensors it still has to pass. Sensors 2 and 3 decrement `count` by 1 when the object breaks their beam. Their beam breaks are processed immediately (no waiting for the beam to go HIGH again, because the object may already have cleared the sensor). When `count` reaches `0`, the ESP32 pushes the object at that cylinder after the calibrated travel delay (`position_delay_1 = 750 ms`, `position_delay = 1500 ms`, `position_delay_3 = 1500 ms`).
  * **Only a genuine HIGH → LOW transition is counted.** The GPIO ISR accepts a LOW (blocked) edge only if the beam had been continuously HIGH (released) for at least `SENSOR_RELEASE_CONFIRM_MS = 30 ms` before it. A long object that keeps the beam blocked (e.g. a long Cuboid) or contact bounce cannot produce a spurious second count that would steal the next object's count and trigger its cylinder too early.
  * **Push guard (`PUSH_GUARD_SETTLE_MS = 500 ms`).** From the moment an object's `count` reaches `0` at its station (push scheduled) until the piston has fired and settled (travel delay `position_delay` + solenoid pulse `time_position_high = 500 ms` + `500 ms` settle), **only that station's own beam** (Cylinder 1 → Sensor 1, Cylinder 2 → Sensor 2, Cylinder 3 → Sensor 3) is blanked. A bounced edge from the object (e.g. a long Cuboid) or the piston on its own sensor must not be counted as a pass of the next queued object. Downstream sensors are not blanked: a trailing object reaching them during another object's push (e.g. Cube pushed at Cylinder 1 while a Cuboid passes Sensor 3) is still counted. A beam that becomes HIGH during the guard only starts its 30 ms HIGH time when the guard ends.
  * **Pending-push noise rejection.** An object that has passed its sensor and is waiting for its cylinder to fire can never really reach a downstream sensor within the travel delay (station-to-station transit is several times longer), so an edge arriving in that window is dropped without removing the queued object or cancelling its push.
  * **Target-station guard.** `count` can reach `0` only at the sensor of the object's own target cylinder. If an object's edge arrives downstream of its own target (e.g. a Cylinder at Sensor 3 without ever being seen at Sensor 2) it is reported as `MISS` for its target cylinder and discarded — the wrong cylinder never fires. If an object skips its expected sensor (e.g. a Cuboid not seen by Sensor 2, now at Sensor 3), the skipped step is caught up in one edge so the push is still scheduled at the correct (target) cylinder.
  * **Minimum transit time (`min_transit_s1_to_s2 = 2000 ms`, `min_transit_s2_to_s3 = 2500 ms`, `min_transit_s1_to_s3 = 4500 ms`).** An edge is credited to a queued object only if enough time has passed since that object's previous station (creation at Sensor 1 counts as the first station). Measured at the fixed Standard speed: S1→S2 ≈ 2.5–3.1 s, S2→S3 ≈ 4.4 s, S1→S3 ≈ 6.9–7.6 s — well above the minimums (2.0 / 2.5 / 4.5 s), so a real object always passes. A stray edge arriving too early (e.g. a pushed Cuboid still protruding in the tray and re-blocking Sensor 3 right after the next object was confirmed — 20:05:17 log, 53 ms after Cylinder id=59 was created) is logged (`ignored (too fast)`) and dropped without touching the queue: it no longer schedules an empty Cylinder 3 push nor removes the queued object.
  * **Short LOW pulses are rejected (`SENSOR_LOW_CONFIRM_MS = 20 ms`).** A latched LOW edge is processed only if the beam is still LOW 20 ms later; narrower pulses are electrical noise and are ignored.
  * **No duplicate queue nodes.** The ESP32 rejects a `new_object` whose `id` is already in the list, and the Pi never demotes/re-sends a track that has already been dispatched (`dispatched = True`); a late class flip on an object leaving the camera is ignored.
  * Log lines (`[TX]`, `[CONFIRMED]`, `[PROGRESS]`, `[CYLINDER]`, `[MISS]`, `[TRACK]`) carry a wall-clock `HH:MM:SS.mmm` timestamp to correlate them with the ESP32 log.
  * A **Cube** (`count = 0`) has its Cylinder 1 push scheduled the moment `new_object` arrives and fires 750 ms later (`position_delay_1`) after detection.
  * Example: a Cuboid (ID 5, `count = 2`) passes Sensor 2 → `count = 1`, Sensor 3 → `count = 0`, Cylinder 3 pushes.
* If a push misses and the object keeps moving so that its `count` would become negative, the object is **discarded immediately** and a `miss` event is reported to the web UI.
* Objects are stored in a doubly linked list on the ESP32 (`MAX_TRACKED_OBJECTS = 16`); when the pool is exhausted, the oldest already-pushed node is reclaimed automatically.
* The web dashboard shows the **active objects** list (ID, shape, remaining count, target cylinder, state) in real time.

### Camera pipeline performance
* Camera configured for **56 FPS** at 640×480 (`CAMERA_FPS_MIN = CAMERA_FPS_MAX = 56`); measured end-to-end throughput ≈ **41–46 FPS**, with all detections processed per frame.
* Detection confirmation time **0.5 s** (`CONFIRM_TIME` in `pi_esp32_comm.py`), lost-track timeout `0.20 s`.

### All-in-one architecture on the Raspberry Pi 5 (`https://3dshapes-detection.online`)
* **A single server — no VPS, no second SSH window:**
  * The entire frontend and backend (`web/server.py`) run directly on the **Raspberry Pi 5** and are exposed on **`https://3dshapes-detection.online`** through the background **Cloudflare Named Tunnel** service (edge close to Vietnam, typical ping **`~35 – 50 ms`**, HTTPS and DDoS protection included).
* **Bidirectional WebSocket (`/api/ws`) + instant optimistic UI (`0 ms`):**
  * Because the web page and API share the same origin (`https://3dshapes-detection.online`), the browser never pays for a CORS `OPTIONS` preflight; every toggle goes straight over `wss://3dshapes-detection.online/api/ws` in a single packet.
* **AI camera view independent of the conveyor & USB hot-plug for the ESP32:**
  * **Conveyor and AI camera are independent:** when you **stop the conveyor**, the AI camera keeps detecting shapes placed under the lens and shows them on the web (without firing any cylinder); if an object is still under the camera when you press **Run conveyor**, the push command is sent to the ESP32 automatically. Conversely, when **AI is paused**, the conveyor keeps running freely.
  * **Automatic snapshots (`snapshots/` — up to `10,000` images):**
    * Each time the AI camera confirms a 3D shape, it saves an annotated image (bounding box + confidence label) to `snapshots/` on the Raspberry Pi 5 and pushes it to the web under the matching shape (**Cuboid**, **Cube**, **Cylinder**), in the **AI Camera View** and the **Timeline** (tap the image to enlarge).
    * The folder keeps at most **`10,000` images** using FIFO eviction: the oldest images are deleted first.
    * Pressing **Reset** clears the whole `snapshots/` folder and resets the production counters to `0`.
  * **Automatic USB hot-plug reconnect for the ESP32-S3:** prefers the native USB OTG port (`VID 0x303A`); if the Pi boots before the ESP32 is plugged in (or the cable is reconnected), the Pi switches from simulation to real hardware control instantly without restarting the program.
  * Glassmorphism interface inspired by **Weather & Smart Home apps**, with **☀️ Bright sky** / **🌙 Aurora night** themes.

### Login & security
| Access level | Permissions on the UI and API |
| :--- | :--- |
| **Guest (not logged in)** | **View only**: live AI camera view, tray counters, conveyor run state, cylinder states 1/2/3, active objects and timeline. All control commands are rejected with `401 Unauthorized` on both REST API and WebSocket. |
| **Operator (logged in)** | **Full independent control**:<br>• **Conveyor (`Run` / `Stop`)**: start or stop the belt remotely (the AI camera keeps detecting while the belt is stopped).<br>• **AI camera (`Enable AI` / `Pause`)**: pause AI detection while the belt keeps running, or resume it.<br>• **Reset**: zero the production counters and delete all snapshots on the Pi. |

* **Account security (NOT stored in Git — persistent HMAC-signed session token):**
  * Credentials live only on the Pi desktop at `~/Desktop/tai_khoan_web.txt`:
    ```bash
    cat << 'EOF' > ~/Desktop/tai_khoan_web.txt
    username=<your_username>
    password=<your_password>
    EOF
    chmod 600 ~/Desktop/tai_khoan_web.txt
    ```
  * Sessions use an **HMAC-SHA256** signature, so the login stays valid for **12 hours** across page reloads and program restarts on the Pi, and is invalidated immediately if you change the password file or press **Log out**.

---

## 2. Directory Structure

```text
3dshapes_detection/
├── .github/workflows/
│   └── deploy-pages.yml              # Builds the static demo on GitHub Pages (fallback)
├── ESP32_Code/
│   └── esp32_main.c                  # ESP-IDF firmware for ESP32-S3 (USB OTG + UART bridge, fixed-speed motor, 3 sensors, 3 cylinders, linked-list tracker)
├── Raspberry_Pi5_Code/               # All code deployed on the Raspberry Pi 5 (~/Desktop/3dshapes_detection)
│   ├── best_ncnn_model/              # YOLO11n-seg model exported to NCNN
│   ├── snapshots/                    # Auto-created folder storing up to 10,000 snapshots
│   ├── pi_esp32_comm.py              # Async USB communication, multi-object tracker, countdown state & snapshots
│   ├── run_detection.py              # Main program: Camera + YOLO + ESP32 + Web server on port 8080
│   ├── setup_cloudflare_tunnel.sh    # One-shot installer for the background Cloudflare Tunnel
│   ├── test_pi_esp32_usb.py          # Keyboard test tool for USB commands and the web UI
│   └── web/                          # Real-time web server (standard Python only)
│       ├── server.py                 # Backend HTTP + WebSocket (/api/ws) + Chunked SSE + Cloudflare IP/Cache
│       ├── templates/index.html      # Smart Sorting Station UI (3dshapes-detection.online)
│       └── static/
│           ├── css/style.css         # Glassmorphism Bright / Aurora themes, responsive
│           └── js/app.js             # Same-origin instant sync (Optimistic UI + WebSocket)
├── Bao_cao/                          # Báo cáo đồ án để nộp: 41.Đinh Văn Tùng.docx + 41.Đinh Văn Tùng.pdf (kèm README.md mô tả hồ sơ)
├── Ban_ve_dien/                      # Bản vẽ điện AutoCAD Electrical: Sheet_01..03 (.dwg/.pdf/.png), BOM, .wdp, ảnh lắp ráp
├── README.md                         # This operating guide
```

---

## 3. Deploying the domain `https://3dshapes-detection.online` on the Raspberry Pi 5 (one-time setup)

Once the domain **`3dshapes-detection.online`** shows **`Active`** on Cloudflare, do these **3 steps** once. After that, the tunnel starts automatically with the Pi's operating system.

### Step 1: Create the tunnel and route the domain in the Cloudflare dashboard (2 minutes)

1. Open **`https://one.dash.cloudflare.com`** (log in with your Cloudflare account).
   *(If Zero Trust asks you to choose a plan on first visit, pick the **Free $0** plan.)*
2. In the left menu go to **Networks** → **Tunnels** → click **Create a tunnel**.
3. Choose **Cloudflared** → **Next** → name the tunnel `pi5-3dshapes` → **Save tunnel**.
4. On the **Install and run a connector** screen, look at the install command; a long token appears after `service install` (format `eyJhIjoi...`). **Copy that token** (keep it secret; it is used only in Step 2).
5. Click **Next** to the **Public Hostname** tab and fill in:
   * **Subdomain:** *(leave empty)*
   * **Domain:** **`3dshapes-detection.online`**
   * **Service Type:** **`HTTP`**
   * **URL:** **`127.0.0.1:8080`**
   * Click **Save tunnel**.
   *(Optional: add another public hostname with Subdomain `www`, same domain, `HTTP` `127.0.0.1:8080`.)*

### Step 2: Copy the code and install the background tunnel service on the Raspberry Pi 5

1. From PowerShell on the Windows PC (in the `3dshapes_detection` folder), sync the latest code to the Pi:
   ```powershell
   scp -r Raspberry_Pi5_Code/pi_esp32_comm.py Raspberry_Pi5_Code/run_detection.py Raspberry_Pi5_Code/setup_cloudflare_tunnel.sh Raspberry_Pi5_Code/test_pi_esp32_usb.py Raspberry_Pi5_Code/web dvtung@192.168.12.39:~/Desktop/3dshapes_detection/
   ```
2. In an SSH session on the Pi, run the installer with the token from Step 1:
   ```bash
   cd ~/Desktop/3dshapes_detection
   sed -i 's/\r$//' setup_cloudflare_tunnel.sh
   bash setup_cloudflare_tunnel.sh <CLOUDFLARE_TOKEN_HERE>
   ```
   The script disables Wi-Fi power saving on the Pi, installs the arm64 `cloudflared` binary and registers a systemd service that starts at boot.

### Step 3: Daily operation (only ONE SSH window)

1. Open a single SSH session to the Pi and start the main program:
   ```bash
   cd ~/Desktop/3dshapes_detection
   source .venv_ncnn/bin/activate
   python run_detection.py
   ```
2. Open the dashboard from any phone (4G/5G) or computer:
   * **Global (Internet):** **`https://3dshapes-detection.online`**
   * **Local Wi-Fi:** `http://192.168.12.39:8080`

---

## 4. Wiring Diagram & Flashing the ESP32-S3

### ESP32-S3 pinout

| Peripheral | ESP32-S3 pin | Description |
| :--- | :---: | :--- |
| **Sensor 1** (before Cylinder 1) | `GPIO 1` | Active-LOW (`LOW` when blocked), internal pull-up, counted only on HIGH → LOW (beam released ≥ 30 ms) |
| **Sensor 2** (before Cylinder 2) | `GPIO 21` | Active-LOW (`LOW` when blocked), internal pull-up, counted only on HIGH → LOW (beam released ≥ 30 ms) |
| **Sensor 3** (before Cylinder 3) | `GPIO 39` | Active-LOW (`LOW` when blocked), internal pull-up, counted only on HIGH → LOW (beam released ≥ 30 ms) |
| **Solenoid Cylinder 1** (Cube) | `GPIO 40` | HIGH for `500 ms` to push (delay `750 ms` after detection confirmation at Sensor 1) |
| **Solenoid Cylinder 2** (Cylinder) | `GPIO 41` | HIGH for `500 ms` to push (delay `1500 ms` after Sensor 2) |
| **Solenoid Cylinder 3** (Cuboid) | `GPIO 42` | HIGH for `500 ms` to push (delay `1500 ms` after Sensor 3) |
| **START button** | `GPIO 6` | Short to `GND` to start the conveyor |
| **STOP button** | `GPIO 5` | Short to `GND` to stop safely and clear the queue |
| **Motor output** | `GPIO 47` | Plain `HIGH` while the belt runs, `LOW` when stopped — no PWM (one fixed "Standard" speed) |
| **Pi data link** | **USB (OTG) port** | USB data cable from the ESP32-S3 native USB port to a Pi 5 USB port (primary link). The firmware also listens on UART0 `TX GPIO 43` / `RX GPIO 44` at `115200 8N1`, so a UART bridge cable works too |

### Raspberry Pi 5 status LED

| Peripheral | Pi pin | Description |
| :--- | :---: | :--- |
| **Status LED** | `GPIO 26` (physical pin 37) | Lit while the AI camera sees at least one object; off when the frame is empty or AI detection is paused (`LED_HOLD_TIME = 0.3 s` so a single missed frame does not flicker it) |

### Building and flashing the ESP32-S3 firmware
`ESP32_Code/` is a complete ESP-IDF project (ESP-IDF v6.x; pulls `esp_tinyusb` and `cjson` via the Component Manager). From `ESP32_Code/`:
```bash
idf.py set-target esp32s3
idf.py build
idf.py -p COMx flash
```
*(If no ESP32-S3 is attached, the Pi program falls back to `VIRTUAL_ESP32` simulation so you can still test the AI camera and web UI.)*

---

## 5. USB Protocol, WebSocket & REST API Summary

### USB protocol between Raspberry Pi 5 and ESP32-S3
* **Pi 5 → ESP32-S3:**
  * New object: `{"event":"new_object","class_id":"0","id":5}` (`"0"` = Cuboid, `"1"` = Cube, `"2"` = Cylinder; `id` is the sequential object ID)
  * Run / stop conveyor: `{"event":"set_state","running":true | false}`
  * Request status on connect: `{"event":"get_status"}`
  * Reset batch (sent by the web **New batch** button): `{"event":"reset_batch"}` — clears the ESP32 tracked object list and resets all 3 sensor cursors so nothing from the previous batch is still pushed
* **ESP32-S3 → Pi 5:**
  * Command acknowledgement: `ACK:<json>`
  * Push feedback: `xilanh1:y, xilanh2:n, xilanh3:n, class_id:0, id:5`
  * Miss feedback: `xilanh1:n, xilanh2:n, xilanh3:n, class_id:2, id:5, miss:y, miss_cylinder:2`
  * Countdown progress: `{"event":"object_progress","id":5,"class_id":"2","count":1,"sensor":1}`
  * Periodic telemetry: `{"event":"telemetry","mode":"automatic","running":true}` (every 1 s, and immediately on every run/stop change)

### Real-time channels & API on `https://3dshapes-detection.online`
* **Public (view only):**
  * `GET /api/ws` (`wss://3dshapes-detection.online/api/ws`) — main bidirectional **WebSocket** channel (instant state, ping in `ms`, high-speed control commands).
  * `GET /api/events` — fallback **Chunked SSE** stream.
  * `GET /api/status` — current aggregated state snapshot (includes `active_objects`).
  * `GET /snapshots/<file>` — serves object snapshot images from RAM cache / the `snapshots/` folder.
  * `GET /api/auth/me`, `POST /api/login`, `POST /api/logout` — HMAC session management.
* **Authentication required (`401 Unauthorized` when logged out):**
  * `POST /api/conveyor`, `POST /api/detection`, `POST /api/reset`.

---

## 6. Troubleshooting & Tuning

* **`Error 1033` or `502 Bad Gateway` on `https://3dshapes-detection.online`:**
  * `502 Bad Gateway`: the tunnel reaches the Pi but `python run_detection.py` is not running on port `8080`. Start it.
  * `1033 Argo Tunnel error`: the Pi is off or `cloudflared` is not running (`sudo systemctl restart cloudflared`).
* **Check the tunnel service on the Pi:**
  ```bash
  sudo systemctl status cloudflared --no-pager
  ```
* **Tuning cylinder travel delays:**
  * The belt runs at one fixed speed (there is no `m/s` / PWM variable left to recalibrate), so tune `position_delay_1`, `position_delay` and `position_delay_3` at the top of `ESP32_Code/esp32_main.c` once to center each shape under its cylinder.
  * Adjust `CONFIRM_TIME` in `pi_esp32_comm.py` to change the confirmation time (default 0.5 s).
* **Static demo fallback on GitHub Pages:**
  `https://dvtung0611.github.io/3dshapes-detection/` remains available as a browser-only simulation when the Raspberry Pi is off.
