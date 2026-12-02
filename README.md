# Hệ Thống Phân Loại Vật Thể 3D Tự Động (Raspberry Pi 5 + ESP32-S3 + Web Dashboard)

Hệ thống sử dụng **Camera trên Raspberry Pi 5** kết hợp mô hình **YOLO11n-seg (NCNN)** để nhận diện thời gian thực 3 loại khối 3D (**Cuboid**, **Cube**, **Cylinder**), truyền lệnh qua cáp **USB OTG** xuống **ESP32-S3** điều khiển băng tải PWM và 3 xilanh khí nén đẩy vật vào đúng khay hàng, đồng thời cung cấp **Web Dashboard** có **đăng nhập phân quyền** (người ngoài chỉ xem, tài khoản hợp lệ mới được điều khiển chạy/dừng băng tải, bật/dừng nhận diện độc lập, chỉnh tốc độ và đặt lại bộ đếm).

---

## 1. Quy ước hệ thống

### Phân công khay & xilanh cố định
| Mã lớp (`class_id`) | Tên khối 3D | Cảm biến phát hiện | Xilanh đẩy hàng |
| :---: | :--- | :---: | :--- |
| `0` | **Cuboid** *(Hình hộp chữ nhật)* | Cảm biến 1 (`GPIO 1`) | **Xilanh 1** (`GPIO 40`) |
| `1` | **Cube** *(Hình lập phương)* | Cảm biến 2 (`GPIO 21`) | **Xilanh 2** (`GPIO 41`) |
| `2` | **Cylinder** *(Hình trụ)* | Cảm biến 3 (`GPIO 39`) | **Xilanh 3** (`GPIO 42`) |

### 3 mức tốc độ băng tải
| Mức tốc độ | Độ rộng xung PWM | Vận tốc hiển thị (`m/s`)* | Ghi chú |
| :--- | :---: | :---: | :--- |
| **Slow** | `50%` | `0.10 m/s` | Chạy chậm |
| **Medium** | `65%` | `0.13 m/s` | **Mặc định khi khởi động** |
| **Fast** | `80%` | `0.16 m/s` | Chạy nhanh |

> *(\*) Vận tốc `m/s` được tính từ hằng số `MAX_SPEED_AT_100_PWM_MS = 0.20` (tức `0.20 m/s` ở 100% PWM). Xem **Mục 7** bên dưới nếu muốn hiệu chỉnh theo số đo thực tế của băng tải.*

### Phân quyền đăng nhập & các chức năng điều khiển trên Web Dashboard
| Quyền truy cập | Quyền hạn trên giao diện & API |
| :--- | :--- |
| **Người ngoài (Khách — Chưa đăng nhập)** | **Chỉ được xem trực tiếp (`Chế độ xem`)**: theo dõi số lượng `Cuboid / Cube / Cylinder`, vận tốc băng tải (`m/s`), trạng thái băng tải, trạng thái nhận diện AI, đèn `Xilanh 1/2/3` và nhật ký đẩy hàng. Mọi nút điều khiển đều bị khóa trên Web và bị chặn `401 Unauthorized` tại Backend API. |
| **Người dùng có tài khoản (Đã đăng nhập)** | **Được phép sử dụng toàn bộ chức năng điều khiển**:<br>• **Chạy băng tải / Dừng băng tải**: khởi động hoặc dừng an toàn băng tải từ xa.<br>• **Bật nhận diện / Dừng nhận diện**: tạm dừng nhận diện vật thể AI **mà băng tải vẫn chạy bình thường**, hoặc bật nhận diện trở lại.<br>• **Chỉnh tốc độ**: chuyển đổi 3 mức `Slow / Medium / Fast`.<br>• **Đặt lại bộ đếm**: xóa số lượng đã đếm về `0`. |

* **Bảo mật tài khoản (KHÔNG lưu trong mã nguồn Git):**
  * Toàn bộ kho mã nguồn trên GitHub **không chứa sẵn bất kỳ tài khoản hay mật khẩu mặc định nào**.
  * Trên Raspberry Pi 5, tài khoản điều khiển được đọc tự động từ **file local đặt ngay ngoài màn hình Desktop**: `~/Desktop/tai_khoan_web.txt` *(chỉ tồn tại cục bộ trên Pi, không bao giờ đẩy lên Git)*.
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
│   ├── pi_esp32_comm.py           # Giao tiếp USB với ESP32 + Tự động giả lập ESP32 khi test không mạch
│   ├── realtime_detectionv2.py    # Chương trình chính: Camera + YOLO + ESP32 + Web Server
│   ├── test_pi_esp32_usb.py       # Công cụ test nhanh lệnh USB & Web bằng bàn phím
│   └── web/                       # Web Server theo dõi & điều khiển từ xa (Không cần cài thêm thư viện)
│       ├── server.py              # Backend HTTP + Đăng nhập PBKDF2/Token + REST API + SSE + CORS
│       ├── templates/index.html   # Giao diện trang chủ Dashboard + Hộp thoại đăng nhập
│       └── static/
│           ├── css/style.css      # Giao diện Dark SCADA hiện đại, tương thích điện thoại & máy tính
│           └── js/app.js          # Phân quyền Khách/Quản trị, chạy/dừng băng tải, bật/dừng nhận diện & chỉnh tốc độ
└── README.md                      # Tài liệu hướng dẫn vận hành này
```

---

## 3. Chế độ 1: Test tại nhà (Chỉ có Raspberry Pi 5 + Camera + Web, KHÔNG cần ESP32)

Code đã được tích hợp sẵn **Chế độ Giả lập ESP32 tự động (`Virtual ESP32`)**. Bạn **không cần sửa bất kỳ dòng code nào** khi mang về nhà test không có mạch ESP32 hay băng tải:
* Khi không tìm thấy cổng USB của ESP32, Pi tự động chuyển sang `VIRTUAL_ESP32`.
* Khi bạn đưa khối `Cube`, `Cuboid` hoặc `Cylinder` ra trước Camera trên Pi giữ ổn định `0.5s`, Pi sẽ giả lập hành trình băng tải (`0.6s`) rồi tự phát tín hiệu `xilanh1/2/3:y` để nhảy số đếm và sáng đèn xilanh trên Web.
* Khi bạn bấm **Slow / Medium / Fast** trên Web, bộ giả lập sẽ tăng/giảm tốc mượt mà và phản hồi trực tiếp lên đồng hồ `m/s` trên Web.

### Các bước chạy test tại nhà:

**Bước 1: Kết nối vào Raspberry Pi 5** (qua VNC hoặc SSH từ máy tính cùng mạng Wi-Fi):
```bash
ssh dvtung@192.168.12.39
```
*(Nếu địa chỉ IP của Pi thay đổi khi mang về Wi-Fi nhà, dùng lệnh `hostname -I` trên Pi để xem IP mới).*

**Bước 2: Kích hoạt môi trường ảo và chạy chương trình chính:**
```bash
cd ~/Desktop/3dshapes_detection
source .venv_ncnn/bin/activate
python realtime_detectionv2.py
```
* Nếu bạn chạy trên màn hình **VNC / Màn hình rời** của Pi: Cửa sổ camera OpenCV sẽ hiện lên (nhấn phím `q` để thoát).
* Nếu bạn chạy trực tiếp qua **cửa sổ SSH**: Chương trình tự động nhận biết không có màn hình GUI và chạy ở chế độ ngầm tốc độ cao (nhấn `Ctrl + C` để thoát).
* Trên Terminal sẽ in ra dòng:
  ```text
  [WEB] Dashboard đang chạy tại: http://192.168.x.x:8080
  [VIRTUAL ESP32] Không cắm ESP32 -> Tự động bật chế độ Giả lập ESP32 (Test Camera & Web tại nhà).
  ```

**Bước 3: Mở giao diện Web theo dõi & chỉnh tốc độ:**
* Dùng trình duyệt (Chrome, Edge, Safari) trên máy tính hoặc điện thoại cùng mạng Wi-Fi, truy cập:
  ```text
  http://<IP-cua-Pi>:8080
  ```
  *(Ví dụ: `http://192.168.12.39:8080`)*
* Khi chưa đăng nhập, bạn ở **Chế độ xem (Khách)** để quan sát số đếm `Cuboid / Cube / Cylinder` khi đưa vật mẫu vào trước Camera.
* Nhấn nút **Đăng nhập** (nhập tài khoản/mật khẩu đã lưu trong `~/Desktop/tai_khoan_web.txt` trên Pi) để mở khóa các nút **Chạy băng tải / Dừng băng tải**, **Bật nhận diện / Dừng nhận diện** (dừng AI nhưng băng tải vẫn chạy bình thường), **Slow / Medium / Fast** và **Đặt lại bộ đếm**.

> **Mẹo:** Nếu bạn muốn xem thử giao diện Web ngay lập tức mà **không cần bật cả Camera**, chỉ cần chạy:
> ```bash
> cd ~/Desktop/3dshapes_detection
> ./.venv_ncnn/bin/python web/server.py --demo
> ```

---

## 4. Chế độ 2: Chạy hoàn chỉnh toàn hệ thống (Pi 5 + ESP32-S3 + Băng tải + Xilanh)

### Bước 1: Kiểm tra sơ đồ đấu nối chân trên ESP32-S3

| Thiết bị ngoại vi | Chân ESP32-S3 | Mô tả hoạt động |
| :--- | :---: | :--- |
| **Cảm biến 1** (trước Xilanh 1) | `GPIO 1` | Tích cực mức THẤP (`LOW` khi có vật che), có ` internal pull-up` |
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

1. Copy nội dung file `ESP32_Code/esp32_main.c` đè vào file `main/main.c` (hoặc file nguồn chính) trong project **ESP-IDF** của bạn.
   *(Lưu ý: Code mới đã gỡ bỏ hoàn toàn Wi-Fi và MQTT nên không cần file chứng chỉ `emqxsl_ca.crt` nữa).*
2. Cắm cáp nạp vào ESP32-S3, mở **ESP-IDF PowerShell / Terminal** tại thư mục project ESP-IDF và chạy:
   ```bash
   idf.py set-target esp32s3
   idf.py build
   idf.py -p COMx flash
   ```
   *(Thay `COMx` bằng cổng COM của ESP32-S3 trên Windows, ví dụ `COM5`).*

---

### Bước 3: Kết nối ESP32-S3 với Raspberry Pi 5

1. Cấp nguồn cho hệ thống băng tải, cảm biến và van khí nén.
2. Cắm cáp USB từ cổng **USB (Native USB OTG)** trên bo ESP32-S3 sang một cổng USB bất kỳ trên **Raspberry Pi 5**.
3. Kiểm tra nhanh trên Pi xem đã nhận cổng `/dev/ttyACM0` chưa:
   ```bash
   ls /dev/ttyACM*
   ```
   Nếu hiện `/dev/ttyACM0` là kết nối USB đã sẵn sàng!

---

### Bước 4: Khởi chạy chương trình trên Raspberry Pi 5

1. Chạy chương trình nhận diện & Web Server trên Pi:
   ```bash
   cd ~/Desktop/3dshapes_detection
   source .venv_ncnn/bin/activate
   python realtime_detectionv2.py
   ```
   Terminal sẽ báo:
   ```text
   [WEB] Dashboard đang chạy tại: http://192.168.x.x:8080
   [USB] Connected to ESP32 on /dev/ttyACM0
   ```
2. Nhấn **nút START (`GPIO 6`)** trên tủ điện băng tải **hoặc** đăng nhập trên Web Dashboard và nhấn nút **Chạy băng tải**. Băng tải sẽ tăng tốc êm lên mức mặc định **Medium (`65% PWM`)**.

---

### Bước 5: Giám sát & điều khiển từ xa trên Web Dashboard

1. Mở trình duyệt trên điện thoại hoặc máy tính cùng mạng Wi-Fi, vào địa chỉ:
   ```text
   http://<IP-cua-Pi>:8080
   ```
2. **Với người ngoài (chưa đăng nhập):**
   * Xem trực tiếp **số lượng `Cuboid`, `Cube`, `Cylinder` đã được đẩy vào khay**, đồng hồ vận tốc băng tải (`m/s`), trạng thái nhận diện AI, đèn `Xilanh 1, 2, 3` và nhật ký thời gian đẩy hàng.
   * Không thể bấm bất kỳ nút điều khiển nào.
3. **Với người vận hành (sau khi bấm `Đăng nhập` bằng tài khoản/mật khẩu):**
   * **Dừng băng tải / Chạy băng tải:** Dừng khẩn cấp hoặc khởi động lại băng tải ngay từ trình duyệt (đồng bộ 2 chiều với nút cứng `START`/`STOP` trên tủ điện).
   * **Dừng nhận diện / Bật nhận diện:** Tạm ngắt quá trình nhận diện vật thể YOLO trên Pi **trong khi băng tải vẫn chạy bình thường**, và bật lại bất cứ lúc nào.
   * **Chỉnh tốc độ băng tải:** Chuyển đổi tức thì giữa 3 mức **Slow (`0.10 m/s`)**, **Medium (`0.13 m/s`)**, **Fast (`0.16 m/s`)**.
   * **Đặt lại bộ đếm:** Xóa bộ đếm sản lượng về `0` khi bắt đầu mẻ hàng mới.
   * Nhấn **Đăng xuất** sau khi vận hành xong để khóa lại về chế độ chỉ xem.

---

## 5. Triển khai Web lên GitHub Pages & Giám sát từ xa qua Internet

Dự án đã tích hợp sẵn workflow GitHub Actions (`.github/workflows/deploy-pages.yml`) giúp đưa giao diện Web Dashboard lên **GitHub Pages** tự động mỗi khi `git push`.

### Bước 1: Bật GitHub Pages trên kho mã nguồn GitHub (chỉ làm 1 lần đầu)

1. Mở trang cài đặt Pages của repo:
   ```text
   https://github.com/dvtung0611/3dshapes-detection/settings/pages
   ```
2. Tại mục **Build and deployment** $\rightarrow$ ô **Source**, chuyển từ *Deploy from a branch* sang **`GitHub Actions`**.
3. Mở tab **Actions** $\rightarrow$ chọn workflow **"Deploy Web Dashboard to GitHub Pages"** ở cột trái $\rightarrow$ nhấn **Run workflow** $\rightarrow$ **Run workflow** *(từ các lần `git push` sau, trang web sẽ tự động cập nhật)*.
4. Đợi khoảng 20–30 giây để tiến trình hoàn tất, truy cập giao diện Web tại:
   ```text
   https://dvtung0611.github.io/3dshapes-detection/
   ```

### Bước 2: 2 chế độ sử dụng trên GitHub Pages

Vì GitHub Pages là máy chủ tĩnh (chỉ lưu trữ `HTML/CSS/JS`, không chạy trực tiếp file Python `server.py`), giao diện trên GitHub Pages hỗ trợ linh hoạt 2 chế độ:

* **Chế độ A — Xem Demo trực tiếp trên trình duyệt (Mặc định ngay khi mở link):**
  * Tự động kích hoạt nhãn **`Web: Demo (GitHub Pages)`**, mô phỏng thời gian thực vật thể `Cuboid / Cube / Cylinder` đi qua 3 xilanh ở **Chế độ xem (Khách)**.
  * Bấm **Đăng nhập** để mở thử đầy đủ các nút **Dừng băng tải / Chạy băng tải**, **Dừng nhận diện / Bật nhận diện**, **Slow / Medium / Fast** và **Đặt lại bộ đếm** ở chế độ mô phỏng ngay trên trình duyệt mà không cần phần cứng hay mật khẩu thật.
* **Chế độ B — Kết nối điều khiển Raspberry Pi 5 thật từ xa qua Internet (4G / khác mạng Wi-Fi):**
  1. **Cửa sổ SSH 1 — Khởi chạy chương trình chính & Web Server cổng `8080` (CẦN `source .venv_ncnn/bin/activate`):**
     ```bash
     cd ~/Desktop/3dshapes_detection
     source .venv_ncnn/bin/activate
     python realtime_detectionv2.py
     ```
     Đợi hiện dòng `[WEB] Dashboard đang chạy tại: http://192.168.x.x:8080` và **giữ nguyên Cửa sổ SSH 1 đang chạy**.
  2. **Cửa sổ SSH 2 — Mở đường hầm HTTPS công khai (KHÔNG cần `source .venv_ncnn/bin/activate`):**
     Mở thêm 1 cửa sổ Terminal/PowerShell mới, SSH vào Pi (`ssh dvtung@192.168.12.39`) và chọn **1 trong 2 cách** dưới đây:
     * **Cách 1 — Dùng `localhost.run` qua SSH có sẵn (Khuyên dùng: không cần cài thêm phần mềm, không bị lỗi giới hạn `429` của nhà mạng):**
       ```bash
       ssh -T -o StrictHostKeyChecking=accept-new -o ServerAliveInterval=30 -R 80:127.0.0.1:8080 nokey@localhost.run | grep --line-buffered -E "https://[a-z0-9.-]+\.lhr\.life"
       ```
       Sau 2–3 giây, màn hình sẽ in gọn đường dẫn HTTPS dạng `https://xxxx.app.lhr.life`.
     * **Cách 2 — Dùng `cloudflared` (Cloudflare Quick Tunnel):**
       Cài đặt 1 lần đầu (nếu chưa cài):
       ```bash
       curl -L https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-arm64.deb -o cloudflared.deb
       sudo dpkg -i cloudflared.deb
       ```
       Sau đó chạy lệnh tạo tunnel:
       ```bash
       mv ~/.cloudflared/config.yml ~/.cloudflared/config.yml.bak 2>/dev/null
       cloudflared tunnel --url http://127.0.0.1:8080 --protocol http2 --no-autoupdate 2>&1 | tee /tmp/cf.log | grep --line-buffered -E "https://[-a-z0-9]+\.trycloudflare\.com|429|ERR"
       ```
       *(Lưu ý: Nếu nhà mạng dùng chung IP CGNAT khiến Cloudflare báo `quick tunnel provisioning failed with status 429`, hãy chuyển sang dùng **Cách 1 (`localhost.run`)** ở trên là chạy được ngay).*
  3. **Kết nối từ trình duyệt bất kỳ qua 4G / Wi-Fi khác:**
     * **Giữ cả 2 cửa sổ SSH cùng chạy**, mở trang `https://dvtung0611.github.io/3dshapes-detection/`, nhấn nút **"Kết nối Pi thật"** ở góc phải trên cùng, dán đường dẫn HTTPS vừa nhận được (`https://xxxx.app.lhr.life` hoặc `https://xxxx.trycloudflare.com`) vào rồi bấm **OK** *(hoặc mở trực tiếp dạng `https://dvtung0611.github.io/3dshapes-detection/?api=https://xxxx.app.lhr.life`)*.
     * Bấm **Đăng nhập** (bằng tài khoản trong file `~/Desktop/tai_khoan_web.txt` trên Pi) để điều khiển chạy/dừng băng tải, bật/dừng nhận diện AI, đổi tốc độ `Slow / Medium / Fast` và đặt lại bộ đếm trực tiếp qua Internet!
     * *(Muốn quay lại chế độ Demo trên GitHub Pages: bấm **"Đổi Server Pi"** $\rightarrow$ xóa trống ô nhập $\rightarrow$ bấm **OK**).*

> **Lưu ý khi làm việc với Git trên repo này:**
> * Kho GitHub `dvtung0611/3dshapes-detection` sử dụng chuẩn băm **`SHA-256`** (`object-format=sha256`). Khi `git clone` (với Git $\ge$ 2.42), Git sẽ tự động nhận diện chuẩn `sha256`. Nếu khởi tạo thủ công thư mục mới bằng `git init`, cần thêm cờ `git init --object-format=sha256 -b main`.
> * File `.gitignore` đã loại bỏ các thư mục ảnh huấn luyện nặng (`Dataset/`, `YOLO_Dataset/images/`, `Real_Dataset/`, `runs/segment/predict/`) để giữ kho Git gọn nhẹ (~22 MB).

---

## 6. Tóm tắt giao thức USB & REST API

### Giao thức USB giữa Raspberry Pi 5 và ESP32-S3
* **Từ Raspberry Pi 5 gửi xuống ESP32-S3:**
  * Báo phát hiện vật mới: `{"event":"new_object","class_id":"0"}` (`"0"`=Cuboid, `"1"`=Cube, `"2"`=Cylinder)
  * Đổi mức tốc độ băng tải: `{"event":"set_speed","level":"fast","speed":80}` (`slow`=50, `medium`=65, `fast`=80)
  * Chạy / dừng băng tải từ xa: `{"event":"set_state","running":true}` hoặc `{"event":"set_state","running":false}`
* **Từ ESP32-S3 phản hồi lên Raspberry Pi 5:**
  * Xác nhận lệnh nhận được: `ACK:<chuỗi_json>`
  * Xác nhận xilanh vừa đẩy vật vào khay:
    ```text
    xilanh1:y, xilanh2:n, xilanh3:n, class_id:0
    ```
  * Cập nhật tốc độ băng tải định kỳ:
    ```json
    {"event":"telemetry","speed":65.0,"target_speed":65,"mode":"automatic","running":true}
    ```

### Các REST API chính của Web Server (`web/server.py`)
* **Công khai (Ai cũng xem được):**
  * `GET /api/status` — Trạng thái hiện tại (sản lượng, băng tải, trạng thái nhận diện, xilanh, sự kiện).
  * `GET /api/events` — Luồng Server-Sent Events (SSE) cập nhật thời gian thực.
  * `GET /api/auth/me` — Kiểm tra phiên đăng nhập hiện tại.
  * `POST /api/login` — Đăng nhập nhận Bearer Token (`{"username":"...","password":"..."}`).
  * `POST /api/logout` — Đăng xuất và hủy phiên.
* **Yêu cầu xác thực (`Authorization: Bearer <token>`, trả `401` nếu chưa đăng nhập):**
  * `POST /api/conveyor` — Chạy / dừng băng tải (`{"running": false}` hoặc `{"running": true}`).
  * `POST /api/detection` — Dừng / bật nhận diện AI độc lập (`{"enabled": false}` hoặc `{"enabled": true}`).
  * `POST /api/speed` — Đổi mức tốc độ băng tải (`{"level": "slow" | "medium" | "fast"}`).
  * `POST /api/reset` — Đặt lại bộ đếm sản lượng về `0`.

---

## 7. Hiệu chỉnh thông số thực tế & Xử lý lỗi thường gặp

* **Hiệu chỉnh đơn vị `m/s` sát thực tế băng tải:**
  Đo quãng đường vật đi được trên băng tải trong 5 giây ở mức `Medium (65% PWM)` để suy ra vận tốc ở 100% PWM, sau đó sửa hằng số `MAX_SPEED_AT_100_PWM_MS` trong `pi_esp32_comm.py` và `web/server.py`.
* **Hiệu chỉnh thời điểm xilanh đẩy vật:**
  Nếu thay đổi tốc độ băng tải làm xilanh đẩy sớm hoặc muộn hơn tâm vật, chỉnh 2 hằng số `position_delay_1` (cảm biến 1 $\rightarrow$ xilanh 1) và `position_delay` (cảm biến 2, 3 $\rightarrow$ xilanh 2, 3) ở đầu file `ESP32_Code/esp32_main.c`.
* **Không mở được Web từ điện thoại / laptop:**
  Kiểm tra điện thoại/laptop đang bắt **cùng mạng Wi-Fi** với Raspberry Pi 5, và dùng lệnh `hostname -I` trên Pi để lấy đúng địa chỉ IP hiện tại (kèm cổng `:8080`).
* **Cắm ESP32 nhưng Pi vẫn báo `[VIRTUAL ESP32]`:**
  Kiểm tra bạn đã cắm đúng vào cổng ghi chữ **USB / OTG** trên bo ESP32-S3 (không phải cổng `UART/COM` chỉ dùng nạp code) và dây cáp USB có truyền dữ liệu (không phải cáp chỉ sạc).
* **Đồng bộ code mới từ máy tính Windows sang Raspberry Pi 5 qua SSH (`scp`):**
  Tại thư mục gốc `3dshapes_detection` trên PowerShell Windows, chạy lệnh sau rồi nhập mật khẩu của Pi để cập nhật toàn bộ code và giao diện Web mới sang `~/Desktop/3dshapes_detection`:
  ```powershell
  scp -r Raspberry_Pi5_Code/pi_esp32_comm.py Raspberry_Pi5_Code/realtime_detectionv2.py Raspberry_Pi5_Code/test_pi_esp32_usb.py Raspberry_Pi5_Code/web dvtung@192.168.12.39:~/Desktop/3dshapes_detection/
  ```
* **Lỗi `quick tunnel provisioning failed with status 429` hoặc không thấy link khi chạy `cloudflared`:**
  Lỗi `status 429: [10000] Tunnelstore request failed` xảy ra khi dải IP CGNAT dùng chung của nhà mạng (FPT/Viettel/VNPT/4G) bị Cloudflare giới hạn số lượng Quick Tunnel miễn phí. Chuyển sang chạy lệnh `localhost.run` có sẵn qua SSH ở **Mục 5 — Chế độ B (Cách 1)** là lấy được link `https://xxxx.app.lhr.life` ngay lập tức mà không cần đợi.
* **Mở link tunnel (`lhr.life` / `trycloudflare.com`) báo `502 Bad Gateway` hoặc Web báo mất kết nối:**
  Kiểm tra Cửa sổ SSH 1 vẫn đang chạy `realtime_detectionv2.py` (hoặc `web/server.py`) ở cổng `8080`, và đảm bảo bạn đã dán đúng link HTTPS mới nhất vào nút **"Đổi Server Pi"** nếu đường hầm vừa khởi động lại hoặc đổi tên miền.
* **Lỗi `WARNING: REMOTE HOST IDENTIFICATION HAS CHANGED!` khi `ssh` hoặc `scp` vào Pi:**
  Xảy ra khi khóa SSH cũ của IP `192.168.12.39` còn lưu trong `known_hosts`. Xóa khóa cũ trên Windows bằng lệnh:
  ```powershell
  ssh-keygen -R 192.168.12.39
  ```
  Sau đó chạy lại lệnh `ssh` hoặc `scp` và gõ `yes` ở lần kết nối đầu tiên.
