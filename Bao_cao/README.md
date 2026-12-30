# Hồ sơ đồ án — Hệ thống phân loại vật thể 3D trên băng tải

Thư mục này chứa bộ hồ sơ báo cáo và biểu mẫu để nộp (**6 tệp Word/PDF** đã đồng bộ hoàn toàn):

| Tệp | Nội dung |
|---|---|
| `41.Đinh Văn Tùng.docx` | Bản Word báo cáo ĐATN gốc (gồm 2 trang bìa, phần mở đầu `i–viii`, nội dung 4 chương + kết luận + phụ lục + TLTK `1–90`; toàn bộ hình vẽ 300 DPI không méo tỷ lệ, chữ sơ đồ ≥ 10 pt, Hình 3.8 tăng tương phản in/photo trắng đen, chữ đoạn mã 9,5 pt Consolas, công thức/trích dẫn chuẩn IEEE 1–61 và đối soát 100% mã nguồn thực tế) |
| `41.Đinh Văn Tùng.pdf` | Bản PDF xuất từ Microsoft Word: 100 trang (2 trang bìa không đánh số, 8 trang đầu đánh số i–viii, 90 trang nội dung đánh số 1–90) |
| `Bản theo dõi datn Đinh Văn Tùng.docx` / `.pdf` | Bản theo dõi ĐATN nộp rời (4 trang, đầy đủ thông tin sinh viên, tên đề tài chính thức và bảng Phần I đúng mẫu TLU) |
| `Giao nhiệm vụ Đinh Văn Tùng.docx` / `.pdf` | Phiếu giao nhiệm vụ ĐATN nộp rời (2 trang, bố cục chuẩn 2 trang gọn gàng) |

## Bản vẽ điện

Xem thư mục [`../Ban_ve_dien/`](../Ban_ve_dien/):

| Tệp | Nội dung |
|---|---|
| `Sheet_01_Mach_Cap_Nguon.dwg` / `.pdf` / `.png` | Sơ đồ mạch cấp nguồn (IEC 60617): 24 VDC cho ESP32-S3, xy-lanh và cảm biến |
| `Sheet_02_Mach_DieuKhien_ESP32S3.dwg` / `.pdf` / `.png` | Sơ đồ mạch điều khiển ESP32-S3: 3 opto cảm biến S1–S3, 3 MOSFET lái van xy-lanh, START/STOP, lái băng tải |
| `Sheet_03_SoDo_KhiNen_ISO1219.dwg` / `.pdf` / `.png` | Sơ đồ nguyên lý khí nén theo ISO 1219-1: van 5/2, xy-lanh tác động kép |
| `So_do_lap_rap.jpg` | Ảnh sơ đồ lắp ráp thực tế |
| `BOM_DanhMuc_LinhKien.xlsx` | Danh mục linh kiện (BOM) kèm số lượng và thông số |
| `HeThong_BangTai_PhanLoai_ESP32S3.wdp` | Tệp dự án AutoCAD Electrical liên kết 3 sheet trên |

Bản vẽ đã được đối chiếu với mã nguồn (`ESP32_Code/esp32_main.c`, `Raspberry_Pi5_Code/pi_esp32_comm.py`): số hiệu GPIO của cảm biến, van xy-lanh, START/STOP và động cơ băng tải trùng khớp.

Tệp khóa `*.dwl` / `*.dwl2` do AutoCAD sinh ra khi mở bản vẽ được loại khỏi git (xem `.gitignore`).
