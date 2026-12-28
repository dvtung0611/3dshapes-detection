# Tài liệu kỹ thuật — Hệ thống phân loại vật thể 3D

## `Ban_ve_dien/` — Hồ sơ bản vẽ (AutoCAD Electrical)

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

## `Bao_cao/` — Báo cáo đồ án

- `BaoCao_DVT.docx` — bản gốc soạn thảo (đã cập nhật hình, chữ trong sơ đồ, ký hiệu toán)
- `BaoCao_DVT.pdf` — bản xuất để nộp (91 trang A4)
