// app.js - Frontend thời gian thực cho Hệ Thống Phân Loại Vật Thể 3D
// Hỗ trợ đăng nhập phân quyền (Khách chỉ xem / Quản trị điều khiển),
// dừng/chạy băng tải, dừng/bật nhận diện độc lập, chạy trực tiếp trên Pi 5 & GitHub Pages.

(function () {
    "use strict";

    const GAUGE_ARC_LENGTH = 298.45;
    const SHAPES = ["Cube", "Cuboid", "Cylinder"];
    const LEVEL_LABELS = {
        slow: "Slow",
        medium: "Medium",
        fast: "Fast",
    };
    const DEMO_SPEED_PRESETS = {
        slow: 50,
        medium: 65,
        fast: 80,
    };
    const DEMO_MAX_SPEED_MS = 0.20;
    const STORAGE_API_KEY = "pi_dashboard_api_base";
    const STORAGE_TOKEN_KEY = "pi_dashboard_auth_token";
    const STORAGE_DEMO_USER_KEY = "pi_dashboard_demo_user";
    const SUPPORTS_CSS_PW_MASK =
        typeof window.CSS !== "undefined" &&
        typeof window.CSS.supports === "function" &&
        (window.CSS.supports("-webkit-text-security", "disc") ||
            window.CSS.supports("text-security", "disc"));

    function normalizeBaseUrl(raw) {
        const trimmed = String(raw || "").trim();
        if (!trimmed) return "";
        return trimmed.replace(/\/+$/, "");
    }

    function readInitialConfig() {
        const params = new URLSearchParams(window.location.search);
        const queryApi = params.get("api");
        const queryDemo = params.get("demo") === "1";

        let savedApi = "";
        try {
            savedApi = localStorage.getItem(STORAGE_API_KEY) || "";
        } catch (_e) {
            savedApi = "";
        }

        if (queryApi !== null) {
            if (queryApi === "" || queryApi.toLowerCase() === "demo") {
                savedApi = "";
                try {
                    localStorage.removeItem(STORAGE_API_KEY);
                } catch (_e) {}
            } else {
                savedApi = normalizeBaseUrl(queryApi);
                try {
                    localStorage.setItem(STORAGE_API_KEY, savedApi);
                } catch (_e) {}
            }
        }

        const isStaticHost =
            /\.github\.io$/i.test(window.location.hostname) ||
            window.location.protocol === "file:";

        return {
            apiBase: normalizeBaseUrl(savedApi),
            isStaticHost: isStaticHost,
            demoMode: queryDemo || (isStaticHost && !normalizeBaseUrl(savedApi)),
        };
    }

    const runtimeCfg = readInitialConfig();

    function apiUrl(path) {
        return runtimeCfg.apiBase ? runtimeCfg.apiBase + path : path;
    }

    const els = {
        toast: document.getElementById("toast"),
        webBadge: document.getElementById("web-conn-badge"),
        webText: document.getElementById("web-conn-text"),
        espBadge: document.getElementById("esp32-conn-badge"),
        espText: document.getElementById("esp32-conn-text"),
        detectBadge: document.getElementById("detect-conn-badge"),
        detectText: document.getElementById("detect-conn-text"),

        authRoleBadge: document.getElementById("auth-role-badge"),
        authRoleText: document.getElementById("auth-role-text"),
        btnLogin: document.getElementById("btn-login"),
        btnLogout: document.getElementById("btn-logout"),
        guestBanner: document.getElementById("guest-banner"),
        btnBannerLogin: document.getElementById("btn-banner-login"),

        btnServerCfg: document.getElementById("btn-server-cfg"),
        btnReset: document.getElementById("btn-reset"),

        countTotal: document.getElementById("count-total"),
        cards: {
            Cube: document.getElementById("card-Cube"),
            Cuboid: document.getElementById("card-Cuboid"),
            Cylinder: document.getElementById("card-Cylinder"),
        },
        counts: {
            Cube: document.getElementById("count-Cube"),
            Cuboid: document.getElementById("count-Cuboid"),
            Cylinder: document.getElementById("count-Cylinder"),
        },
        bars: {
            Cube: document.getElementById("bar-Cube"),
            Cuboid: document.getElementById("bar-Cuboid"),
            Cylinder: document.getElementById("bar-Cylinder"),
        },
        shares: {
            Cube: document.getElementById("share-Cube"),
            Cuboid: document.getElementById("share-Cuboid"),
            Cylinder: document.getElementById("share-Cylinder"),
        },
        trays: {
            Cube: document.getElementById("tray-Cube"),
            Cuboid: document.getElementById("tray-Cuboid"),
            Cylinder: document.getElementById("tray-Cylinder"),
        },

        modeBadge: document.getElementById("mode-badge"),
        gaugeArc: document.getElementById("gauge-arc"),
        gaugeMaxLabel: document.getElementById("gauge-max-label"),
        speedValue: document.getElementById("speed-value"),
        speedPwmTag: document.getElementById("speed-pwm-tag"),
        speedStateLabel: document.getElementById("speed-state-label"),
        beltStripes: document.getElementById("belt-stripes"),

        conveyorStatusText: document.getElementById("conveyor-status-text"),
        btnConveyorStart: document.getElementById("btn-conveyor-start"),
        btnConveyorStop: document.getElementById("btn-conveyor-stop"),
        detectionStatusText: document.getElementById("detection-status-text"),
        btnDetectionStart: document.getElementById("btn-detection-start"),
        btnDetectionStop: document.getElementById("btn-detection-stop"),

        presetBtns: {
            slow: document.getElementById("preset-slow"),
            medium: document.getElementById("preset-medium"),
            fast: document.getElementById("preset-fast"),
        },
        presetMsLabels: {
            slow: document.getElementById("preset-slow-ms"),
            medium: document.getElementById("preset-medium-ms"),
            fast: document.getElementById("preset-fast-ms"),
        },

        lastRawMsg: document.getElementById("last-raw-msg"),
        eventLog: document.getElementById("event-log"),
        cylBoxes: [
            null,
            document.getElementById("cyl-box-1"),
            document.getElementById("cyl-box-2"),
            document.getElementById("cyl-box-3"),
        ],
        cylLamps: [
            null,
            document.getElementById("cyl-lamp-1"),
            document.getElementById("cyl-lamp-2"),
            document.getElementById("cyl-lamp-3"),
        ],
        cylClasses: [
            null,
            document.getElementById("cyl-class-1"),
            document.getElementById("cyl-class-2"),
            document.getElementById("cyl-class-3"),
        ],
        cylCounts: [
            null,
            document.getElementById("cyl-count-1"),
            document.getElementById("cyl-count-2"),
            document.getElementById("cyl-count-3"),
        ],

        loginModal: document.getElementById("login-modal"),
        loginForm: document.getElementById("login-form"),
        loginUsername: document.getElementById("login-username"),
        loginPassword: document.getElementById("login-password"),
        btnTogglePw: document.getElementById("btn-toggle-pw"),
        loginDemoHint: document.getElementById("login-demo-hint"),
        loginError: document.getElementById("login-error"),
        btnLoginClose: document.getElementById("btn-login-close"),
        btnLoginCancel: document.getElementById("btn-login-cancel"),
        btnLoginSubmit: document.getElementById("btn-login-submit"),
    };

    const protectedControls = Array.prototype.slice.call(
        document.querySelectorAll('[data-requires-auth="true"]')
    );
    protectedControls.forEach((btn) => {
        btn.dataset.origTitle = btn.getAttribute("title") || "";
    });

    const authState = {
        authenticated: false,
        username: null,
        token: "",
    };

    let previousCounts = { Cube: 0, Cuboid: 0, Cylinder: 0 };
    let lastEventId = 0;
    let isFirstRender = true;
    let cylTimers = {};
    let toastTimer = null;
    let pollIntervalId = null;

    // Trạng thái mô phỏng phía trình duyệt (dùng khi mở trực tiếp trên GitHub Pages)
    const demoSim = {
        counts: { Cube: 0, Cuboid: 0, Cylinder: 0 },
        cylCounts: { 1: 0, 2: 0, 3: 0 },
        currentPwm: DEMO_SPEED_PRESETS.medium,
        configuredPwm: DEMO_SPEED_PRESETS.medium,
        level: "medium",
        running: true,
        detectionEnabled: true,
        eventSeq: 0,
        lastRaw: null,
        recentEvents: [],
        tick: 0,
    };

    function pwmToMs(pwmPct) {
        return Math.round((Math.max(0, Number(pwmPct)) / 100) * DEMO_MAX_SPEED_MS * 1000) / 1000;
    }

    function showToast(message, isError) {
        if (!els.toast) return;
        els.toast.textContent = message;
        els.toast.className = "toast show" + (isError ? " toast-error" : "");
        if (toastTimer) clearTimeout(toastTimer);
        toastTimer = setTimeout(() => {
            els.toast.className = "toast";
        }, 3000);
    }

    // ==================================================
    // AUTHENTICATION & PERMISSION UI
    // ==================================================

    function buildAuthHeaders(extraHeaders) {
        const headers = Object.assign({}, extraHeaders || {});
        if (authState.token) {
            headers["Authorization"] = "Bearer " + authState.token;
        }
        return headers;
    }

    function applyAuthUI() {
        const isAuth = Boolean(authState.authenticated);

        if (els.authRoleBadge && els.authRoleText) {
            if (isAuth) {
                els.authRoleBadge.className = "badge badge-operator";
                els.authRoleText.textContent =
                    "Tài khoản: " + (authState.username || "Người vận hành");
            } else {
                els.authRoleBadge.className = "badge badge-guest";
                els.authRoleText.textContent = "Chế độ xem (Khách)";
            }
        }

        if (els.btnLogin) {
            els.btnLogin.style.display = isAuth ? "none" : "";
        }
        if (els.btnLogout) {
            els.btnLogout.style.display = isAuth ? "" : "none";
        }
        if (els.guestBanner) {
            els.guestBanner.style.display = isAuth ? "none" : "flex";
        }

        protectedControls.forEach((btn) => {
            if (isAuth) {
                btn.disabled = false;
                btn.classList.remove("auth-locked");
                btn.title = btn.dataset.origTitle || "";
            } else {
                btn.disabled = true;
                btn.classList.add("auth-locked");
                btn.title = "Chỉ người dùng đã đăng nhập mới được sử dụng chức năng này";
            }
        });
    }

    function openLoginModal() {
        if (!els.loginModal) return;
        if (els.loginError) {
            els.loginError.style.display = "none";
            els.loginError.textContent = "";
        }
        if (els.loginDemoHint) {
            els.loginDemoHint.style.display = runtimeCfg.demoMode ? "block" : "none";
        }
        els.loginModal.classList.add("open");
        els.loginModal.setAttribute("aria-hidden", "false");
        setTimeout(() => {
            if (els.loginUsername) els.loginUsername.focus();
        }, 40);
    }

    function closeLoginModal() {
        if (!els.loginModal) return;
        els.loginModal.classList.remove("open");
        els.loginModal.setAttribute("aria-hidden", "true");
    }

    function setLoggedOutState() {
        authState.authenticated = false;
        authState.username = null;
        authState.token = "";
        try {
            sessionStorage.removeItem(STORAGE_TOKEN_KEY);
            sessionStorage.removeItem(STORAGE_DEMO_USER_KEY);
        } catch (_e) {}
        applyAuthUI();
    }

    function handleUnauthorizedResponse(errMsg) {
        setLoggedOutState();
        openLoginModal();
        showToast(
            errMsg || "Vui lòng đăng nhập tài khoản để sử dụng chức năng điều khiển",
            true
        );
    }

    function requireAuthOrPrompt() {
        if (authState.authenticated) return true;
        openLoginModal();
        showToast("Chỉ người dùng đã đăng nhập mới được điều khiển hệ thống", true);
        return false;
    }

    async function restoreAuthSession() {
        applyAuthUI();

        if (runtimeCfg.demoMode) {
            let savedUser = "";
            try {
                savedUser = sessionStorage.getItem(STORAGE_DEMO_USER_KEY) || "";
            } catch (_e) {}
            if (savedUser) {
                authState.authenticated = true;
                authState.username = savedUser;
                authState.token = "demo-session";
                applyAuthUI();
            }
            return;
        }

        let savedToken = "";
        try {
            savedToken = sessionStorage.getItem(STORAGE_TOKEN_KEY) || "";
        } catch (_e) {}
        if (!savedToken) return;

        try {
            const res = await fetch(apiUrl("/api/auth/me"), {
                cache: "no-store",
                headers: { Authorization: "Bearer " + savedToken },
            });
            if (!res.ok) {
                setLoggedOutState();
                return;
            }
            const data = await res.json();
            if (data && data.authenticated && data.user) {
                authState.authenticated = true;
                authState.username = data.user.username || "Người vận hành";
                authState.token = savedToken;
                applyAuthUI();
            } else {
                setLoggedOutState();
            }
        } catch (_err) {
            // Keep locked until server is reachable
        }
    }

    async function handleLoginSubmit(evt) {
        if (evt && typeof evt.preventDefault === "function") {
            evt.preventDefault();
        }
        const username = String(els.loginUsername ? els.loginUsername.value : "").trim();
        const password = String(els.loginPassword ? els.loginPassword.value : "");

        if (runtimeCfg.demoMode) {
            const demoLabel = username || "Demo";
            authState.authenticated = true;
            authState.username = demoLabel;
            authState.token = "demo-session";
            try {
                sessionStorage.setItem(STORAGE_DEMO_USER_KEY, demoLabel);
            } catch (_e) {}
            if (els.loginPassword) els.loginPassword.value = "";
            applyAuthUI();
            closeLoginModal();
            showToast("✓ Đã mở khóa điều khiển chế độ Demo mô phỏng", false);
            return;
        }

        if (!username || !password) {
            if (els.loginError) {
                els.loginError.textContent = "Vui lòng nhập đầy đủ tài khoản và mật khẩu.";
                els.loginError.style.display = "block";
            }
            return;
        }

        if (els.btnLoginSubmit) {
            els.btnLoginSubmit.disabled = true;
            els.btnLoginSubmit.textContent = "Đang kiểm tra...";
        }

        try {
            const res = await fetch(apiUrl("/api/login"), {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ username: username, password: password }),
            });
            let data = {};
            try {
                data = await res.json();
            } catch (_jsonErr) {
                data = {};
            }
            if (!res.ok || !data.ok) {
                if (els.loginError) {
                    if (res.status === 404) {
                        els.loginError.textContent =
                            "Web Server đang chạy trên Raspberry Pi là bản cũ (chưa có /api/login). Hãy cập nhật lại thư mục web lên Pi rồi khởi động lại chương trình!";
                    } else {
                        els.loginError.textContent = data.error || "Sai tài khoản hoặc mật khẩu.";
                    }
                    els.loginError.style.display = "block";
                }
                return;
            }

            authState.authenticated = true;
            authState.username = (data.user && data.user.username) || username;
            authState.token = data.token || "";
            try {
                sessionStorage.setItem(STORAGE_TOKEN_KEY, authState.token);
            } catch (_e) {}
            if (els.loginPassword) els.loginPassword.value = "";
            applyAuthUI();
            closeLoginModal();
            showToast(
                "✓ Đăng nhập thành công (" + authState.username + ") — Đã mở khóa điều khiển",
                false
            );
        } catch (_err) {
            if (els.loginError) {
                els.loginError.textContent = "Không thể kết nối tới Raspberry Pi Web Server.";
                els.loginError.style.display = "block";
            }
        } finally {
            if (els.btnLoginSubmit) {
                els.btnLoginSubmit.disabled = false;
                els.btnLoginSubmit.textContent = "Đăng nhập";
            }
        }
    }

    async function handleLogout() {
        const currentToken = authState.token;
        setLoggedOutState();

        if (!runtimeCfg.demoMode && currentToken) {
            try {
                await fetch(apiUrl("/api/logout"), {
                    method: "POST",
                    headers: { Authorization: "Bearer " + currentToken },
                });
            } catch (_err) {}
        }

        showToast("Đã đăng xuất — Chuyển về chế độ chỉ xem (Khách)", false);
    }

    // ==================================================
    // STATUS RENDERING
    // ==================================================

    function setWebConnectionStatus(state) {
        els.webBadge.className = "badge";
        if (state === "online") {
            els.webBadge.classList.add("badge-online");
            els.webText.textContent = "Web: Trực tuyến";
        } else if (state === "demo") {
            els.webBadge.classList.add("badge-virtual");
            els.webText.textContent = "Web: Demo (GitHub Pages)";
        } else if (state === "connecting") {
            els.webBadge.classList.add("badge-connecting");
            els.webText.textContent = "Web: Đang kết nối...";
        } else {
            els.webBadge.classList.add("badge-offline");
            els.webText.textContent = "Web: Mất kết nối";
        }
    }

    function triggerPulse(element, className, durationMs) {
        if (!element) return;
        element.classList.remove(className);
        void element.offsetWidth;
        element.classList.add(className);
        setTimeout(() => element.classList.remove(className), durationMs);
    }

    function flashCylinder(cylIndex) {
        const box = els.cylBoxes[cylIndex];
        const lamp = els.cylLamps[cylIndex];
        if (!box || !lamp) return;

        box.classList.add("active-push");
        lamp.textContent = "Y";

        if (cylTimers[cylIndex]) {
            clearTimeout(cylTimers[cylIndex]);
        }
        cylTimers[cylIndex] = setTimeout(() => {
            box.classList.remove("active-push");
            lamp.textContent = "N";
        }, 1200);
    }

    function setActivePresetButton(level) {
        ["slow", "medium", "fast"].forEach((key) => {
            const btn = els.presetBtns[key];
            if (!btn) return;
            if (key === level) {
                btn.classList.add("active");
            } else {
                btn.classList.remove("active");
            }
        });
    }

    function renderState(state) {
        if (!state) return;

        // 1. Trạng thái ESP32 (Phần cứng thật vs Giả lập test tại nhà)
        if (state.esp32_connected && state.esp32_virtual) {
            els.espBadge.className = "badge badge-virtual";
            els.espText.textContent = "ESP32: Chế độ giả lập";
        } else if (state.esp32_connected) {
            els.espBadge.className = "badge badge-online";
            els.espText.textContent = "ESP32: Đã kết nối USB";
        } else {
            els.espBadge.className = "badge badge-offline";
            els.espText.textContent = "ESP32: Chờ kết nối";
        }

        // Trạng thái nhận diện AI (Đang bật vs Đã dừng)
        const detectionEnabled =
            state.detection && typeof state.detection.enabled === "boolean"
                ? state.detection.enabled
                : typeof state.detection_enabled === "boolean"
                ? state.detection_enabled
                : true;

        if (els.detectBadge && els.detectText) {
            if (detectionEnabled) {
                els.detectBadge.className = "badge badge-online";
                els.detectText.textContent = "Nhận diện: Đang bật";
            } else {
                els.detectBadge.className = "badge badge-connecting";
                els.detectText.textContent = "Nhận diện: Đã dừng";
            }
        }

        if (els.detectionStatusText) {
            els.detectionStatusText.className =
                "ctrl-status " + (detectionEnabled ? "status-active" : "status-paused");
            els.detectionStatusText.textContent = detectionEnabled
                ? "Đang nhận diện"
                : "Đã dừng nhận diện";
        }
        if (els.btnDetectionStart) {
            els.btnDetectionStart.classList.toggle("is-current", detectionEnabled);
        }
        if (els.btnDetectionStop) {
            els.btnDetectionStop.classList.toggle("is-current", !detectionEnabled);
        }

        // Cập nhật nhãn m/s cho 3 nút tốc độ nếu server gửi cấu hình
        if (state.presets) {
            ["slow", "medium", "fast"].forEach((k) => {
                if (state.presets[k] && els.presetMsLabels[k]) {
                    els.presetMsLabels[k].textContent =
                        Number(state.presets[k].speed_ms).toFixed(2) + " m/s";
                }
            });
        }

        // 2. Bộ đếm vật thể đã đẩy vào khay
        const counts = state.counts || { Cube: 0, Cuboid: 0, Cylinder: 0, total: 0 };
        const total = counts.total || 0;
        els.countTotal.textContent = String(total);

        const cylinders = state.cylinders || {};
        const shapeToCyl = {};
        for (let i = 1; i <= 3; i++) {
            const cData = cylinders["xilanh" + i];
            if (cData && cData.mapped_class) {
                shapeToCyl[cData.mapped_class] = i;
            }
        }

        SHAPES.forEach((shape) => {
            const val = counts[shape] || 0;
            const sharePct = total > 0 ? Math.round((val / total) * 100) : 0;

            els.counts[shape].textContent = String(val);
            els.bars[shape].style.width = sharePct + "%";
            if (els.shares[shape]) {
                els.shares[shape].textContent = sharePct + "% tổng sản lượng";
            }

            if (shapeToCyl[shape]) {
                els.trays[shape].textContent = "Khay Xilanh " + shapeToCyl[shape];
            }

            if (!isFirstRender && val > (previousCounts[shape] || 0)) {
                triggerPulse(els.cards[shape], "pulse", 900);
            }
            previousCounts[shape] = val;
        });

        // 3. Tốc độ băng tải (m/s), trạng thái chạy/dừng & 3 mức Slow / Medium / Fast
        const conveyor = state.conveyor || {};
        const speedPct = Math.max(0, Math.min(100, Number(conveyor.speed_percent || 0)));
        const targetPct = Number(conveyor.target_percent || 0);
        const speedMs = Number(conveyor.speed_ms || 0);
        const maxMs = Number(conveyor.max_speed_ms || 0.20);
        const levelKey = conveyor.level || "medium";
        const levelLabel = LEVEL_LABELS[levelKey] || "Medium";
        const conveyorRunning = Boolean(conveyor.running);

        els.speedValue.textContent = speedMs.toFixed(2);
        els.gaugeMaxLabel.textContent = maxMs.toFixed(2) + " m/s";

        const ratio = maxMs > 0 ? Math.max(0, Math.min(1, speedMs / maxMs)) : 0;
        const dashOffset = GAUGE_ARC_LENGTH * (1 - ratio);
        els.gaugeArc.style.strokeDashoffset = dashOffset.toFixed(2);

        els.speedPwmTag.textContent = `${levelLabel} • ${Math.round(speedPct)}% PWM`;
        setActivePresetButton(levelKey);

        if (els.btnConveyorStart) {
            els.btnConveyorStart.classList.toggle("is-current", conveyorRunning);
        }
        if (els.btnConveyorStop) {
            els.btnConveyorStop.classList.toggle("is-current", !conveyorRunning);
        }

        if (conveyorRunning || speedPct > 0.2) {
            els.modeBadge.className = "mode-badge mode-automatic";
            els.modeBadge.textContent = conveyorRunning ? "Đang chạy" : "Đang dừng...";
        } else {
            els.modeBadge.className = "mode-badge mode-stopped";
            els.modeBadge.textContent = "Đang dừng";
        }

        if (els.conveyorStatusText) {
            if (conveyorRunning) {
                els.conveyorStatusText.className = "ctrl-status status-active";
                els.conveyorStatusText.textContent = "Đang chạy";
            } else if (speedPct > 0.2) {
                els.conveyorStatusText.className = "ctrl-status status-paused";
                els.conveyorStatusText.textContent = "Đang giảm tốc...";
            } else {
                els.conveyorStatusText.className = "ctrl-status status-stopped";
                els.conveyorStatusText.textContent = "Đang dừng";
            }
        }

        if (!conveyorRunning && speedPct <= 0.2) {
            els.speedStateLabel.textContent = `Đã dừng • Mức chọn: ${levelLabel} (${targetPct}% PWM)`;
            els.beltStripes.style.animationPlayState = "paused";
        } else if (!conveyorRunning && speedPct > 0.2) {
            els.speedStateLabel.textContent = "Đang giảm tốc để dừng...";
            const animDuration = Math.max(0.24, 1.55 - (speedPct / 100) * 1.25);
            els.beltStripes.style.animationDuration = animDuration.toFixed(2) + "s";
            els.beltStripes.style.animationPlayState = "running";
        } else {
            if (Math.abs(speedPct - targetPct) <= 1.2) {
                els.speedStateLabel.textContent = detectionEnabled
                    ? "Đang chạy ổn định"
                    : "Băng tải đang chạy (Đã dừng nhận diện)";
            } else if (speedPct < targetPct) {
                els.speedStateLabel.textContent = "Đang tăng tốc...";
            } else {
                els.speedStateLabel.textContent = "Đang giảm tốc...";
            }
            const animDuration = Math.max(0.24, 1.55 - (speedPct / 100) * 1.25);
            els.beltStripes.style.animationDuration = animDuration.toFixed(2) + "s";
            els.beltStripes.style.animationPlayState = "running";
        }

        // 4. Trạng thái Xilanh 1-2-3 & nhật ký
        els.lastRawMsg.textContent = state.last_cylinder_message || "Chưa có tín hiệu đẩy xilanh";

        for (let i = 1; i <= 3; i++) {
            const cData = cylinders["xilanh" + i] || {};
            els.cylClasses[i].textContent = cData.mapped_class || "--";
            els.cylCounts[i].textContent = String(cData.push_count || 0);
        }

        const recentEvents = state.recent_events || [];
        if (recentEvents.length > 0) {
            const newest = recentEvents[0];
            if (!isFirstRender && newest.id > lastEventId && Array.isArray(newest.cylinders)) {
                newest.cylinders.forEach((cylIdx) => flashCylinder(cylIdx));
            }
            lastEventId = newest.id;

            els.eventLog.innerHTML = recentEvents
                .map((evt) => {
                    const cylLabel =
                        evt.cylinders && evt.cylinders.length
                            ? "Xilanh " + evt.cylinders.join(", ")
                            : "Xilanh";
                    return (
                        `<li>` +
                        `<span class="evt-left">` +
                        `<span class="evt-time">${escapeHtml(evt.time)}</span>` +
                        `<strong>${escapeHtml(cylLabel)}</strong> đã đẩy <strong>${escapeHtml(evt.shape)}</strong>` +
                        `</span>` +
                        `<span class="evt-raw">${escapeHtml(evt.raw)}</span>` +
                        `</li>`
                    );
                })
                .join("");
        } else {
            els.eventLog.innerHTML =
                `<li class="event-empty">Đang chờ tín hiệu đẩy vật đầu tiên...</li>`;
        }

        isFirstRender = false;
    }

    function escapeHtml(str) {
        return String(str || "")
            .replace(/&/g, "&amp;")
            .replace(/</g, "&lt;")
            .replace(/>/g, "&gt;")
            .replace(/"/g, "&quot;");
    }

    // ==================================================
    // CLIENT DEMO SIMULATION (STATIC GITHUB PAGES)
    // ==================================================

    function buildDemoSnapshot() {
        const total =
            demoSim.counts.Cube + demoSim.counts.Cuboid + demoSim.counts.Cylinder;
        return {
            counts: {
                Cube: demoSim.counts.Cube,
                Cuboid: demoSim.counts.Cuboid,
                Cylinder: demoSim.counts.Cylinder,
                total: total,
            },
            conveyor: {
                speed_percent: demoSim.currentPwm,
                target_percent: demoSim.configuredPwm,
                speed_ms: pwmToMs(demoSim.currentPwm),
                target_ms: pwmToMs(demoSim.configuredPwm),
                max_speed_ms: DEMO_MAX_SPEED_MS,
                level: demoSim.level,
                mode: demoSim.running ? "automatic" : "stopped",
                running: demoSim.running,
            },
            detection: {
                enabled: demoSim.detectionEnabled,
            },
            detection_enabled: demoSim.detectionEnabled,
            presets: {
                slow: { pwm_percent: 50, speed_ms: pwmToMs(50) },
                medium: { pwm_percent: 65, speed_ms: pwmToMs(65) },
                fast: { pwm_percent: 80, speed_ms: pwmToMs(80) },
            },
            cylinders: {
                xilanh1: { push_count: demoSim.cylCounts[1], mapped_class: "Cuboid" },
                xilanh2: { push_count: demoSim.cylCounts[2], mapped_class: "Cube" },
                xilanh3: { push_count: demoSim.cylCounts[3], mapped_class: "Cylinder" },
            },
            esp32_connected: true,
            esp32_virtual: true,
            last_cylinder_message: demoSim.lastRaw,
            recent_events: demoSim.recentEvents.slice(),
        };
    }

    function startClientDemoSimulation() {
        const shapeDefs = [
            { cid: 0, name: "Cuboid", cyl: 1 },
            { cid: 1, name: "Cube", cyl: 2 },
            { cid: 2, name: "Cylinder", cyl: 3 },
        ];

        setWebConnectionStatus("demo");
        renderState(buildDemoSnapshot());

        setInterval(function () {
            const effectiveTarget = demoSim.running ? demoSim.configuredPwm : 0;
            const diff = effectiveTarget - demoSim.currentPwm;
            if (Math.abs(diff) <= 2.5) {
                demoSim.currentPwm = effectiveTarget;
            } else if (diff > 0) {
                demoSim.currentPwm = Math.round((demoSim.currentPwm + 2.5) * 10) / 10;
            } else {
                demoSim.currentPwm = Math.round((demoSim.currentPwm - 2.5) * 10) / 10;
            }

            demoSim.tick += 1;
            if (
                demoSim.running &&
                demoSim.detectionEnabled &&
                demoSim.tick > 0 &&
                demoSim.tick % 14 === 0
            ) {
                const picked = shapeDefs[Math.floor(Math.random() * shapeDefs.length)];
                demoSim.counts[picked.name] += 1;
                demoSim.cylCounts[picked.cyl] += 1;
                demoSim.eventSeq += 1;

                const rawLine =
                    `xilanh1:${picked.cyl === 1 ? "y" : "n"}, ` +
                    `xilanh2:${picked.cyl === 2 ? "y" : "n"}, ` +
                    `xilanh3:${picked.cyl === 3 ? "y" : "n"}, ` +
                    `class_id:${picked.cid}`;
                demoSim.lastRaw = rawLine;

                const nowStr = new Date().toTimeString().slice(0, 8);
                demoSim.recentEvents.unshift({
                    id: demoSim.eventSeq,
                    time: nowStr,
                    cylinders: [picked.cyl],
                    shape: picked.name,
                    raw: rawLine,
                });
                if (demoSim.recentEvents.length > 12) {
                    demoSim.recentEvents.pop();
                }
            }

            renderState(buildDemoSnapshot());
        }, 250);
    }

    // ==================================================
    // PROTECTED CONTROL ACTIONS
    // ==================================================

    async function requestConveyorRunning(runningBool) {
        if (!requireAuthOrPrompt()) return;

        const targetRun = Boolean(runningBool);

        if (runtimeCfg.demoMode) {
            demoSim.running = targetRun;
            renderState(buildDemoSnapshot());
            showToast(
                targetRun ? "✓ Đã khởi động băng tải" : "✓ Đã dừng băng tải",
                false
            );
            return;
        }

        try {
            const res = await fetch(apiUrl("/api/conveyor"), {
                method: "POST",
                headers: buildAuthHeaders({ "Content-Type": "application/json" }),
                body: JSON.stringify({ running: targetRun }),
            });
            const data = await res.json();
            if (res.status === 401) {
                handleUnauthorizedResponse(data.error);
                return;
            }
            if (!res.ok) {
                showToast(data.error || "Không thể điều khiển băng tải", true);
                return;
            }
            if (data.state) {
                renderState(data.state);
            }
            showToast(
                targetRun ? "✓ Đã khởi động băng tải" : "✓ Đã dừng băng tải",
                false
            );
        } catch (_err) {
            showToast("Mất kết nối tới Raspberry Pi Web Server", true);
        }
    }

    async function requestDetectionEnabled(enabledBool) {
        if (!requireAuthOrPrompt()) return;

        const targetEnabled = Boolean(enabledBool);

        if (runtimeCfg.demoMode) {
            demoSim.detectionEnabled = targetEnabled;
            renderState(buildDemoSnapshot());
            showToast(
                targetEnabled
                    ? "✓ Đã bật nhận diện vật thể AI"
                    : "✓ Đã dừng nhận diện AI (Băng tải vẫn chạy bình thường)",
                false
            );
            return;
        }

        try {
            const res = await fetch(apiUrl("/api/detection"), {
                method: "POST",
                headers: buildAuthHeaders({ "Content-Type": "application/json" }),
                body: JSON.stringify({ enabled: targetEnabled }),
            });
            const data = await res.json();
            if (res.status === 401) {
                handleUnauthorizedResponse(data.error);
                return;
            }
            if (!res.ok) {
                showToast(data.error || "Không thể thay đổi trạng thái nhận diện", true);
                return;
            }
            if (data.state) {
                renderState(data.state);
            }
            showToast(
                targetEnabled
                    ? "✓ Đã bật nhận diện vật thể AI"
                    : "✓ Đã dừng nhận diện AI (Băng tải vẫn chạy bình thường)",
                false
            );
        } catch (_err) {
            showToast("Mất kết nối tới Raspberry Pi Web Server", true);
        }
    }

    async function requestSpeedChange(level) {
        if (!requireAuthOrPrompt()) return;

        setActivePresetButton(level);

        if (runtimeCfg.demoMode) {
            const pwm = DEMO_SPEED_PRESETS[level];
            if (!pwm) return;
            demoSim.level = level;
            demoSim.configuredPwm = pwm;
            renderState(buildDemoSnapshot());
            const label = LEVEL_LABELS[level] || level;
            const suffix = demoSim.running ? "" : " (Bấm 'Chạy băng tải' để khởi động)";
            showToast(
                `✓ Đã chọn mức ${label}: ${pwmToMs(pwm).toFixed(2)} m/s (${pwm}% PWM)${suffix}`,
                false
            );
            return;
        }

        try {
            const res = await fetch(apiUrl("/api/speed"), {
                method: "POST",
                headers: buildAuthHeaders({ "Content-Type": "application/json" }),
                body: JSON.stringify({ level: level }),
            });
            const data = await res.json();
            if (res.status === 401) {
                handleUnauthorizedResponse(data.error);
                return;
            }
            if (!res.ok) {
                showToast(data.error || "Không thể đổi tốc độ băng tải", true);
                return;
            }
            const label = LEVEL_LABELS[data.level] || level;
            const suffix = data.running === false ? " (Bấm 'Chạy băng tải' để khởi động)" : "";
            showToast(
                `✓ Đã chọn mức ${label}: ${Number(data.speed_ms).toFixed(2)} m/s (${data.pwm_percent}% PWM)${suffix}`,
                false
            );
        } catch (_err) {
            showToast("Mất kết nối tới Raspberry Pi Web Server", true);
        }
    }

    // ==================================================
    // EVENT LISTENERS & REALTIME CONNECTION
    // ==================================================

    if (els.btnLogin) {
        els.btnLogin.addEventListener("click", openLoginModal);
    }
    if (els.btnBannerLogin) {
        els.btnBannerLogin.addEventListener("click", openLoginModal);
    }
    if (els.btnLogout) {
        els.btnLogout.addEventListener("click", handleLogout);
    }
    if (els.btnLoginClose) {
        els.btnLoginClose.addEventListener("click", closeLoginModal);
    }
    if (els.btnLoginCancel) {
        els.btnLoginCancel.addEventListener("click", closeLoginModal);
    }
    if (els.loginModal) {
        els.loginModal.addEventListener("click", function (evt) {
            if (evt.target === els.loginModal) {
                closeLoginModal();
            }
        });
    }
    document.addEventListener("keydown", function (evt) {
        if (evt.key === "Escape" && els.loginModal && els.loginModal.classList.contains("open")) {
            closeLoginModal();
        }
    });
    if (els.loginPassword && !SUPPORTS_CSS_PW_MASK) {
        els.loginPassword.type = "password";
    }
    if (els.btnTogglePw && els.loginPassword) {
        els.btnTogglePw.addEventListener("click", function () {
            if (SUPPORTS_CSS_PW_MASK) {
                const currentlyMasked = els.loginPassword.classList.contains("pw-masked");
                els.loginPassword.classList.toggle("pw-masked", !currentlyMasked);
                els.btnTogglePw.textContent = currentlyMasked ? "Ẩn" : "Hiện";
            } else {
                const isHidden = els.loginPassword.type === "password";
                els.loginPassword.type = isHidden ? "text" : "password";
                els.btnTogglePw.textContent = isHidden ? "Ẩn" : "Hiện";
            }
        });
    }
    if (els.btnLoginSubmit) {
        els.btnLoginSubmit.addEventListener("click", handleLoginSubmit);
    }
    [els.loginUsername, els.loginPassword].forEach((inputEl) => {
        if (inputEl) {
            inputEl.addEventListener("keydown", function (evt) {
                if (evt.key === "Enter") {
                    evt.preventDefault();
                    handleLoginSubmit(evt);
                }
            });
        }
    });

    if (els.btnConveyorStart) {
        els.btnConveyorStart.addEventListener("click", function () {
            requestConveyorRunning(true);
        });
    }
    if (els.btnConveyorStop) {
        els.btnConveyorStop.addEventListener("click", function () {
            requestConveyorRunning(false);
        });
    }
    if (els.btnDetectionStart) {
        els.btnDetectionStart.addEventListener("click", function () {
            requestDetectionEnabled(true);
        });
    }
    if (els.btnDetectionStop) {
        els.btnDetectionStop.addEventListener("click", function () {
            requestDetectionEnabled(false);
        });
    }

    ["slow", "medium", "fast"].forEach((lvl) => {
        const btn = els.presetBtns[lvl];
        if (btn) {
            btn.addEventListener("click", function () {
                requestSpeedChange(lvl);
            });
        }
    });

    async function fetchStatusOnce() {
        try {
            const res = await fetch(apiUrl("/api/status"), { cache: "no-store" });
            if (!res.ok) throw new Error("HTTP " + res.status);
            const data = await res.json();
            setWebConnectionStatus("online");
            renderState(data);
        } catch (_err) {
            setWebConnectionStatus("offline");
        }
    }

    function startPollingFallback() {
        if (pollIntervalId !== null) return;
        pollIntervalId = setInterval(fetchStatusOnce, 1500);
    }

    function stopPollingFallback() {
        if (pollIntervalId !== null) {
            clearInterval(pollIntervalId);
            pollIntervalId = null;
        }
    }

    function connectSSE() {
        if (!window.EventSource) {
            startPollingFallback();
            return;
        }

        setWebConnectionStatus("connecting");
        const source = new EventSource(apiUrl("/api/events"));

        source.onopen = function () {
            setWebConnectionStatus("online");
            stopPollingFallback();
        };

        source.onmessage = function (event) {
            try {
                const snapshot = JSON.parse(event.data);
                setWebConnectionStatus("online");
                renderState(snapshot);
            } catch (_e) {
                // ignore malformed chunk
            }
        };

        source.onerror = function () {
            setWebConnectionStatus("connecting");
            startPollingFallback();
        };
    }

    if (els.btnServerCfg && (runtimeCfg.isStaticHost || runtimeCfg.apiBase || runtimeCfg.demoMode)) {
        els.btnServerCfg.style.display = "";
        els.btnServerCfg.textContent = runtimeCfg.apiBase ? "Đổi Server Pi" : "Kết nối Pi thật";
        els.btnServerCfg.addEventListener("click", function () {
            const input = window.prompt(
                "Nhập địa chỉ HTTPS của Raspberry Pi Web Server (ví dụ: https://xxxx.app.lhr.life hoặc https://xxxx.trycloudflare.com).\n\nĐể trống rồi bấm OK nếu muốn chạy Chế độ Mô phỏng (Demo) ngay trên GitHub Pages:",
                runtimeCfg.apiBase
            );
            if (input === null) return;
            const cleaned = normalizeBaseUrl(input);
            try {
                if (cleaned) {
                    localStorage.setItem(STORAGE_API_KEY, cleaned);
                } else {
                    localStorage.removeItem(STORAGE_API_KEY);
                }
            } catch (_e) {}
            const cleanUrl = window.location.origin + window.location.pathname;
            window.location.href = cleanUrl;
        });
    }

    els.btnReset.addEventListener("click", async function () {
        if (!requireAuthOrPrompt()) return;

        if (!window.confirm("Bạn có chắc muốn đặt lại toàn bộ bộ đếm về 0?")) {
            return;
        }

        if (runtimeCfg.demoMode) {
            demoSim.counts = { Cube: 0, Cuboid: 0, Cylinder: 0 };
            demoSim.cylCounts = { 1: 0, 2: 0, 3: 0 };
            demoSim.lastRaw = null;
            demoSim.recentEvents = [];
            previousCounts = { Cube: 0, Cuboid: 0, Cylinder: 0 };
            renderState(buildDemoSnapshot());
            showToast("✓ Đã đặt lại bộ đếm sản lượng về 0", false);
            return;
        }

        try {
            const res = await fetch(apiUrl("/api/reset"), {
                method: "POST",
                headers: buildAuthHeaders(),
            });
            const payload = await res.json();
            if (res.status === 401) {
                handleUnauthorizedResponse(payload.error);
                return;
            }
            if (res.ok) {
                previousCounts = { Cube: 0, Cuboid: 0, Cylinder: 0 };
                renderState(payload.state);
                showToast("✓ Đã đặt lại bộ đếm sản lượng về 0", false);
            }
        } catch (_err) {
            showToast("Không thể kết nối tới Server để đặt lại bộ đếm", true);
        }
    });

    restoreAuthSession();

    if (runtimeCfg.demoMode) {
        startClientDemoSimulation();
    } else {
        fetchStatusOnce();
        connectSSE();
    }
})();
