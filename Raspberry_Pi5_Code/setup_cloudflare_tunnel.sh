#!/usr/bin/env bash
# ==============================================================================
# setup_cloudflare_tunnel.sh
# Cài đặt tự động Cloudflare Named Tunnel (chạy ngầm vĩnh viễn cùng hệ điều hành)
# và tối ưu độ trễ Wi-Fi cho tên miền https://3dshapes-detection.online trên Pi 5
# ==============================================================================

set -euo pipefail

DOMAIN_NAME="3dshapes-detection.online"
LOCAL_SERVICE_URL="http://127.0.0.1:8080"
TUNNEL_TOKEN="${1:-}"

echo "=================================================================="
echo " THIẾT LẬP TRẠM RASPBERRY PI 5 -> https://${DOMAIN_NAME}"
echo "=================================================================="

# 1. Tắt chế độ ngủ tiết kiệm điện Wi-Fi (tức thì & vĩnh viễn sau khi reboot)
echo "[1/3] Tối ưu độ trễ Wi-Fi trên Raspberry Pi 5..."
if command -v iw >/dev/null 2>&1; then
    sudo iw dev wlan0 set power_save off 2>/dev/null || true
fi
if [ -d /etc/NetworkManager/conf.d ]; then
    sudo tee /etc/NetworkManager/conf.d/99-wifi-powersave-off.conf >/dev/null <<'EOF'
[connection]
wifi.powersave = 2
EOF
fi
echo "  -> Đã tắt chế độ ngủ Wi-Fi (giảm độ trễ nội bộ xuống tối thiểu)."

# 2. Kiểm tra & cài đặt cloudflared đúng kiến trúc CPU của Pi 5 (arm64)
echo "[2/3] Kiểm tra công cụ cloudflared..."
if ! command -v cloudflared >/dev/null 2>&1; then
    ARCH="$(uname -m)"
    case "$ARCH" in
        aarch64|arm64) DEB_NAME="cloudflared-linux-arm64.deb" ;;
        armv7l|armhf)  DEB_NAME="cloudflared-linux-arm.deb" ;;
        x86_64)        DEB_NAME="cloudflared-linux-amd64.deb" ;;
        *)
            echo "[LỖI] Kiến trúc CPU không hỗ trợ tự động: $ARCH"
            exit 1
            ;;
    esac
    echo "  -> Đang tải ${DEB_NAME}..."
    curl -fsSL "https://github.com/cloudflare/cloudflared/releases/latest/download/${DEB_NAME}" -o /tmp/cloudflared.deb
    sudo dpkg -i /tmp/cloudflared.deb
    rm -f /tmp/cloudflared.deb
fi
echo "  -> Phiên bản: $(cloudflared --version)"

# 3. Cài đặt dịch vụ chạy ngầm vĩnh viễn (systemd) bằng Tunnel Token
echo "[3/3] Cấu hình dịch vụ chạy ngầm Cloudflare Tunnel..."
if [ -z "$TUNNEL_TOKEN" ]; then
    echo ""
    echo "Hãy truyền chuỗi Token của Tunnel từ trang Cloudflare Zero Trust:"
    echo "  Cách chạy: bash setup_cloudflare_tunnel.sh <CHUOI_TOKEN_CUA_BAN>"
    echo ""
    echo "(Xem hướng dẫn chi tiết lấy Token tại Mục 5 trong README.md)"
    exit 0
fi

# Gỡ dịch vụ cũ (nếu có) trước khi cài mới để tránh lỗi trùng dịch vụ
sudo cloudflared service uninstall >/dev/null 2>&1 || true
sudo rm -f /etc/cloudflared/config.yml 2>/dev/null || true

sudo cloudflared service install "$TUNNEL_TOKEN"
sudo systemctl enable cloudflared
sudo systemctl restart cloudflared

echo ""
echo "=================================================================="
echo " HOÀN TẤT! Đường hầm Cloudflare đã chạy ngầm cùng Raspberry Pi 5!"
echo " - Tên miền công khai : https://${DOMAIN_NAME}"
echo " - Đích nội bộ trên Pi: ${LOCAL_SERVICE_URL}"
echo " - Từ nay bạn CHỈ CẦN chạy: python realtime_detectionv2.py"
echo "   (Không cần mở cửa sổ PowerShell thứ 2 nữa!)"
echo "=================================================================="
