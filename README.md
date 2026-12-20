# Hệ Thống Phân Loại Vật Thể 3D Tự Động — `3dshapes-detection.online`

Hệ thống sử dụng **Camera trên Raspberry Pi 5** kết hợp mô hình **YOLO11n-seg (NCNN)** để nhận diện thời gian thực 3 loại khối 3D (**Cuboid**, **Cube**, **Cylinder**), truyền lệnh qua cáp **USB OTG** xuống **ESP32-S3** điều khiển băng tải PWM và 3 xilanh khí nén đưa vật vào đúng khay hàng, đồng thời vận hành **Web Server tất-cả-trong-một ngay trên Raspberry Pi 5** qua tên miền chính thức **`https://3dshapes-detection.online`** (Cloudflare Tunnel + WebSocket 2 chiều độ trễ cực thấp + Phân quyền bảo mật).

---

## 1. Quy ước hệ thống & Tính năng nổi bật

### Phân công khay & cánh tay xilanh cố định
| Mã lớp (`class_id`) | Tên khối 3D | Cảm biến phát hiện | Cánh tay đẩy hàng |
| :---: | :--- | :---: | :--- |
| `0` | **Hình hộp chữ nhật** *(`Cuboid`)* | Cảm biến 1 (`GPIO 1`) | **Khay số 1 — Xilanh 1** (`GPIO 40`) |
| `1` | **Hình lập phương** *(`Cube`)* | Cảm biến 3 (`GPIO 39`) | **Khay số 3 — Xilanh 3** (`GPIO 42`) |
| `2` | **Hình trụ tròn** *(`Cylinder`)* | Cảm biến 2 (`GPIO 21`) | **Khay số 2 — Xilanh 2** (`GPIO 41`) |

### 3 chế độ nhịp độ băng tải
| Chế độ trên Web | Mức kỹ thuật | Độ rộng xung PWM | Vận tốc hiển thị (`m/s`)* | Ghi chú |
| :--- | :---: | :---: | :---: | :--- |
| **🌿 Êm ái** | `Slow` | `50%` | `0.10 m/s` | Chạy chậm rãi, êm |
| **⚡ Tiêu chuẩn** | `Medium` | `65%` | `0.13 m/s` | **Mặc định khi khởi động** |
| **🚀 Tăng tốc** | `Fast` | `80%` | `0.16 m/s` | Năng suất cao |

> *(\*) Vận tốc `m/s` được tính từ hằng số `MAX_SPEED_AT_100_PWM_MS = 0.20` (tức `0.20 m/s` ở 100% PWM). Xem **Mục 6** bên dưới nếu muốn hiệu chỉnh theo số đo thực tế của băng tải.*

### Kiến trúc All-in-One trên Raspberry Pi 5 (`https://3dshapes-detection.online`)
* **Một máy chủ duy nhất — Không cần VPS, không cần mở 2 cửa sổ SSH:**
  * Toàn bộ giao diện Frontend và Backend (`web/server.py`) chạy trực tiếp trên **Raspberry Pi 5** và được nối thẳng ra tên miền **`https://3dshapes-detection.online`** qua dịch vụ chạy ngầm **Cloudflare Named Tunnel** (trạm trung chuyển sát Việt Nam, ping thực tế chỉ **`~35 – 50 ms`**, có sẵn HTTPS và chống DDoS).
* **WebSocket 2 chiều (`/api/ws`) + Phản hồi tức thì (`0 ms Optimistic UI`):**
  * Vì cả Web và API cùng nằm trên `https://3dshapes-detection.online` (**Same-Origin**), trình duyệt **không bao giờ tốn bước chờ `OPTIONS` CORS Preflight**, mọi thao tác gạt công tắc đi thẳng qua kết nối `wss://3dshapes-detection.online/api/ws` trong **1 gói tin duy nhất**.
* **Góc nhìn Mắt thần AI độc lập 100% với Băng tải & Cắm nóng USB ESP32 (`Hot-plug`):**
  * **Băng tải và Camera AI hoạt động hoàn toàn độc lập:** Khi bạn **dừng băng tải**, Camera AI vẫn tiếp tục nhận diện trực tiếp mọi khối 3D đưa vào dưới ống kính và hiển thị ngay lên Web (mà không kích hoạt nhầm xilanh); nếu vật vẫn nằm dưới Camera khi bạn bấm **Chạy băng tải**, lệnh đẩy sẽ tự động gửi xuống ESP32. Ngược lại, khi **tạm nghỉ AI**, băng tải vẫn chạy tự do bình thường.
  * **Tự động chụp & quản lý kho ảnh Snapshot vật thể (`snapshots/` — Tối đa `10.000` ảnh):**
    * Mỗi khi Camera AI xác nhận 1 vật thể 3D, hệ thống tự động chụp ngay 1 bức ảnh có khung nhận diện & nhãn độ tin cậy, lưu vào thư mục riêng `snapshots/` trên Raspberry Pi 5 và đẩy tức thì lên Web ứng với đúng loại vật thể (**Cuboid**, **Cube**, **Cylinder**), khung **Góc nhìn Camera AI** và **Dòng thời gian** (chạm vào ảnh để phóng to).
    * Tự động duy trì tối đa **`10.000` bức ảnh** theo cơ chế hàng đợi **FIFO**: khi vượt quá `10.000` ảnh, hệ thống tự động xóa các bức ảnh cũ nhất trước.
    * Khi người vận hành bấm **Làm mới mẻ**, toàn bộ thư mục `snapshots/` trên Pi cũng được xóa sạch hoàn toàn về `0` cùng với bộ đếm sản lượng.
  * **Tự động cắm nóng & kết nối lại ESP32-S3 (`USB Hot-plug`):** Ưu tiên nhận diện đúng cổng Native USB OTG (`VID 0x303A`); nếu bật Pi trước rồi mới cắm cáp USB ESP32-S3 sau (hoặc cáp bị lỏng rồi cắm lại), Pi tự động chuyển từ giả lập sang điều khiển phần cứng thật tức thì mà không cần khởi động lại chương trình.
  * Giao diện kính mờ hiện đại lấy cảm hứng từ **Ứng dụng Thời tiết & Nhà thông minh**, hỗ trợ chuyển đổi **☀️ Bầu trời sáng** / **🌙 Đêm cực quang**.

### Phân quyền đăng nhập & bảo mật
| Quyền truy cập | Quyền hạn trên giao diện & API |
| :--- | :--- |
| **Người ngoài (`Khách xem` — Chưa đăng nhập)** | **Chỉ được xem trực tiếp**: theo dõi góc nhìn Camera AI trực tiếp, sản lượng 3 khay, đồng hồ vận tốc (`m/s`), trạng thái cánh tay khí nén 1/2/3 và dòng thời gian. Mọi lệnh điều khiển bị chặn `401 Unauthorized` tại cả REST API lẫn WebSocket. |
| **Người vận hành (Đã đăng nhập)** | **Toàn quyền điều khiển độc lập**:<br>• **Băng tải chuyền (`Chạy` / `Dừng`)**: khởi động hoặc dừng băng tải an toàn từ xa *(khi dừng băng tải, Camera AI vẫn tiếp tục nhận diện trực tiếp bình thường)*.<br>• **Mắt thần AI (`Bật AI` / `Tạm nghỉ`)**: tạm dừng nhận diện AI *mà băng tải vẫn chạy bình thường*, hoặc bật lại.<br>• **Chế độ vận tốc**: chuyển đổi tức thì 3 mức `Êm ái / Tiêu chuẩn / Tăng tốc`.<br>• **Làm mới mẻ**: đặt lại bộ đếm sản lượng về `0` và xóa sạch toàn bộ ảnh trong thư mục `snapshots/` trên Pi. |

* **Bảo mật tài khoản (KHÔNG lưu trong Git — Token chữ ký HMAC bền vững):**
  * Tài khoản điều khiển chỉ lưu cục bộ ngoài màn hình Desktop của Pi tại `~/Desktop/tai_khoan_web.txt`:
    ```bash
    cat << 'EOF' > ~/Desktop/tai_khoan_web.txt
    username=<ten_tai_khoan_cua_ban>
    password=<mat_khau_rieng_cua_ban>
    EOF
    chmod 600 ~/Desktop/tai_khoan_web.txt
    ```
  * Phiên đăng nhập dùng chữ ký **HMAC-SHA256** nên **giữ nguyên trạng thái đăng nhập suốt 12 giờ** ngay cả khi bạn F5 tải lại trang hoặc khởi động lại `realtime_detectionv2.py` trên Pi, và lập tức vô hiệu hóa nếu bạn đổi mật khẩu trong file hoặc nhấn **Đăng xuất**.

---

## 2. Cấu trúc thư mục

```text
3dshapes_detection/
├── .github/workflows/
│   └── deploy-pages.yml              # Build bản xem thử Demo tĩnh trên GitHub Pages (dự phòng)
├── ESP32_Code/
│   └── esp32_main.c                  # Firmware ESP-IDF cho ESP32-S3 (USB OTG, PWM, 3 cảm biến, 3 xilanh)
├── Raspberry_Pi5_Code/               # Toàn bộ code đặt trên Raspberry Pi 5 (~/Desktop/3dshapes_detection)
│   ├── best_ncnn_model/              # Model YOLO11n-seg đã xuất sang định dạng NCNN
│   ├── snapshots/                    # Thư mục riêng tự động tạo lưu tối đa 10.000 ảnh snapshot vật thể
│   ├── pi_esp32_comm.py              # Giao tiếp USB bất đồng bộ + Đẩy sự kiện AI & Snapshot tức thì
│   ├── realtime_detectionv2.py       # Chương trình chính: Camera + YOLO + ESP32 + Web Server cổng 8080
│   ├── setup_cloudflare_tunnel.sh    # Script cài tự động Cloudflare Tunnel chạy ngầm cho tên miền riêng
│   ├── test_pi_esp32_usb.py          # Công cụ test nhanh lệnh USB & Web bằng bàn phím
│   └── web/                          # Web Server thời gian thực (Thuần Python chuẩn)
│       ├── server.py                 # Backend HTTP + WebSocket (/api/ws) + Chunked SSE + Cloudflare IP/Cache
│       ├── templates/index.html      # Giao diện Trạm Phân Loại Thông Minh (3dshapes-detection.online)
│       └── static/
│           ├── css/style.css         # Thiết kế kính mờ Sáng / Đêm cực quang, tương thích điện thoại & máy tính
│           └── js/app.js             # Đồng bộ Same-Origin tức thì 0ms (Optimistic UI + WebSocket)
└── README.md                         # Tài liệu hướng dẫn vận hành này
```

---

## 3. Triển khai chính thức tên miền `https://3dshapes-detection.online` trên Raspberry Pi 5 (Chỉ cài 1 lần đầu!)

Sau khi tên miền **`3dshapes-detection.online`** đã báo trạng thái **`Active`** trên Cloudflare, bạn chỉ cần làm **3 bước duy nhất** dưới đây (1 lần đầu tiên). Từ đó về sau, đường hầm sẽ tự động chạy ngầm cùng hệ điều hành của Pi!

### Bước 1: Tạo Tunnel và trỏ tên miền trên trang quản trị Cloudflare (2 phút)

1. Mở trang **`https://one.dash.cloudflare.com`** (đăng nhập bằng tài khoản Cloudflare của bạn).
   *(Nếu lần đầu vào Zero Trust và Cloudflare hỏi chọn gói, chọn gói **Free $0**).*
2. Ở menu cột trái, vào mục **Networks** $\rightarrow$ **Tunnels** $\rightarrow$ nhấn nút **Create a tunnel**.
3. Chọn loại **Cloudflared** $\rightarrow$ nhấn **Next** $\rightarrow$ đặt tên tunnel là `pi5-3dshapes` $\rightarrow$ nhấn **Save tunnel**.
4. Tại màn hình **Install and run a connector**, nhìn xuống khung lệnh cài đặt, bạn sẽ thấy một chuỗi Token dài nằm sau chữ `service install` (dạng `eyJhIjoi...`). **Copy riêng chuỗi Token dài đó** *(giữ bí mật, chỉ dùng ở Bước 2 bên dưới)*.
5. Bấm **Next** sang tab **Public Hostname** (hoặc **Route Tunnel**), điền như sau để gắn tên miền chính thức vào cổng `8080` của Pi:
   * **Subdomain:** *(để trống)*
   * **Domain:** chọn **`3dshapes-detection.online`**
   * **Service Type:** chọn **`HTTP`**
   * **URL:** gõ **`127.0.0.1:8080`**
   * Nhấn **Save tunnel**!
   *(Tùy chọn: Bạn có thể bấm **Add a public hostname** thêm 1 dòng nữa với Subdomain là `www`, Domain `3dshapes-detection.online` $\rightarrow$ `HTTP` `127.0.0.1:8080` để ai gõ có `www` cũng vào được).*

---

### Bước 2: Chép code mới & Cài dịch vụ Tunnel chạy ngầm vĩnh viễn trên Raspberry Pi 5

1. Từ cửa sổ PowerShell trên máy tính Windows (tại thư mục `3dshapes_detection`), đồng bộ bộ code mới nhất sang Raspberry Pi 5:
   ```powershell
   scp -r Raspberry_Pi5_Code/pi_esp32_comm.py Raspberry_Pi5_Code/realtime_detectionv2.py Raspberry_Pi5_Code/setup_cloudflare_tunnel.sh Raspberry_Pi5_Code/test_pi_esp32_usb.py Raspberry_Pi5_Code/web dvtung@192.168.12.39:~/Desktop/3dshapes_detection/
   ```
2. Qua cửa sổ **SSH vào Raspberry Pi 5**, chạy script cài đặt tự động kèm chuỗi Token vừa copy ở Bước 1:
   ```bash
   cd ~/Desktop/3dshapes_detection
   sed -i 's/\r$//' setup_cloudflare_tunnel.sh
   bash setup_cloudflare_tunnel.sh <DAN_CHUOI_TOKEN_CLOUDFLARE_VAO_DAY>
   ```
   Script sẽ tự động tắt chế độ ngủ Wi-Fi của Pi, cài `cloudflared` chuẩn `arm64` và đăng ký dịch vụ chạy ngầm tự khởi động mỗi khi bật nguồn Pi!

---

### Bước 3: Vận hành hằng ngày (Chỉ cần ĐÚNG 1 cửa sổ SSH!)

Từ bây giờ trở đi, mỗi lần vận hành hệ thống bạn **không bao giờ phải mở cửa sổ PowerShell thứ 2 nữa**:

1. Chỉ cần mở **1 cửa sổ SSH duy nhất** vào Pi và chạy chương trình nhận diện chính:
   ```bash
   cd ~/Desktop/3dshapes_detection
   source .venv_ncnn/bin/activate
   python realtime_detectionv2.py
   ```
2. Mở trình duyệt trên bất kỳ điện thoại (4G/5G) hay máy tính nào ở bất cứ đâu và truy cập thẳng:
   * **Qua Internet toàn cầu:** **`https://3dshapes-detection.online`**
   * **Hoặc nội bộ cùng Wi-Fi:** `http://192.168.12.39:8080`

---

## 4. Sơ đồ đấu nối & Nạp code ESP32-S3

### Bảng chân kết nối trên ESP32-S3

| Thiết bị ngoại vi | Chân ESP32-S3 | Mô tả hoạt động |
| :--- | :---: | :--- |
| **Cảm biến 1** (trước Xilanh 1) | `GPIO 1` | Tích cực mức THẤP (`LOW` khi có vật che), có `internal pull-up` |
| **Cảm biến 2** (trước Xilanh 2) | `GPIO 21` | Tích cực mức THẤP (`LOW` khi có vật che), có `internal pull-up` |
| **Cảm biến 3** (trước Xilanh 3) | `GPIO 39` | Tích cực mức THẤP (`LOW` khi có vật che), có `internal pull-up` |
| **Van điện từ Xilanh 1** (Cuboid) | `GPIO 40` | Xuất mức CAO (`HIGH`) trong `1000 ms` để đẩy vật (trễ `2000 ms` sau CB1) |
| **Van điện từ Xilanh 2** (Cylinder) | `GPIO 41` | Xuất mức CAO (`HIGH`) trong `1000 ms` để đẩy vật (trễ `1800 ms` sau CB2) |
| **Van điện từ Xilanh 3** (Cube) | `GPIO 42` | Xuất mức CAO (`HIGH`) trong `1000 ms` để đẩy vật (trễ `1000 ms` sau CB3) |
| **Nút nhấn START** | `GPIO 6` | Nhấn nối `GND` để khởi động băng tải |
| **Nút nhấn STOP** | `GPIO 5` | Nhấn nối `GND` để dừng an toàn băng tải & xoá hàng đợi |
| **Điều xung PWM Động cơ** | `GPIO 47` | Xung MCPWM tần số `20 kHz` điều tốc êm ái |
| **Cổng truyền dữ liệu với Pi** | **Cổng `USB` (OTG)** | Cắm cáp dữ liệu USB từ cổng **USB OTG** của ESP32-S3 sang cổng USB của Pi 5 |

### Build và nạp firmware ESP32-S3
Thư mục `ESP32_Code/` là project ESP-IDF hoàn chỉnh (ESP-IDF v6.x, tự tải `esp_tinyusb` và `cjson` qua Component Manager). Từ thư mục `ESP32_Code/`, chạy:
```bash
idf.py set-target esp32s3
idf.py build
idf.py -p COMx flash
```
*(Nếu không cắm ESP32-S3, chương trình trên Pi sẽ tự động bật chế độ giả lập `VIRTUAL_ESP32` để bạn vẫn test được toàn bộ Camera AI và giao diện Web tại nhà).*

---

## 5. Tóm tắt giao thức USB, WebSocket & REST API

### Giao thức USB giữa Raspberry Pi 5 và ESP32-S3
* **Pi 5 $\rightarrow$ ESP32-S3:**
  * Phát hiện vật mới: `{"event":"new_object","class_id":"0"}` (`"0"`=Cuboid, `"1"`=Cube, `"2"`=Cylinder)
  * Đổi tốc độ băng tải: `{"event":"set_speed","level":"fast","speed":80}` (`slow`=50, `medium`=65, `fast`=80)
  * Chạy / dừng băng tải: `{"event":"set_state","running":true | false}`
  * Đồng bộ trạng thái tức thì khi kết nối USB: `{"event":"get_status"}`
* **ESP32-S3 $\rightarrow$ Pi 5:**
  * Xác nhận lệnh: `ACK:<chuỗi_json>`
  * Phản hồi xilanh đẩy vật: `xilanh1:y, xilanh2:n, xilanh3:n, class_id:0`
  * Bản tin tốc độ định kỳ: `{"event":"telemetry","speed":65.0,"target_speed":65,"mode":"automatic","running":true}`

### Các kênh thời gian thực & API trên `https://3dshapes-detection.online`
* **Công khai (Xem trực tiếp):**
  * `GET /api/ws` (`wss://3dshapes-detection.online/api/ws`) — Kênh **WebSocket 2 chiều** chính (cập nhật trạng thái tức thì, đo ping `ms` và nhận lệnh điều khiển tốc độ cao).
  * `GET /api/events` — Luồng **Chunked SSE** dự phòng.
  * `GET /api/status` — Ảnh chụp trạng thái tổng hợp hiện tại.
  * `GET /snapshots/<ten_anh>` — Phục vụ trực tiếp ảnh chụp vật thể từ bộ đệm RAM / thư mục `snapshots/`.
  * `GET /api/auth/me`, `POST /api/login`, `POST /api/logout` — Quản lý phiên đăng nhập HMAC.
* **Yêu cầu xác thực (`401 Unauthorized` nếu chưa đăng nhập):**
  * `POST /api/conveyor`, `POST /api/detection`, `POST /api/speed`, `POST /api/reset`.

---

## 6. Xử lý lỗi thường gặp & Tùy chọn nâng cao

* **Mở `https://3dshapes-detection.online` báo lỗi `Error 1033` hoặc `502 Bad Gateway`:**
  * Lỗi `502 Bad Gateway`: Đường hầm Cloudflare đã thông tới Pi, nhưng bạn **chưa bật `python realtime_detectionv2.py`** (hoặc `python web/server.py --demo`) ở cổng `8080` trên Pi. Chỉ cần chạy chương trình lên là vào được ngay!
  * Lỗi `1033 Argo Tunnel error`: Pi đang tắt nguồn hoặc dịch vụ `cloudflared` chưa bật (`sudo systemctl restart cloudflared`).
* **Kiểm tra trạng thái đường hầm chạy ngầm trên Pi:**
  ```bash
  sudo systemctl status cloudflared --no-pager
  ```
* **Hiệu chỉnh đơn vị `m/s` hoặc thời gian trễ xilanh:**
  * Sửa `MAX_SPEED_AT_100_PWM_MS` trong `pi_esp32_comm.py` và `web/server.py` để khớp vận tốc thực của băng tải.
  * Sửa `position_delay_1`, `position_delay` và `position_delay_3` (riêng xilanh 3 / Cube) ở đầu file `ESP32_Code/esp32_main.c` để căn chỉnh đúng tâm vật khi đẩy.
* **Bản Demo dự phòng trên GitHub Pages:**
  Trang `https://dvtung0611.github.io/3dshapes-detection/` vẫn được giữ làm bản mô phỏng tĩnh trên trình duyệt khi bạn tắt nguồn Raspberry Pi.
