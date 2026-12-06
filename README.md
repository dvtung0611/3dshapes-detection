# Hệ Thống Phân Loại Vật Thể 3D Tự Động (Raspberry Pi 5 + ESP32-S3 + Smart Web Dashboard)

Hệ thống sử dụng **Camera trên Raspberry Pi 5** kết hợp mô hình **YOLO11n-seg (NCNN)** để nhận diện thời gian thực 3 loại khối 3D (**Cuboid**, **Cube**, **Cylinder**), truyền lệnh qua cáp **USB OTG** xuống **ESP32-S3** điều khiển băng tải PWM và 3 xilanh khí nén đưa vật vào đúng khay hàng, đồng thời cung cấp giao diện **Trạm Phân Loại Thông Minh** (lấy cảm hứng từ các ứng dụng **Nhà thông minh & Dự báo thời tiết**) với độ trễ cực thấp qua **WebSocket 2 chiều (`/api/ws`)**, phản hồi thao tác tức thì (`0 ms Optimistic UI`) và **đăng nhập phân quyền** chặt chẽ.

---

## 1. Quy ước hệ thống & Tính năng nổi bật

### Phân công khay & cánh tay xilanh cố định
| Mã lớp (`class_id`) | Tên khối 3D | Cảm biến phát hiện | Cánh tay đẩy hàng |
| :---: | :--- | :---: | :--- |
| `0` | **Hình hộp chữ nhật** *(`Cuboid`)* | Cảm biến 1 (`GPIO 1`) | **Khay số 1 — Xilanh 1** (`GPIO 40`) |
| `1` | **Hình lập phương** *(`Cube`)* | Cảm biến 2 (`GPIO 21`) | **Khay số 2 — Xilanh 2** (`GPIO 41`) |
| `2` | **Hình trụ tròn** *(`Cylinder`)* | Cảm biến 3 (`GPIO 39`) | **Khay số 3 — Xilanh 3** (`GPIO 42`) |

### 3 chế độ nhịp độ băng tải
| Chế độ trên Web | Mức kỹ thuật | Độ rộng xung PWM | Vận tốc hiển thị (`m/s`)* | Ghi chú |
| :--- | :---: | :---: | :---: | :--- |
| **🌿 Êm ái** | `Slow` | `50%` | `0.10 m/s` | Chạy chậm rãi, êm |
| **⚡ Tiêu chuẩn** | `Medium` | `65%` | `0.13 m/s` | **Mặc định khi khởi động** |
| **🚀 Tăng tốc** | `Fast` | `80%` | `0.16 m/s` | Năng suất cao |

> *(\*) Vận tốc `m/s` được tính từ hằng số `MAX_SPEED_AT_100_PWM_MS = 0.20` (tức `0.20 m/s` ở 100% PWM). Xem **Mục 7** bên dưới nếu muốn hiệu chỉnh theo số đo thực tế của băng tải.*

### Tối ưu tốc độ giao tiếp Pi $\leftrightarrow$ Web & Giao diện thân thiện
* **Giao tiếp WebSocket 2 chiều (`/api/ws`) + Optimistic UI (`0 ms`):**
  * Mọi thao tác gạt công tắc **Băng tải chuyền**, **Mắt thần AI** hay đổi tốc độ đều phản hồi trên giao diện **ngay tức thì (`0 ms`)** và truyền thẳng qua kênh WebSocket đang mở sẵn (loại bỏ hoàn toàn bước chờ `OPTIONS` CORS Preflight và độ trễ gom bộ đệm của Reverse Tunnel), kèm đồng hồ đo độ trễ đường truyền `ms` trực tiếp trên thanh trạng thái.
  * Tự động nén `gzip` + bộ nhớ đệm `ETag` giúp tải trang qua đường hầm SSH nhanh gấp ~4 lần; tự động chuyển mượt sang **Chunked SSE (`/api/events`)** nếu mạng di động chặn WebSocket.
* **Góc nhìn Mắt thần AI thời gian thực:**
  * Ngay khoảnh khắc vật thể vừa lọt vào vùng Camera (`scanning`) và được xác nhận sau `0.35s` (`confirmed`), Raspberry Pi đẩy trạng thái tức thì lên Web để hiển thị hình khối đang nhận diện, độ chính xác `%`, tốc độ xử lý `FPS / ms` và số vật phẩm đang di chuyển trên băng trước cả khi tới khay đẩy.
* **Giao diện lấy cảm hứng từ Ứng dụng Thời tiết & Nhà thông minh:**
  * Thẻ khí quyển tổng quan tự động chào theo buổi trong ngày, đổi màu sắc bầu trời dịu nhẹ theo trạng thái vận hành và mô tả tình trạng hệ thống bằng ngôn ngữ tự nhiên, gần gũi.
  * Hỗ trợ chuyển đổi 1 chạm giữa 2 giao diện kính mờ: **☀️ Bầu trời sáng (Daylight Sky)** và **🌙 Đêm cực quang (Aurora Night)**.

### Phân quyền đăng nhập & các công tắc điều khiển
| Quyền truy cập | Quyền hạn trên giao diện & API |
| :--- | :--- |
| **Người ngoài (`Khách xem` — Chưa đăng nhập)** | **Chỉ được xem trực tiếp**: theo dõi góc nhìn Camera AI trực tiếp, số lượng từng khay hàng, đồng hồ vận tốc (`m/s`), trạng thái cánh tay khí nén 1/2/3 và dòng thời gian hoạt động. Khi chạm vào bất kỳ công tắc nào, hệ thống sẽ nhắc đăng nhập và chặn `401 Unauthorized` tại cả REST API lẫn WebSocket. |
| **Người vận hành (Đã đăng nhập)** | **Mở khóa toàn bộ công tắc thông minh**:<br>• **Băng tải chuyền (`Chạy` / `Dừng`)**: gạt công tắc khởi động hoặc dừng băng tải an toàn từ xa.<br>• **Mắt thần AI (`Bật AI` / `Tạm nghỉ`)**: tạm dừng nhận diện AI **mà băng tải vẫn chạy bình thường**, hoặc bật lại bất cứ lúc nào.<br>• **Chế độ vận tốc**: chuyển đổi tức thì 3 mức `Êm ái / Tiêu chuẩn / Tăng tốc`.<br>• **Làm mới mẻ**: đặt lại bộ đếm sản lượng về `0` khi bắt đầu mẻ hàng mới. |

* **Bảo mật tài khoản (KHÔNG lưu trong mã nguồn Git):**
  * Toàn bộ kho mã nguồn trên GitHub **không chứa sẵn bất kỳ tài khoản hay mật khẩu mặc định nào**.
  * Trên Raspberry Pi 5, tài khoản điều khiển được đọc tự động từ **file local ngoài màn hình Desktop**: `~/Desktop/tai_khoan_web.txt` *(chỉ tồn tại cục bộ trên Pi, không bao giờ đẩy lên Git)*.
  * **Cách tạo hoặc đổi tài khoản/mật khẩu trên Raspberry Pi 5** (có hiệu lực tức thì ngay cả khi chương trình đang chạy, không cần khởi động lại):
    ```bash
    cat << 'EOF' > ~/Desktop/tai_khoan_web.txt
    username=<ten_tai_khoan_cua_ban>
    password=<mat_khau_rieng_cua_ban>
    EOF
    chmod 600 ~/Desktop/tai_khoan_web.txt
    ```
  * *(Tùy chọn nâng cao: Nếu muốn cấp nhiều tài khoản riêng cho nhiều kỹ thuật viên, có thể tạo thêm file `Raspberry_Pi5_Code/web/users.json` hoặc `~/Desktop/tai_khoan_web.json` — đều đã được chặn trong `.gitignore`).*

---

## 2. Cấu trúc thư mục

```text
3dshapes_detection/
├── .github/workflows/
│   └── deploy-pages.yml           # Tự động build & deploy giao diện Web lên GitHub Pages
├── ESP32_Code/
│   └── esp32_main.c               # Firmware ESP-IDF cho ESP32-S3 (USB OTG, PWM, 3 cảm biến, 3 xilanh)
├── Raspberry_Pi5_Code/            # Toàn bộ code đặt trên Raspberry Pi 5 (~/Desktop/3dshapes_detection)
│   ├── best_ncnn_model/           # Model YOLO11n-seg đã xuất sang định dạng NCNN
│   ├── pi_esp32_comm.py           # Giao tiếp USB bất đồng bộ + Đẩy sự kiện AI tức thì + Giả lập ESP32
│   ├── realtime_detectionv2.py    # Chương trình chính: Camera Event-driven + YOLO + ESP32 + Web Server
│   ├── test_pi_esp32_usb.py       # Công cụ test nhanh lệnh USB & Web bằng bàn phím
│   └── web/                       # Web Server thời gian thực (Thuần Python chuẩn, không cần cài thư viện ngoài)
│       ├── server.py              # Backend HTTP + WebSocket 2 chiều (/api/ws) + Chunked SSE + Auth + Gzip
│       ├── templates/index.html   # Giao diện Trạm Phân Loại Thông Minh (Smart Home & Weather UI)
│       └── static/
│           ├── css/style.css      # Thiết kế kính mờ Sáng / Đêm cực quang, tương thích điện thoại & máy tính
│           └── js/app.js          # Đồng bộ tức thì 0ms (Optimistic UI + WebSocket + Đo độ trễ ms)
└── README.md                      # Tài liệu hướng dẫn vận hành này
```

---

## 3. Chế độ 1: Test tại nhà (Chỉ có Raspberry Pi 5 + Camera + Web, KHÔNG cần ESP32)

Code đã tích hợp sẵn **Chế độ Giả lập ESP32 tự động (`Virtual ESP32`)**. Bạn **không cần sửa bất kỳ dòng code nào** khi test tại nhà không có mạch ESP32 hay băng tải:
* Khi không tìm thấy cổng USB của ESP32, Pi tự động chuyển sang `VIRTUAL_ESP32`.
* Ngay khi bạn đưa khối `Cube`, `Cuboid` hoặc `Cylinder` ra trước Camera trên Pi, ô **Góc nhìn Camera AI** trên Web sáng lên tức thì (`Đang quét...` $\rightarrow$ xác nhận sau `0.35s`), sau đó mô phỏng hành trình băng tải (`0.55s`) rồi đón vật vào khay và nhảy số đếm.
* Khi bạn gạt công tắc hoặc chọn **Êm ái / Tiêu chuẩn / Tăng tốc**, bộ giả lập phản hồi mượt ngay trên đồng hồ `m/s`.

### Các bước chạy test tại nhà:

**Bước 1: Kết nối vào Raspberry Pi 5** (qua VNC hoặc SSH từ máy tính cùng mạng Wi-Fi):
```bash
ssh dvtung@192.168.12.39
```
*(Nếu địa chỉ IP của Pi thay đổi, dùng lệnh `hostname -I` trên Pi để xem IP mới. Mẹo giúp Wi-Fi của Pi phản hồi cực nhanh không bị trễ nhịp: chạy thêm `sudo iw dev wlan0 set power_save off`).*

**Bước 2: Kích hoạt môi trường ảo và chạy chương trình chính:**
```bash
cd ~/Desktop/3dshapes_detection
source .venv_ncnn/bin/activate
python realtime_detectionv2.py
```
* Nếu chạy trên **VNC / Màn hình rời**: Cửa sổ camera OpenCV hiện lên (nhấn `q` để thoát).
* Nếu chạy qua **SSH**: Chương trình tự động chạy chế độ ngầm tối ưu CPU (nhấn `Ctrl + C` để thoát) và in ra:
  ```text
  [WEB] Dashboard đang chạy tại: http://192.168.x.x:8080
  [VIRTUAL ESP32] Không cắm ESP32 -> Tự động bật chế độ Giả lập ESP32 (Test Camera & Web tại nhà).
  ```

**Bước 3: Mở giao diện Web theo dõi & điều khiển:**
* Dùng trình duyệt trên máy tính hoặc điện thoại **cùng mạng Wi-Fi**, truy cập thẳng địa chỉ nội bộ để có độ trễ thấp nhất (`~10–15 ms`):
  ```text
  http://<IP-cua-Pi>:8080
  ```
  *(Ví dụ: `http://192.168.12.39:8080`)*
* Nhấn nút **Đăng nhập** (nhập tài khoản trong `~/Desktop/tai_khoan_web.txt` trên Pi) để gạt công tắc **Băng tải chuyền**, **Mắt thần AI**, chọn **Êm ái / Tiêu chuẩn / Tăng tốc** và **Làm mới mẻ**.

> **Mẹo:** Nếu muốn xem thử giao diện Web ngay trên Pi hoặc máy tính mà **không cần bật Camera**, chỉ cần chạy:
> ```bash
> cd ~/Desktop/3dshapes_detection
> ./.venv_ncnn/bin/python web/server.py --demo
> ```

---

## 4. Chế độ 2: Chạy hoàn chỉnh toàn hệ thống (Pi 5 + ESP32-S3 + Băng tải + Xilanh)

### Bước 1: Kiểm tra sơ đồ đấu nối chân trên ESP32-S3

| Thiết bị ngoại vi | Chân ESP32-S3 | Mô tả hoạt động |
| :--- | :---: | :--- |
| **Cảm biến 1** (trước Xilanh 1) | `GPIO 1` | Tích cực mức THẤP (`LOW` khi có vật che), có `internal pull-up` |
| **Cảm biến 2** (trước Xilanh 2) | `GPIO 21` | Tích cực mức THẤP (`LOW` khi có vật che), có `internal pull-up` |
| **Cảm biến 3** (trước Xilanh 3) | `GPIO 39` | Tích cực mức THẤP (`LOW` khi có vật che), có `internal pull-up` |
| **Van điện từ Xilanh 1** (Cuboid) | `GPIO 40` | Xuất mức CAO (`HIGH`) trong `1000 ms` để đẩy vật (trễ `2000 ms` sau CB1) |
| **Van điện từ Xilanh 2** (Cube) | `GPIO 41` | Xuất mức CAO (`HIGH`) trong `1000 ms` để đẩy vật (trễ `1800 ms` sau CB2) |
| **Van điện từ Xilanh 3** (Cylinder) | `GPIO 42` | Xuất mức CAO (`HIGH`) trong `1000 ms` để đẩy vật (trễ `1800 ms` sau CB3) |
| **Nút nhấn START** | `GPIO 6` | Nhấn nối `GND` để khởi động băng tải |
| **Nút nhấn STOP** | `GPIO 5` | Nhấn nối `GND` để dừng an toàn băng tải & xoá hàng đợi |
| **Điều xung PWM Động cơ** | `GPIO 47` | Xung MCPWM tần số `20 kHz` điều tốc êm ái |
| **Cổng truyền dữ liệu với Pi** | **Cổng `USB` (OTG)** | Cắm cáp dữ liệu USB từ cổng **USB OTG** của ESP32-S3 sang cổng USB của Pi 5 |

---

### Bước 2: Build và nạp code xuống ESP32-S3

1. Copy nội dung file `ESP32_Code/esp32_main.c` đè vào file `main/main.c` trong project **ESP-IDF** của bạn.
2. Cắm cáp nạp vào ESP32-S3, mở **ESP-IDF PowerShell / Terminal** và chạy:
   ```bash
   idf.py set-target esp32s3
   idf.py build
   idf.py -p COMx flash
   ```
   *(Thay `COMx` bằng cổng COM của ESP32-S3 trên Windows, ví dụ `COM5`).*

---

### Bước 3: Kết nối ESP32-S3 với Raspberry Pi 5 & Khởi chạy

1. Cấp nguồn cho hệ thống băng tải, cảm biến, van khí nén và cắm cáp USB từ cổng **USB (OTG)** trên ESP32-S3 sang cổng USB của **Raspberry Pi 5** (kiểm tra bằng `ls /dev/ttyACM*` thấy `/dev/ttyACM0`).
2. Chạy chương trình chính trên Raspberry Pi 5:
   ```bash
   sudo iw dev wlan0 set power_save off
   cd ~/Desktop/3dshapes_detection
   source .venv_ncnn/bin/activate
   python realtime_detectionv2.py
   ```
   Terminal sẽ báo:
   ```text
   [WEB] Dashboard đang chạy tại: http://192.168.x.x:8080
   [USB] Connected to ESP32 on /dev/ttyACM0
   ```
3. Nhấn **nút START (`GPIO 6`)** trên tủ điện **hoặc** đăng nhập trên Web Dashboard và gạt công tắc **Băng tải chuyền** để bắt đầu vận hành ở mức **Tiêu chuẩn (`65% PWM`)**.

---

## 5. Triển khai Web lên GitHub Pages & Điều khiển từ xa qua Internet

Dự án tích hợp sẵn workflow GitHub Actions (`.github/workflows/deploy-pages.yml`) tự động cập nhật giao diện Web lên **GitHub Pages** mỗi khi `git push` lên nhánh `main` (hoặc khi nhấn **Run workflow** trong tab **Actions**):
* Địa chỉ GitHub Pages: `https://dvtung0611.github.io/3dshapes-detection/`

### 2 chế độ hoạt động trên GitHub Pages

* **Chế độ A — Trải nghiệm Demo trực quan ngay trên trình duyệt (Mặc định khi chưa gắn link Pi):**
  * Hiển thị nhãn **`Chế độ Demo`**, tự động mô phỏng chu trình Camera AI phát hiện vật $\rightarrow$ xác nhận độ tin cậy $\rightarrow$ cánh tay khí nén đón vật vào khay.
  * Nhấn **Đăng nhập** để mở khóa thử toàn bộ công tắc **Băng tải chuyền**, **Mắt thần AI**, **Êm ái / Tiêu chuẩn / Tăng tốc**, đổi giao diện **Sáng / Đêm** và **Làm mới mẻ** ngay trên trình duyệt.

* **Chế độ B — Kết nối điều khiển Raspberry Pi 5 thật từ xa qua Internet (4G / khác mạng Wi-Fi):**
  > **Mẹo chọn đường kết nối nhanh nhất:**
  > * Nếu điện thoại/laptop đang bắt **cùng mạng Wi-Fi** với Pi: hãy mở trực tiếp `http://<IP-cua-Pi>:8080` để đạt độ trễ nội bộ chỉ **`~10–18 ms`**.
  > * Khi điều khiển từ **mạng khác / 4G**, mở 2 cửa sổ SSH vào Pi như sau:

  1. **Cửa sổ SSH 1 — Chạy chương trình chính & Web Server cổng `8080`:**
     ```bash
     sudo iw dev wlan0 set power_save off
     cd ~/Desktop/3dshapes_detection
     source .venv_ncnn/bin/activate
     python realtime_detectionv2.py
     ```
  2. **Cửa sổ SSH 2 — Mở đường hầm HTTPS công khai (chọn 1 trong 2 cách):**
     * **Cách 1 — Dùng `cloudflared` (Ưu tiên nếu mạng không báo lỗi `429`, vì máy chủ Cloudflare đặt gần Việt Nam cho độ trễ chỉ `~35–40 ms`):**
       *(Cài đặt lần đầu nếu chưa có: `curl -L https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-arm64.deb -o cloudflared.deb && sudo dpkg -i cloudflared.deb`)*
       ```bash
       mv ~/.cloudflared/config.yml ~/.cloudflared/config.yml.bak 2>/dev/null
       cloudflared tunnel --url http://127.0.0.1:8080 --protocol http2 --no-autoupdate 2>&1 | tee /tmp/cf.log | grep --line-buffered -E "https://[-a-z0-9]+\.trycloudflare\.com|429|ERR"
       ```
     * **Cách 2 — Dùng `localhost.run` qua SSH có sẵn (Luôn chạy được ngay không cần cài đặt, không lo lỗi `429`; có thêm cờ `-o IPQoS=lowdelay` để tối ưu độ phản hồi Wi-Fi):**
       ```bash
       ssh -T -o IPQoS=lowdelay -o StrictHostKeyChecking=accept-new -o ServerAliveInterval=20 -R 80:127.0.0.1:8080 nokey@localhost.run | grep --line-buffered -E "https://[a-z0-9.-]+\.lhr\.life"
       ```
  3. **Ghép nối trên giao diện Web:**
     * Mở `https://dvtung0611.github.io/3dshapes-detection/` (hoặc mở thẳng đường dẫn `https://xxxx.trycloudflare.com` / `https://xxxx.app.lhr.life` vừa nhận được!).
     * Nếu mở từ GitHub Pages: nhấn nút **"Kết nối Pi thật"** trên thanh đầu trang $\rightarrow$ dán đường dẫn HTTPS vừa nhận được vào hộp thoại $\rightarrow$ nhấn **"Kết nối ngay"**. Hệ thống sẽ tự động thiết lập kênh **WebSocket 2 chiều** và hiển thị độ trễ `ms` trực tiếp!
     * *(Muốn quay về chế độ mô phỏng trên GitHub Pages: nhấn **"Đổi trạm Pi"** $\rightarrow$ nhấn **"Chạy Demo mô phỏng"**).*

> **Lưu ý khi làm việc với Git trên repo này:**
> * Kho GitHub `dvtung0611/3dshapes-detection` sử dụng chuẩn băm **`SHA-256`** (`object-format=sha256`). Khi `git clone` (với Git $\ge$ 2.42), Git sẽ tự động nhận diện chuẩn `sha256`. Nếu khởi tạo thủ công thư mục mới bằng `git init`, cần thêm cờ `git init --object-format=sha256 -b main`.

---

## 6. Tóm tắt giao thức USB, WebSocket & REST API

### Giao thức USB giữa Raspberry Pi 5 và ESP32-S3
* **Từ Raspberry Pi 5 gửi xuống ESP32-S3:**
  * Báo phát hiện vật mới: `{"event":"new_object","class_id":"0"}` (`"0"`=Cuboid, `"1"`=Cube, `"2"`=Cylinder)
  * Đổi mức tốc độ băng tải: `{"event":"set_speed","level":"fast","speed":80}` (`slow`=50, `medium`=65, `fast`=80)
  * Chạy / dừng băng tải từ xa: `{"event":"set_state","running":true}` hoặc `{"event":"set_state","running":false}`
* **Từ ESP32-S3 phản hồi lên Raspberry Pi 5:**
  * Xác nhận lệnh nhận được: `ACK:<chuỗi_json>`
  * Xác nhận xilanh vừa đẩy vật vào khay: `xilanh1:y, xilanh2:n, xilanh3:n, class_id:0`
  * Cập nhật tốc độ băng tải định kỳ: `{"event":"telemetry","speed":65.0,"target_speed":65,"mode":"automatic","running":true}`

### Các kênh thời gian thực & REST API của Web Server (`web/server.py`)
* **Thời gian thực & Công khai (Ai cũng xem được):**
  * `GET /api/ws` — Kênh **WebSocket 2 chiều** độ trễ cực thấp (nhận trạng thái tức thì, đo ping `ms`, gửi lệnh điều khiển có kiểm tra token mà không tốn bắt tay HTTP/CORS).
  * `GET /api/events` — Luồng **Chunked Server-Sent Events (SSE)** chống gom bộ đệm qua Reverse Tunnel.
  * `GET /api/status` — Trạng thái tổng hợp hiện tại (sản lượng, góc nhìn Camera AI trực tiếp, băng tải, xilanh, dòng thời gian).
  * `GET /api/auth/me` — Kiểm tra phiên đăng nhập hiện tại.
  * `POST /api/login` / `POST /api/logout` — Đăng nhập & đăng xuất phiên điều khiển.
* **Yêu cầu xác thực (trả `401 Unauthorized` nếu chưa đăng nhập):**
  * `POST /api/conveyor` — Chạy / dừng băng tải (`{"running": true | false}`).
  * `POST /api/detection` — Bật / tạm nghỉ nhận diện AI độc lập (`{"enabled": true | false}`).
  * `POST /api/speed` — Đổi chế độ tốc độ băng tải (`{"level": "slow" | "medium" | "fast"}`).
  * `POST /api/reset` — Làm mới bộ đếm sản lượng về `0`.

---

## 7. Hiệu chỉnh thông số thực tế & Xử lý lỗi thường gặp

* **Đồng bộ code mới từ máy tính Windows sang Raspberry Pi 5 qua SSH (`scp`):**
  Tại thư mục gốc `3dshapes_detection` trên PowerShell Windows, chạy lệnh sau rồi nhập mật khẩu của Pi:
  ```powershell
  scp -r Raspberry_Pi5_Code/pi_esp32_comm.py Raspberry_Pi5_Code/realtime_detectionv2.py Raspberry_Pi5_Code/test_pi_esp32_usb.py Raspberry_Pi5_Code/web dvtung@192.168.12.39:~/Desktop/3dshapes_detection/
  ```
* **Tối ưu phản hồi Wi-Fi trên Raspberry Pi 5:**
  Mặc định chip Wi-Fi của Pi bật chế độ tiết kiệm điện khiến gói tin nội bộ đôi khi trễ thêm 50–100 ms. Tắt bằng lệnh:
  ```bash
  sudo iw dev wlan0 set power_save off
  ```
* **Hiệu chỉnh đơn vị `m/s` sát thực tế băng tải:**
  Đo quãng đường vật đi được trên băng tải trong 5 giây ở mức `Medium (65% PWM)` để suy ra vận tốc ở 100% PWM, sau đó sửa hằng số `MAX_SPEED_AT_100_PWM_MS` trong `pi_esp32_comm.py` và `web/server.py`.
* **Hiệu chỉnh thời điểm xilanh đẩy vật:**
  Chỉnh 2 hằng số `position_delay_1` (cảm biến 1 $\rightarrow$ xilanh 1) và `position_delay` (cảm biến 2, 3 $\rightarrow$ xilanh 2, 3) ở đầu file `ESP32_Code/esp32_main.c`.
* **Lỗi `WARNING: REMOTE HOST IDENTIFICATION HAS CHANGED!` khi `ssh` hoặc `scp` vào Pi:**
  Xóa khóa SSH cũ trên Windows bằng lệnh `ssh-keygen -R 192.168.12.39` rồi kết nối lại.
