// app.js - Giao diện Nhà Thông Minh & Thời Tiết thời gian thực cho Hệ Thống Phân Loại 3D
// Tối ưu độ trễ cực thấp: WebSocket 2 chiều (/api/ws) + Optimistic UI (0ms) + Chunked SSE dự phòng
// Giữ nguyên phân quyền bảo mật (Khách chỉ xem / Người vận hành điều khiển), hỗ trợ Pi 5 & GitHub Pages.

(function () {
    "use strict";

    const GAUGE_ARC_LENGTH = 298.45;
    const SHAPES = ["Cuboid", "Cube", "Cylinder"];

    const SHAPE_VI = {
        Cuboid: "Hình hộp chữ nhật",
        Cube: "Hình lập phương",
        Cylinder: "Hình trụ tròn",
    };

    const LEVEL_VI = {
        slow: "Êm ái",
        medium: "Tiêu chuẩn",
        fast: "Tăng tốc",
    };

    const LEVEL_EN = {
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

    const OFFICIAL_PI_DOMAIN = "https://3dshapes-detection.online";
    const STORAGE_API_KEY = "pi_dashboard_api_base";
    const STORAGE_TOKEN_KEY = "pi_dashboard_auth_token";
    const STORAGE_AUTH_SESSION_KEY = "pi_dashboard_auth_session";
    const STORAGE_DEMO_USER_KEY = "pi_dashboard_demo_user";
    const STORAGE_THEME_KEY = "pi_dashboard_theme";
    const STORAGE_GALLERY_EXPAND_KEY = "pi_dashboard_gallery_expanded";
    const STORAGE_LOG_EXPAND_KEY = "pi_dashboard_log_expanded";
    const AUTH_LOCAL_TTL_MS = 12 * 3600 * 1000;
    const MAX_CLIENT_EVENTS = 20000;
    const MAX_CLIENT_SNAPSHOTS = 10000;

    const SUPPORTS_CSS_PW_MASK =
        typeof window.CSS !== "undefined" &&
        typeof window.CSS.supports === "function" &&
        (window.CSS.supports("-webkit-text-security", "disc") ||
            window.CSS.supports("text-security", "disc"));

    const VISION_ICONS = {
        idle:
            '<svg viewBox="0 0 48 48" fill="none" stroke="currentColor" stroke-width="2.2">' +
            '<circle cx="24" cy="24" r="14" stroke-dasharray="4 4" />' +
            '<circle cx="24" cy="24" r="4.5" fill="currentColor" fill-opacity="0.28" />' +
            "</svg>",
        paused:
            '<svg viewBox="0 0 48 48" fill="none" stroke="currentColor" stroke-width="2.2">' +
            '<path d="M8 24s6-10 16-10 16 10 16 10-6 10-16 10S8 24 8 24Z" stroke-opacity="0.45" />' +
            '<line x1="10" y1="10" x2="38" y2="38" stroke-linecap="round" />' +
            "</svg>",
        Cuboid:
            '<svg viewBox="0 0 48 48" fill="none" stroke="currentColor" stroke-width="2.3" stroke-linejoin="round">' +
            '<polygon points="20,8 42,16 42,32 28,40 6,32 6,16" fill="currentColor" fill-opacity="0.18" />' +
            '<polyline points="6,16 28,24 42,16" />' +
            '<line x1="28" y1="24" x2="28" y2="40" />' +
            "</svg>",
        Cube:
            '<svg viewBox="0 0 48 48" fill="none" stroke="currentColor" stroke-width="2.3" stroke-linejoin="round">' +
            '<polygon points="24,6 40,15 40,33 24,42 8,33 8,15" fill="currentColor" fill-opacity="0.18" />' +
            '<polyline points="8,15 24,24 40,15" />' +
            '<line x1="24" y1="24" x2="24" y2="42" />' +
            "</svg>",
        Cylinder:
            '<svg viewBox="0 0 48 48" fill="none" stroke="currentColor" stroke-width="2.3">' +
            '<ellipse cx="24" cy="12" rx="14" ry="6" fill="currentColor" fill-opacity="0.22" />' +
            '<path d="M10 12V34C10 37.3 16.3 40 24 40C31.7 40 38 37.3 38 34V12" fill="currentColor" fill-opacity="0.14" />' +
            "</svg>",
    };

    function normalizeBaseUrl(raw) {
        const trimmed = String(raw || "").trim();
        if (!trimmed) return "";
        return trimmed.replace(/\/+$/, "");
    }

    function readInitialConfig() {
        const params = new URLSearchParams(window.location.search);
        const queryApi = params.get("api");
        const queryDemo = params.get("demo") === "1";

        const isStaticHost =
            /\.github\.io$/i.test(window.location.hostname) ||
            window.location.protocol === "file:";

        // Khi mở trực tiếp trên Raspberry Pi (3dshapes-detection.online hoặc IP LAN),
        // luôn giao tiếp trực tiếp Same-Origin (không dùng lại link tunnel cũ trong localStorage)!
        if (!isStaticHost && queryApi === null) {
            return {
                apiBase: "",
                isStaticHost: false,
                demoMode: queryDemo,
            };
        }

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

    function wsUrl(path) {
        if (runtimeCfg.apiBase) {
            return runtimeCfg.apiBase.replace(/^http/i, "ws") + path;
        }
        const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
        return proto + "//" + window.location.host + path;
    }

    function resolveSnapshotUrl(rawUrl) {
        const u = String(rawUrl || "").trim();
        if (!u) return "";
        if (/^(data:|blob:|https?:\/\/)/i.test(u)) return u;
        return apiUrl(u.startsWith("/") ? u : "/" + u);
    }

    // ==================================================
    // DOM ELEMENTS
    // ==================================================

    const els = {
        toast: document.getElementById("toast"),

        webBadge: document.getElementById("web-conn-badge"),
        webText: document.getElementById("web-conn-text"),
        latencyTag: document.getElementById("latency-tag"),
        espBadge: document.getElementById("esp32-conn-badge"),
        espText: document.getElementById("esp32-conn-text"),

        btnThemeToggle: document.getElementById("btn-theme-toggle"),
        iconSun: document.getElementById("icon-sun"),
        iconMoon: document.getElementById("icon-moon"),

        authRoleBadge: document.getElementById("auth-role-badge"),
        authRoleText: document.getElementById("auth-role-text"),
        btnLogin: document.getElementById("btn-login"),
        btnLogout: document.getElementById("btn-logout"),
        guestBanner: document.getElementById("guest-banner"),
        btnBannerLogin: document.getElementById("btn-banner-login"),

        btnServerCfg: document.getElementById("btn-server-cfg"),
        btnServerCfgLabel: document.getElementById("btn-server-cfg-label"),
        btnReset: document.getElementById("btn-reset"),

        // Hero & Vision
        heroCard: document.getElementById("hero-card"),
        greetingText: document.getElementById("greeting-text"),
        liveClock: document.getElementById("live-clock"),
        heroHeadline: document.getElementById("hero-headline"),
        heroSummary: document.getElementById("hero-summary"),
        heroSpeedMetric: document.getElementById("hero-speed-metric"),
        detectText: document.getElementById("detect-conn-text"),
        aiPerfMetric: document.getElementById("ai-perf-metric"),
        inTransitMetric: document.getElementById("in-transit-metric"),

        visionCard: document.getElementById("vision-card"),
        detectBadge: document.getElementById("detect-conn-badge"),
        snapshotCountBadge: document.getElementById("snapshot-count-badge"),
        visionConfBadge: document.getElementById("vision-conf-badge"),
        visionVisualArea: document.getElementById("vision-visual-area"),
        visionRadarRing: document.getElementById("vision-radar-ring"),
        visionShapeIcon: document.getElementById("vision-shape-icon"),
        visionSnapBtn: document.getElementById("vision-snap-btn"),
        visionSnapImg: document.getElementById("vision-snap-img"),
        visionSnapCaption: document.getElementById("vision-snap-caption"),
        visionStatusTitle: document.getElementById("vision-status-title"),
        visionStatusSub: document.getElementById("vision-status-sub"),

        // Smart Device Tiles
        modeBadge: document.getElementById("mode-badge"),
        tileConveyor: document.getElementById("tile-conveyor"),
        btnConveyorToggle: document.getElementById("btn-conveyor-toggle"),
        conveyorStatusText: document.getElementById("conveyor-status-text"),
        btnConveyorStart: document.getElementById("btn-conveyor-start"),
        btnConveyorStop: document.getElementById("btn-conveyor-stop"),

        tileDetection: document.getElementById("tile-detection"),
        btnDetectionToggle: document.getElementById("btn-detection-toggle"),
        detectionStatusText: document.getElementById("detection-status-text"),
        btnDetectionStart: document.getElementById("btn-detection-start"),
        btnDetectionStop: document.getElementById("btn-detection-stop"),

        // Breeze Speedometer
        gaugeArc: document.getElementById("gauge-arc"),
        gaugeMaxLabel: document.getElementById("gauge-max-label"),
        speedValue: document.getElementById("speed-value"),
        speedPwmTag: document.getElementById("speed-pwm-tag"),
        speedStateLabel: document.getElementById("speed-state-label"),
        beltStripes: document.getElementById("belt-stripes"),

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

        // Harvest Trays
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
        liveTags: {
            Cube: document.getElementById("live-tag-Cube"),
            Cuboid: document.getElementById("live-tag-Cuboid"),
            Cylinder: document.getElementById("live-tag-Cylinder"),
        },
        snapSlots: {
            Cube: document.getElementById("snap-slot-Cube"),
            Cuboid: document.getElementById("snap-slot-Cuboid"),
            Cylinder: document.getElementById("snap-slot-Cylinder"),
        },
        snapBtns: {
            Cube: document.getElementById("snap-btn-Cube"),
            Cuboid: document.getElementById("snap-btn-Cuboid"),
            Cylinder: document.getElementById("snap-btn-Cylinder"),
        },
        snapImgs: {
            Cube: document.getElementById("snap-img-Cube"),
            Cuboid: document.getElementById("snap-img-Cuboid"),
            Cylinder: document.getElementById("snap-img-Cylinder"),
        },
        snapEmpties: {
            Cube: document.getElementById("snap-empty-Cube"),
            Cuboid: document.getElementById("snap-empty-Cuboid"),
            Cylinder: document.getElementById("snap-empty-Cylinder"),
        },
        snapTitles: {
            Cube: document.getElementById("snap-title-Cube"),
            Cuboid: document.getElementById("snap-title-Cuboid"),
            Cylinder: document.getElementById("snap-title-Cylinder"),
        },
        snapSubs: {
            Cube: document.getElementById("snap-sub-Cube"),
            Cuboid: document.getElementById("snap-sub-Cuboid"),
            Cylinder: document.getElementById("snap-sub-Cylinder"),
        },
        snapViewAllBtns: {
            Cube: document.getElementById("btn-all-snaps-Cube"),
            Cuboid: document.getElementById("btn-all-snaps-Cuboid"),
            Cylinder: document.getElementById("btn-all-snaps-Cylinder"),
        },

        // Full Object Snapshot Gallery
        galleryPanel: document.getElementById("gallery-panel"),
        galleryTotalBadge: document.getElementById("gallery-total-badge"),
        btnGalleryExpand: document.getElementById("btn-gallery-expand"),
        galleryFilterGroup: document.getElementById("gallery-filter-group"),
        snapFilterCounts: {
            all: document.getElementById("snap-cnt-all"),
            Cuboid: document.getElementById("snap-cnt-Cuboid"),
            Cube: document.getElementById("snap-cnt-Cube"),
            Cylinder: document.getElementById("snap-cnt-Cylinder"),
        },
        snapshotGalleryWrap: document.getElementById("snapshot-gallery-wrap"),
        snapshotGallery: document.getElementById("snapshot-gallery"),

        // Cylinders & Complete Activity Timeline
        logTotalBadge: document.getElementById("log-total-badge"),
        lastRawMsg: document.getElementById("last-raw-msg"),
        logKindGroup: document.getElementById("log-kind-group"),
        logKindCounts: {
            all: document.getElementById("log-cnt-all"),
            detect: document.getElementById("log-cnt-detect"),
            push: document.getElementById("log-cnt-push"),
        },
        logShapeSelect: document.getElementById("log-shape-select"),
        btnLogExpand: document.getElementById("btn-log-expand"),
        eventLogContainer: document.getElementById("event-log-container"),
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

        // Login Modal
        loginModal: document.getElementById("login-modal"),
        loginUsername: document.getElementById("login-username"),
        loginPassword: document.getElementById("login-password"),
        btnTogglePw: document.getElementById("btn-toggle-pw"),
        loginDemoHint: document.getElementById("login-demo-hint"),
        loginError: document.getElementById("login-error"),
        btnLoginClose: document.getElementById("btn-login-close"),
        btnLoginCancel: document.getElementById("btn-login-cancel"),
        btnLoginSubmit: document.getElementById("btn-login-submit"),

        // Server Pairing Modal
        serverModal: document.getElementById("server-modal"),
        serverUrlInput: document.getElementById("server-url-input"),
        btnServerClose: document.getElementById("btn-server-close"),
        btnServerDemo: document.getElementById("btn-server-demo"),
        btnServerSave: document.getElementById("btn-server-save"),

        // Reset Confirmation Modal
        resetModal: document.getElementById("reset-modal"),
        btnResetClose: document.getElementById("btn-reset-close"),
        btnResetCancel: document.getElementById("btn-reset-cancel"),
        btnResetConfirm: document.getElementById("btn-reset-confirm"),

        // Snapshot Lightbox Modal
        snapshotModal: document.getElementById("snapshot-modal"),
        snapshotModalTitle: document.getElementById("snapshot-modal-title"),
        snapshotModalMeta: document.getElementById("snapshot-modal-meta"),
        snapshotModalImg: document.getElementById("snapshot-modal-img"),
        btnSnapshotClose: document.getElementById("btn-snapshot-close"),
        lightboxNavBar: document.getElementById("lightbox-nav-bar"),
        btnLightboxPrev: document.getElementById("btn-lightbox-prev"),
        btnLightboxNext: document.getElementById("btn-lightbox-next"),
        snapshotModalCounter: document.getElementById("snapshot-modal-counter"),
    };

    const protectedControls = Array.prototype.slice.call(
        document.querySelectorAll('[data-requires-auth="true"]')
    );
    protectedControls.forEach((btn) => {
        btn.dataset.origTitle = btn.getAttribute("title") || "";
    });

    // ==================================================
    // RUNTIME STATE & OPTIMISTIC LOCKS
    // ==================================================

    const authState = {
        authenticated: false,
        username: null,
        token: "",
    };

    let latestState = null;
    let previousCounts = { Cube: 0, Cuboid: 0, Cylinder: 0 };
    let previousSnapUrls = { Cube: "", Cuboid: "", Cylinder: "" };
    let lastEventId = 0;
    let isFirstRender = true;
    let cylTimers = {};
    let liveTagTimers = {};
    let toastTimer = null;
    let lastVisionIconKey = "";

    // Kho lưu trữ đầy đủ toàn bộ lịch sử log & ảnh của mọi vật thể trên trình duyệt
    const historyStore = {
        batchId: null,
        events: [],
        eventMap: new Map(),
        maxEventId: 0,
        snapshots: [],
        snapMap: new Map(),
        maxSnapSeq: 0,
        syncInFlight: false,
        syncRetryTimer: null,
        initialSynced: false,
        lastSyncAttemptAt: 0,
        snapFilter: "all",
        logKindFilter: "all",
        logShapeFilter: "all",
        galleryExpanded: false,
        logExpanded: false,
        lightboxList: [],
        lightboxIndex: -1,
    };

    const galleryDomState = {
        batchId: null,
        filter: "all",
        count: -1,
        firstKey: "",
        lastKey: "",
    };

    const logDomState = {
        batchId: null,
        kindFilter: "all",
        shapeFilter: "all",
        count: -1,
        firstId: 0,
        lastId: 0,
        firstSnap: "",
    };

    // Giữ trạng thái vừa bấm trên giao diện 900ms để không bị nhấp nháy bởi bản tin đang trên đường về
    const optimisticLocks = {
        runningUntil: 0,
        runningVal: false,
        detectionUntil: 0,
        detectionVal: true,
        levelUntil: 0,
        levelVal: "medium",
    };

    // WebSocket / SSE / Polling transport state
    let wsSocket = null;
    let wsConnected = false;
    let wsReqSeq = 0;
    const wsPendingReqs = {};
    let wsPingTimer = null;
    let wsReconnectTimer = null;
    let wsConnectFallbackTimer = null;
    let wsBackoffMs = 1000;
    let sseSource = null;
    let pollIntervalId = null;

    // Trạng thái mô phỏng phía trình duyệt (dùng trên GitHub Pages khi chưa gắn link Pi)
    const demoSim = {
        batchId: "demo-batch-1",
        counts: { Cube: 0, Cuboid: 0, Cylinder: 0 },
        detectedByShape: { Cube: 0, Cuboid: 0, Cylinder: 0 },
        cylCounts: { 1: 0, 2: 0, 3: 0 },
        currentPwm: DEMO_SPEED_PRESETS.medium,
        configuredPwm: DEMO_SPEED_PRESETS.medium,
        level: "medium",
        running: true,
        detectionEnabled: true,
        vision: {
            stage: "idle",
            shape: null,
            target_cylinder: null,
            confidence: null,
            fps: 25.4,
            inference_ms: 26.2,
            in_transit_count: 0,
            snapshot_url: null,
            last_snapshot_url: null,
            last_snapshot_shape: null,
            last_snapshot_confidence: null,
            last_snapshot_time: null,
        },
        shapeSnapshots: {
            Cuboid: null,
            Cube: null,
            Cylinder: null,
        },
        allSnapshots: [],
        snapSeq: 0,
        snapshotCount: 0,
        activeItem: null,
        activeSnapUrl: null,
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
        }, 2800);
    }

    // ==================================================
    // THEME (DAYLIGHT SKY / AURORA NIGHT) & CLOCK
    // ==================================================

    function applyTheme(theme) {
        const clean = theme === "dark" ? "dark" : "light";
        document.documentElement.setAttribute("data-theme", clean);
        if (els.iconSun && els.iconMoon) {
            els.iconSun.style.display = clean === "dark" ? "" : "none";
            els.iconMoon.style.display = clean === "dark" ? "none" : "";
        }
        try {
            localStorage.setItem(STORAGE_THEME_KEY, clean);
        } catch (_e) {}
    }

    function initTheme() {
        let saved = "";
        try {
            saved = localStorage.getItem(STORAGE_THEME_KEY) || "";
        } catch (_e) {}
        if (saved === "dark" || saved === "light") {
            applyTheme(saved);
        } else {
            applyTheme("light");
        }

        if (els.btnThemeToggle) {
            els.btnThemeToggle.addEventListener("click", function () {
                const cur = document.documentElement.getAttribute("data-theme");
                const next = cur === "dark" ? "light" : "dark";
                applyTheme(next);
                showToast(
                    next === "dark"
                        ? "🌙 Đã chuyển sang giao diện Đêm cực quang"
                        : "☀️ Đã chuyển sang giao diện Bầu trời sáng",
                    false
                );
            });
        }
    }

    function updateClockAndGreeting() {
        const now = new Date();
        const hr = now.getHours();
        let greet = "Xin chào buổi chiều";
        if (hr >= 5 && hr < 11) {
            greet = "Chào buổi sáng tốt lành ☀️";
        } else if (hr >= 11 && hr < 13) {
            greet = "Chào buổi trưa 🌤️";
        } else if (hr >= 13 && hr < 18) {
            greet = "Chào buổi chiều năng suất 👋";
        } else if (hr >= 18 && hr < 22) {
            greet = "Chào buổi tối ấm áp 🌙";
        } else {
            greet = "Chúc ca vận hành thuận lợi ✨";
        }
        if (els.greetingText) {
            els.greetingText.textContent = authState.authenticated
                ? `${greet}, ${authState.username}`
                : greet;
        }

        if (els.liveClock) {
            const days = ["CN", "Th 2", "Th 3", "Th 4", "Th 5", "Th 6", "Th 7"];
            const hh = String(hr).padStart(2, "0");
            const mm = String(now.getMinutes()).padStart(2, "0");
            const dd = String(now.getDate()).padStart(2, "0");
            const mo = String(now.getMonth() + 1).padStart(2, "0");
            els.liveClock.textContent = `${hh}:${mm} • ${days[now.getDay()]}, ${dd}/${mo}`;
        }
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
                els.authRoleBadge.className = "pill pill-operator";
                els.authRoleText.textContent = "Vận hành: " + (authState.username || "Quản trị");
            } else {
                els.authRoleBadge.className = "pill pill-guest";
                els.authRoleText.textContent = "Khách xem";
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

        // Giữ khả năng nhận sự kiện chạm để khi Khách bấm vào công tắc sẽ mở hộp đăng nhập thân thiện
        protectedControls.forEach((btn) => {
            if (isAuth) {
                btn.classList.remove("auth-locked");
                btn.setAttribute("aria-disabled", "false");
                btn.title = btn.dataset.origTitle || "";
            } else {
                btn.classList.add("auth-locked");
                btn.setAttribute("aria-disabled", "true");
                btn.title = "Đăng nhập tài khoản để điều khiển thiết bị này";
            }
        });

        updateClockAndGreeting();
    }

    function openModal(modalEl, focusEl) {
        if (!modalEl) return;
        modalEl.classList.add("open");
        modalEl.setAttribute("aria-hidden", "false");
        if (focusEl) {
            setTimeout(() => focusEl.focus(), 40);
        }
    }

    function closeModal(modalEl) {
        if (!modalEl) return;
        modalEl.classList.remove("open");
        modalEl.setAttribute("aria-hidden", "true");
    }

    function openLoginModal() {
        if (els.loginError) {
            els.loginError.style.display = "none";
            els.loginError.textContent = "";
        }
        if (els.loginDemoHint) {
            els.loginDemoHint.style.display = runtimeCfg.demoMode ? "block" : "none";
        }
        openModal(els.loginModal, els.loginUsername);
    }

    function closeLoginModal() {
        closeModal(els.loginModal);
    }

    function normalizeSnapKey(rawUrl) {
        const u = String(rawUrl || "").trim();
        if (!u) return "";
        if (runtimeCfg.apiBase && u.indexOf(runtimeCfg.apiBase) === 0) {
            const stripped = u.slice(runtimeCfg.apiBase.length);
            return stripped.startsWith("/") ? stripped : "/" + stripped;
        }
        return u;
    }

    function formatLightboxEntryMeta(item) {
        if (item.customTitle || item.customMeta) {
            return {
                title: item.customTitle || "Ảnh chụp vật thể từ Camera AI",
                meta: item.customMeta || "Ảnh chụp tự động khi nhận diện vật thể",
            };
        }
        const viName = SHAPE_VI[item.shape] || item.shape || "Vật thể";
        const seqLabel = item.seq ? ` #${item.seq}` : item.capture_seq ? ` #${item.capture_seq}` : "";
        const confStr =
            item.confidence !== null && item.confidence !== undefined
                ? ` • Độ tin cậy ${Math.round(Number(item.confidence) * 100)}%`
                : "";
        const trayStr =
            item.conveyor_running === false
                ? " • Băng tải đang dừng"
                : item.target_cylinder
                ? ` • Khay số ${item.target_cylinder}`
                : "";
        const timeStr = item.time ? `Chụp lúc ${item.time}` : "Ảnh chụp trực tiếp";
        return {
            title: `Ảnh chụp vật thể${seqLabel}: ${viName}`,
            meta: timeStr + confStr + trayStr,
        };
    }

    function renderLightboxCurrent() {
        const list = historyStore.lightboxList;
        const idx = historyStore.lightboxIndex;
        if (!list.length || idx < 0 || idx >= list.length || !els.snapshotModalImg) return;
        const item = list[idx];
        const cleanUrl = resolveSnapshotUrl(item.url);
        if (!cleanUrl) return;

        els.snapshotModalImg.src = cleanUrl;
        const info = formatLightboxEntryMeta(item);
        if (els.snapshotModalTitle) {
            els.snapshotModalTitle.textContent = info.title;
        }
        if (els.snapshotModalMeta) {
            els.snapshotModalMeta.textContent = info.meta;
        }
        if (els.lightboxNavBar) {
            if (list.length > 1) {
                els.lightboxNavBar.style.display = "flex";
                if (els.snapshotModalCounter) {
                    els.snapshotModalCounter.textContent = `Ảnh ${idx + 1} / ${list.length}`;
                }
                if (els.btnLightboxPrev) {
                    els.btnLightboxPrev.disabled = idx <= 0;
                }
                if (els.btnLightboxNext) {
                    els.btnLightboxNext.disabled = idx >= list.length - 1;
                }
            } else {
                els.lightboxNavBar.style.display = "none";
            }
        }
    }

    function stepLightbox(delta) {
        if (!els.snapshotModal || !els.snapshotModal.classList.contains("open")) return;
        const nextIdx = historyStore.lightboxIndex + delta;
        if (nextIdx < 0 || nextIdx >= historyStore.lightboxList.length) return;
        historyStore.lightboxIndex = nextIdx;
        renderLightboxCurrent();
    }

    function openSnapshotModal(url, titleText, metaText, contextList) {
        const cleanUrl = resolveSnapshotUrl(url);
        if (!cleanUrl || !els.snapshotModal || !els.snapshotModalImg) return;

        const targetKey = normalizeSnapKey(url) || cleanUrl;
        const baseList =
            Array.isArray(contextList) && contextList.length > 0
                ? contextList.slice()
                : historyStore.snapshots.slice();

        let foundIdx = -1;
        for (let i = 0; i < baseList.length; i++) {
            const k = normalizeSnapKey(baseList[i].url) || resolveSnapshotUrl(baseList[i].url);
            if (k === targetKey || resolveSnapshotUrl(baseList[i].url) === cleanUrl) {
                foundIdx = i;
                break;
            }
        }

        if (foundIdx === -1) {
            baseList.unshift({
                url: cleanUrl,
                customTitle: titleText,
                customMeta: metaText,
            });
            foundIdx = 0;
        }

        historyStore.lightboxList = baseList;
        historyStore.lightboxIndex = foundIdx;
        renderLightboxCurrent();
        openModal(els.snapshotModal, els.btnSnapshotClose);
    }

    function setImgSrcNoFlicker(imgEl, url) {
        if (!imgEl) return;
        if (!url) {
            if (imgEl.dataset.currentUrl) {
                imgEl.dataset.currentUrl = "";
                imgEl.removeAttribute("src");
            }
            return;
        }
        if (imgEl.dataset.currentUrl !== url) {
            imgEl.dataset.currentUrl = url;
            imgEl.src = url;
        }
    }

    function savePersistedAuth(token, username) {
        const record = JSON.stringify({
            token: token,
            username: username || "Người vận hành",
            expiresAt: Date.now() + AUTH_LOCAL_TTL_MS,
        });
        try {
            localStorage.setItem(STORAGE_AUTH_SESSION_KEY, record);
        } catch (_e) {}
        try {
            sessionStorage.setItem(STORAGE_TOKEN_KEY, token);
        } catch (_e) {}
    }

    function loadPersistedAuth() {
        try {
            const raw = localStorage.getItem(STORAGE_AUTH_SESSION_KEY);
            if (raw) {
                const parsed = JSON.parse(raw);
                if (
                    parsed &&
                    parsed.token &&
                    parsed.token !== "demo-session" &&
                    (!parsed.expiresAt || parsed.expiresAt > Date.now())
                ) {
                    return {
                        token: String(parsed.token),
                        username: String(parsed.username || "Người vận hành"),
                    };
                }
            }
        } catch (_e) {}

        try {
            const legacyTok = sessionStorage.getItem(STORAGE_TOKEN_KEY) || "";
            if (legacyTok && legacyTok !== "demo-session") {
                return { token: legacyTok, username: "Người vận hành" };
            }
        } catch (_e) {}

        return null;
    }

    function setLoggedOutState() {
        authState.authenticated = false;
        authState.username = null;
        authState.token = "";
        try {
            localStorage.removeItem(STORAGE_AUTH_SESSION_KEY);
            localStorage.removeItem(STORAGE_DEMO_USER_KEY);
        } catch (_e) {}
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
            errMsg || "Phiên đăng nhập đã hết hạn — Vui lòng đăng nhập lại",
            true
        );
    }

    function requireAuthOrPrompt() {
        if (authState.authenticated && authState.token) return true;
        openLoginModal();
        showToast("Hãy đăng nhập để mở khóa công tắc điều khiển", false);
        return false;
    }

    async function restoreAuthSession() {
        if (runtimeCfg.demoMode) {
            let savedUser = "";
            try {
                savedUser =
                    localStorage.getItem(STORAGE_DEMO_USER_KEY) ||
                    sessionStorage.getItem(STORAGE_DEMO_USER_KEY) ||
                    "";
            } catch (_e) {}
            if (savedUser) {
                authState.authenticated = true;
                authState.username = savedUser;
                authState.token = "demo-session";
            }
            applyAuthUI();
            return;
        }

        const saved = loadPersistedAuth();
        if (!saved || !saved.token) {
            applyAuthUI();
            return;
        }

        // Khôi phục tức thì ngay khi tải lại trang (0ms) để người dùng thao tác ngay không bị hỏi lại
        authState.authenticated = true;
        authState.username = saved.username;
        authState.token = saved.token;
        applyAuthUI();

        try {
            // Luôn gửi kèm Authorization: Bearer để tương thích 100% với cả server.py bản cũ lẫn bản mới trên Pi
            const res = await fetch(apiUrl("/api/auth/me"), {
                cache: "no-store",
                headers: { Authorization: "Bearer " + saved.token },
            });
            if (res.status === 401) {
                setLoggedOutState();
                return;
            }
            if (!res.ok) {
                return;
            }
            const data = await res.json();
            if (data && data.authenticated && data.user) {
                authState.authenticated = true;
                authState.username = data.user.username || saved.username;
                authState.token = saved.token;
                savePersistedAuth(authState.token, authState.username);
                applyAuthUI();
            } else if (data && data.authenticated === false) {
                setLoggedOutState();
            }
        } catch (_err) {
            // Mạng chập chờn lúc vừa F5 -> giữ nguyên phiên đăng nhập hiện có, không tự ý đăng xuất
        }
    }

    async function handleLoginSubmit(evt) {
        if (evt && typeof evt.preventDefault === "function") {
            evt.preventDefault();
        }
        const username = String(els.loginUsername ? els.loginUsername.value : "").trim();
        const password = String(els.loginPassword ? els.loginPassword.value : "");

        if (runtimeCfg.demoMode) {
            const demoLabel = username || "Người vận hành";
            authState.authenticated = true;
            authState.username = demoLabel;
            authState.token = "demo-session";
            try {
                localStorage.setItem(STORAGE_DEMO_USER_KEY, demoLabel);
                sessionStorage.setItem(STORAGE_DEMO_USER_KEY, demoLabel);
            } catch (_e) {}
            if (els.loginPassword) els.loginPassword.value = "";
            applyAuthUI();
            closeLoginModal();
            showToast("✨ Đã mở khóa điều khiển chế độ Demo trực quan", false);
            return;
        }

        if (!username || !password) {
            if (els.loginError) {
                els.loginError.textContent = "Vui lòng nhập đầy đủ tên tài khoản và mật khẩu.";
                els.loginError.style.display = "block";
            }
            return;
        }

        if (els.btnLoginSubmit) {
            els.btnLoginSubmit.disabled = true;
            els.btnLoginSubmit.textContent = "Đang xác thực...";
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
                            "Web Server trên Raspberry Pi đang ở bản cũ. Hãy đồng bộ thư mục web mới lên Pi rồi chạy lại!";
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
            savePersistedAuth(authState.token, authState.username);
            if (els.loginPassword) els.loginPassword.value = "";
            applyAuthUI();
            closeLoginModal();
            showToast("✨ Xin chào " + authState.username + " — Đã mở khóa điều khiển!", false);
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
                    headers: {
                        "Content-Type": "application/json",
                        Authorization: "Bearer " + currentToken,
                    },
                    body: JSON.stringify({ token: currentToken }),
                });
            } catch (_err) {}
        }

        showToast("Đã đăng xuất — Chuyển về chế độ Khách xem", false);
    }

    // ==================================================
    // STATUS, WEATHER ATMOSPHERE & SMART-HOME RENDERING
    // ==================================================

    function setWebConnectionStatus(state, transportLabel) {
        if (!els.webBadge || !els.webText) return;
        els.webBadge.className = "pill";
        if (state === "online") {
            els.webBadge.classList.add("pill-online");
            els.webText.textContent = transportLabel || "Trực tuyến";
        } else if (state === "demo") {
            els.webBadge.classList.add("pill-virtual");
            els.webText.textContent = "Chế độ Demo";
            if (els.latencyTag) els.latencyTag.style.display = "none";
        } else if (state === "connecting") {
            els.webBadge.classList.add("pill-connecting");
            els.webText.textContent = "Đang kết nối...";
        } else {
            els.webBadge.classList.add("pill-offline");
            els.webText.textContent = "Mất kết nối";
            if (els.latencyTag) els.latencyTag.style.display = "none";
        }
    }

    function updateLatencyBadge(rttMs) {
        if (!els.latencyTag) return;
        els.latencyTag.textContent = rttMs + " ms";
        els.latencyTag.style.display = "";
    }

    function triggerPulse(element, className, durationMs) {
        if (!element) return;
        element.classList.remove(className);
        void element.offsetWidth;
        element.classList.add(className);
        setTimeout(() => element.classList.remove(className), durationMs);
    }

    function flashShapeLiveTag(shape, text, durationMs) {
        const tagEl = els.liveTags[shape];
        const cardEl = els.cards[shape];
        if (!tagEl) return;
        tagEl.textContent = text;
        if (cardEl) cardEl.classList.add("in-transit");
        if (liveTagTimers[shape]) clearTimeout(liveTagTimers[shape]);
        liveTagTimers[shape] = setTimeout(() => {
            tagEl.textContent = "";
            if (cardEl) cardEl.classList.remove("in-transit");
        }, durationMs);
    }

    function flashCylinder(cylIndex) {
        const box = els.cylBoxes[cylIndex];
        const lamp = els.cylLamps[cylIndex];
        if (!box || !lamp) return;

        box.classList.add("active-push");
        lamp.textContent = "Đang đón hàng!";

        if (cylTimers[cylIndex]) {
            clearTimeout(cylTimers[cylIndex]);
        }
        cylTimers[cylIndex] = setTimeout(() => {
            box.classList.remove("active-push");
            lamp.textContent = "Sẵn sàng";
        }, 1200);
    }

    function setActivePresetButton(level) {
        ["slow", "medium", "fast"].forEach((key) => {
            const btn = els.presetBtns[key];
            if (!btn) return;
            btn.classList.toggle("active", key === level);
        });
    }

    function setVisionIcon(key) {
        const iconKey = VISION_ICONS[key] ? key : "idle";
        if (iconKey === lastVisionIconKey || !els.visionShapeIcon) return;
        lastVisionIconKey = iconKey;
        els.visionShapeIcon.innerHTML = VISION_ICONS[iconKey];
    }

    function applyOptimisticOverrides(rawState) {
        const now = Date.now();
        const state = Object.assign({}, rawState);
        state.conveyor = Object.assign({}, rawState.conveyor || {});

        if (now < optimisticLocks.runningUntil) {
            if (Boolean(state.conveyor.running) === optimisticLocks.runningVal) {
                optimisticLocks.runningUntil = 0;
            } else {
                state.conveyor.running = optimisticLocks.runningVal;
                state.conveyor.mode = optimisticLocks.runningVal ? "automatic" : "stopped";
            }
        }

        if (now < optimisticLocks.detectionUntil) {
            const srvDet =
                state.detection && typeof state.detection.enabled === "boolean"
                    ? state.detection.enabled
                    : Boolean(state.detection_enabled);
            if (srvDet === optimisticLocks.detectionVal) {
                optimisticLocks.detectionUntil = 0;
            } else {
                state.detection = { enabled: optimisticLocks.detectionVal };
                state.detection_enabled = optimisticLocks.detectionVal;
            }
        }

        if (now < optimisticLocks.levelUntil) {
            if (state.conveyor.level === optimisticLocks.levelVal) {
                optimisticLocks.levelUntil = 0;
            } else {
                const p = DEMO_SPEED_PRESETS[optimisticLocks.levelVal] || 65;
                state.conveyor.level = optimisticLocks.levelVal;
                state.conveyor.target_percent = p;
                state.conveyor.target_ms = pwmToMs(p);
            }
        }

        return state;
    }

    function renderState(incomingState, opts) {
        if (!incomingState) return;
        const isOptimistic = Boolean(opts && opts.optimistic);
        if (!isOptimistic) {
            latestState = incomingState;
        }
        const state = isOptimistic ? incomingState : applyOptimisticOverrides(incomingState);

        // 1. Trạng thái mạch điều khiển ESP32
        if (state.esp32_connected && state.esp32_virtual) {
            els.espBadge.className = "pill pill-virtual";
            els.espText.textContent = "Mạch: Giả lập thông minh";
        } else if (state.esp32_connected) {
            els.espBadge.className = "pill pill-online";
            els.espText.textContent = "Mạch: Đã kết nối USB";
        } else {
            els.espBadge.className = "pill pill-offline";
            els.espText.textContent = "Mạch: Chờ tín hiệu";
        }

        // 2. Trạng thái nhận diện AI & Băng tải
        const detectionEnabled =
            state.detection && typeof state.detection.enabled === "boolean"
                ? state.detection.enabled
                : typeof state.detection_enabled === "boolean"
                ? state.detection_enabled
                : true;

        const conveyor = state.conveyor || {};
        const speedPct = Math.max(0, Math.min(100, Number(conveyor.speed_percent || 0)));
        const targetPct = Number(conveyor.target_percent || 65);
        const speedMs = Number(conveyor.speed_ms || 0);
        const maxMs = Number(conveyor.max_speed_ms || 0.20);
        const levelKey = conveyor.level || "medium";
        const levelVi = LEVEL_VI[levelKey] || "Tiêu chuẩn";
        const levelEn = LEVEL_EN[levelKey] || "Medium";
        const conveyorRunning = Boolean(conveyor.running);

        // 3. Cập nhật 2 Công tắc Nhà thông minh (Tiles)
        if (els.tileConveyor) {
            els.tileConveyor.className =
                "device-tile " + (conveyorRunning ? "is-on-emerald" : "is-off");
        }
        if (els.btnConveyorToggle) {
            els.btnConveyorToggle.classList.toggle("is-on", conveyorRunning);
            els.btnConveyorToggle.setAttribute("aria-pressed", String(conveyorRunning));
        }
        if (els.btnConveyorStart) {
            els.btnConveyorStart.classList.toggle("is-current", conveyorRunning);
        }
        if (els.btnConveyorStop) {
            els.btnConveyorStop.classList.toggle("is-current", !conveyorRunning);
        }
        if (els.conveyorStatusText) {
            if (conveyorRunning) {
                els.conveyorStatusText.textContent = `Đang chạy • ${levelVi}`;
            } else if (speedPct > 0.2) {
                els.conveyorStatusText.textContent = "Đang giảm tốc êm...";
            } else {
                els.conveyorStatusText.textContent = "Đang nghỉ";
            }
        }

        if (els.tileDetection) {
            els.tileDetection.className =
                "device-tile " + (detectionEnabled ? "is-on-violet" : "is-paused-amber");
        }
        if (els.btnDetectionToggle) {
            els.btnDetectionToggle.classList.toggle("is-on", detectionEnabled);
            els.btnDetectionToggle.setAttribute("aria-pressed", String(detectionEnabled));
        }
        if (els.btnDetectionStart) {
            els.btnDetectionStart.classList.toggle("is-current", detectionEnabled);
        }
        if (els.btnDetectionStop) {
            els.btnDetectionStop.classList.toggle("is-current", !detectionEnabled);
        }
        if (els.detectionStatusText) {
            if (detectionEnabled) {
                els.detectionStatusText.textContent = conveyorRunning
                    ? "Đang quan sát tự động"
                    : "Đang quan sát (Băng dừng)";
            } else {
                els.detectionStatusText.textContent = conveyorRunning
                    ? "Tạm nghỉ (Băng vẫn chạy)"
                    : "Đang tạm nghỉ";
            }
        }

        // 4. Đồng hồ vận tốc & 3 mức tốc độ
        if (state.presets) {
            ["slow", "medium", "fast"].forEach((k) => {
                if (state.presets[k] && els.presetMsLabels[k]) {
                    els.presetMsLabels[k].textContent =
                        Number(state.presets[k].speed_ms).toFixed(2) + " m/s";
                }
            });
        }

        els.speedValue.textContent = speedMs.toFixed(2);
        els.gaugeMaxLabel.textContent = maxMs.toFixed(2) + " m/s";
        if (els.heroSpeedMetric) {
            els.heroSpeedMetric.textContent = conveyorRunning
                ? `${speedMs.toFixed(2)} m/s (${levelVi})`
                : "Đang dừng";
        }

        const ratio = maxMs > 0 ? Math.max(0, Math.min(1, speedMs / maxMs)) : 0;
        const dashOffset = GAUGE_ARC_LENGTH * (1 - ratio);
        els.gaugeArc.style.strokeDashoffset = dashOffset.toFixed(2);

        els.speedPwmTag.textContent = `${levelVi} (${levelEn}) • ${Math.round(speedPct)}%`;
        setActivePresetButton(levelKey);

        if (conveyorRunning || speedPct > 0.2) {
            els.modeBadge.className = "state-pill state-running";
            els.modeBadge.textContent = conveyorRunning ? "Đang hoạt động" : "Đang dừng êm...";
        } else {
            els.modeBadge.className = "state-pill state-stopped";
            els.modeBadge.textContent = "Đang nghỉ";
        }

        if (!conveyorRunning && speedPct <= 0.2) {
            els.speedStateLabel.textContent = `Đang nghỉ • Đã chọn sẵn mức ${levelVi} (${targetPct}% PWM)`;
            els.beltStripes.style.animationPlayState = "paused";
        } else if (!conveyorRunning && speedPct > 0.2) {
            els.speedStateLabel.textContent = "Đang giảm tốc nhẹ nhàng về 0 m/s...";
            const animDuration = Math.max(0.24, 1.5 - (speedPct / 100) * 1.2);
            els.beltStripes.style.animationDuration = animDuration.toFixed(2) + "s";
            els.beltStripes.style.animationPlayState = "running";
        } else {
            if (Math.abs(speedPct - targetPct) <= 1.5) {
                els.speedStateLabel.textContent = detectionEnabled
                    ? `Đang lướt ổn định ở mức ${levelVi}`
                    : "Băng tải đang chạy tự do (Mắt thần AI tạm nghỉ)";
            } else if (speedPct < targetPct) {
                els.speedStateLabel.textContent = `Đang tăng tốc êm lên mức ${levelVi}...`;
            } else {
                els.speedStateLabel.textContent = `Đang điều chỉnh tốc độ về mức ${levelVi}...`;
            }
            const animDuration = Math.max(0.24, 1.5 - (speedPct / 100) * 1.2);
            els.beltStripes.style.animationDuration = animDuration.toFixed(2) + "s";
            els.beltStripes.style.animationPlayState = "running";
        }

        // 5. Góc nhìn Camera AI & Khí quyển Hero (Weather-style Atmosphere)
        const vision = state.vision || {};
        const vStage = !detectionEnabled ? "paused" : vision.stage || "idle";
        const vShape = vision.shape;
        const vShapeVi = vShape ? SHAPE_VI[vShape] || vShape : "";
        const vConfPct =
            vision.confidence !== null && vision.confidence !== undefined
                ? Math.round(Number(vision.confidence) * 100)
                : null;
        const vTargetCyl = vision.target_cylinder;
        const inTransit = Number(vision.in_transit_count || 0);

        if (els.detectText) {
            els.detectText.textContent = detectionEnabled ? "Đang quan sát" : "Đang tạm nghỉ";
        }
        if (els.detectBadge) {
            els.detectBadge.className =
                "vision-dot " + (detectionEnabled ? "dot-online" : "dot-paused");
        }
        if (els.aiPerfMetric) {
            if (vision.fps && Number(vision.fps) > 0) {
                els.aiPerfMetric.textContent =
                    `${Number(vision.fps).toFixed(0)} FPS` +
                    (vision.inference_ms ? ` • ${ Math.round(Number(vision.inference_ms)) } ms` : "");
            } else {
                els.aiPerfMetric.textContent = detectionEnabled ? "Sẵn sàng" : "Tạm nghỉ";
            }
        }
        if (els.inTransitMetric) {
            els.inTransitMetric.textContent =
                inTransit > 0 ? `${inTransit} vật đang tới khay` : "Trống thoáng";
        }

        if (els.visionCard) {
            els.visionCard.className = "vision-widget stage-" + vStage;
        }

        // Kho lưu trữ ảnh snapshot trên Pi (Tối đa 10.000 ảnh)
        if (els.snapshotCountBadge) {
            const snapStore = state.snapshot_storage || {};
            const curCount = Number(snapStore.count || 0);
            const maxCount = Number(snapStore.max || 10000);
            els.snapshotCountBadge.textContent = `${curCount.toLocaleString("vi-VN")} / ${maxCount.toLocaleString("vi-VN")} ảnh`;
        }

        const liveSnapUrl = resolveSnapshotUrl(vision.snapshot_url || vision.last_snapshot_url);
        const showVisionPhoto = Boolean(liveSnapUrl && vStage !== "paused");

        if (els.visionVisualArea) {
            els.visionVisualArea.classList.toggle("has-snapshot", showVisionPhoto);
        }
        if (els.visionRadarRing) {
            els.visionRadarRing.style.display = showVisionPhoto ? "none" : "";
        }
        if (els.visionShapeIcon) {
            els.visionShapeIcon.style.display = showVisionPhoto ? "none" : "";
        }
        if (els.visionSnapBtn && els.visionSnapImg) {
            if (showVisionPhoto) {
                setImgSrcNoFlicker(els.visionSnapImg, liveSnapUrl);
                els.visionSnapBtn.style.display = "";
                const snapShapeKey =
                    vStage === "confirmed" && vShape
                        ? vShape
                        : vision.last_snapshot_shape || vShape || "";
                const snapShapeVi = SHAPE_VI[snapShapeKey] || snapShapeKey || "Vật thể";
                const snapConfVal =
                    vStage === "confirmed" && vConfPct !== null
                        ? vConfPct
                        : vision.last_snapshot_confidence !== null &&
                          vision.last_snapshot_confidence !== undefined
                        ? Math.round(Number(vision.last_snapshot_confidence) * 100)
                        : null;
                const snapTimeStr = vision.last_snapshot_time || "";
                let captionStr = "";
                if (vStage === "scanning" && vShapeVi) {
                    captionStr = `🔍 Đang khóa mục tiêu: ${vShapeVi}...`;
                } else if (vStage === "confirmed") {
                    captionStr =
                        `📸 Vừa chụp: ${snapShapeVi}` + (snapConfVal ? ` • ${snapConfVal}%` : "");
                } else {
                    captionStr =
                        `Ảnh gần nhất: ${snapShapeVi}` + (snapTimeStr ? ` • ${snapTimeStr}` : "");
                }
                if (els.visionSnapCaption) {
                    els.visionSnapCaption.textContent = captionStr;
                }
                els.visionSnapBtn.dataset.snapUrl = liveSnapUrl;
                els.visionSnapBtn.dataset.snapTitle = `Camera AI: ${snapShapeVi}`;
                els.visionSnapBtn.dataset.snapMeta =
                    (snapTimeStr ? `Chụp lúc ${snapTimeStr}` : "Ảnh chụp trực tiếp") +
                    (snapConfVal ? ` • Độ tin cậy ${snapConfVal}%` : "");
            } else {
                els.visionSnapBtn.style.display = "none";
                els.visionSnapBtn.dataset.snapUrl = "";
                setImgSrcNoFlicker(els.visionSnapImg, "");
            }
        }

        if (vStage === "paused") {
            setVisionIcon("paused");
            els.visionConfBadge.textContent = "Tạm nghỉ";
            els.visionStatusTitle.textContent = "Mắt thần AI đang tạm nghỉ";
            els.visionStatusSub.textContent = conveyorRunning
                ? "Băng tải vẫn vận hành bình thường theo ý bạn"
                : "Bật lại Mắt thần AI để Camera bắt đầu nhận diện";
        } else if (vStage === "confirmed" && vShape) {
            setVisionIcon(vShape);
            els.visionConfBadge.textContent = vConfPct ? `${vConfPct}% chính xác` : "Đã xác nhận";
            els.visionStatusTitle.textContent = `Đã nhận diện: ${vShapeVi}!`;
            els.visionStatusSub.textContent = conveyorRunning
                ? vTargetCyl
                    ? `Đang chuyển nhịp nhàng về Khay số ${vTargetCyl}`
                    : "Đã gửi lệnh phân loại xuống băng tải"
                : `Băng tải đang dừng • Bật băng để đưa về Khay số ${vTargetCyl || 1}`;
            if (!isFirstRender) {
                flashShapeLiveTag(
                    vShape,
                    conveyorRunning
                        ? `→ Đang đi về Khay ${vTargetCyl || ""}`
                        : "👁️ Đang dưới Camera",
                    2400
                );
            }
        } else if (vStage === "scanning" && vShape) {
            setVisionIcon(vShape);
            els.visionConfBadge.textContent = vConfPct ? `Đang quét ${vConfPct}%` : "Đang quét...";
            els.visionStatusTitle.textContent = `Phát hiện ${vShapeVi}...`;
            els.visionStatusSub.textContent = "Đang giữ nhịp xác nhận hình khối 3D";
        } else {
            setVisionIcon("idle");
            els.visionConfBadge.textContent = "Trực tiếp";
            els.visionStatusTitle.textContent = "Đang quan sát vùng nhận diện";
            els.visionStatusSub.textContent = conveyorRunning
                ? "Đặt khối 3D lên băng tải để phân loại tự động"
                : "Băng tải đang dừng • Đưa vật vào dưới Camera vẫn nhận diện ngay";
        }

        // Cập nhật câu chào và bầu không khí tổng thể trên Hero Card
        if (els.heroCard && els.heroHeadline && els.heroSummary) {
            if (vStage === "confirmed" && vShape) {
                els.heroCard.className = "hero-card mood-detect";
                els.heroHeadline.textContent = conveyorRunning
                    ? `Vừa phát hiện ${vShapeVi}!`
                    : `Nhận diện ${vShapeVi} (Băng đang dừng)`;
                els.heroSummary.textContent = conveyorRunning
                    ? `Mắt thần AI đã nhận diện ${vShapeVi}` +
                      (vConfPct ? ` với độ tin cậy ${vConfPct}%` : "") +
                      ` và điều phối cánh tay Khay số ${vTargetCyl || 1} sẵn sàng đón hàng.`
                    : `Camera AI vẫn làm việc trực tiếp và nhận ra ${vShapeVi}` +
                      (vConfPct ? ` (${vConfPct}%)` : "") +
                      `. Nếu bật băng tải ngay lúc này, vật sẽ được đưa về Khay số ${vTargetCyl || 1}.`;
            } else if (vStage === "scanning" && vShape) {
                els.heroCard.className = "hero-card mood-detect";
                els.heroHeadline.textContent = `Đang ngắm nhìn ${vShapeVi}...`;
                els.heroSummary.textContent =
                    "Một vật thể mới vừa lọt vào khung hình Camera Pi 5 — hệ thống đang khóa mục tiêu trong tích tắc.";
            } else if (conveyorRunning && detectionEnabled) {
                els.heroCard.className = "hero-card mood-active";
                els.heroHeadline.textContent = "Mọi thứ đang vận hành nhịp nhàng";
                els.heroSummary.textContent =
                    `Băng tải đang trôi êm ở chế độ ${levelVi} (${speedMs.toFixed(2)} m/s), ` +
                    "Camera AI đang mở và sẵn sàng phân loại từng vật phẩm.";
            } else if (conveyorRunning && !detectionEnabled) {
                els.heroCard.className = "hero-card mood-manual";
                els.heroHeadline.textContent = "Băng tải đang chạy tự do";
                els.heroSummary.textContent =
                    "Nhận diện AI đang tạm nghỉ theo lựa chọn của bạn — vật phẩm trên băng sẽ đi thẳng mà không kích hoạt xilanh.";
            } else if (!conveyorRunning && detectionEnabled) {
                els.heroCard.className = "hero-card mood-calm";
                els.heroHeadline.textContent = "Băng tải đang dừng • Camera AI vẫn mở";
                els.heroSummary.textContent =
                    "Mắt thần AI vẫn đang nhận diện trực tiếp dưới ống kính. Bạn có thể đưa khối 3D vào kiểm tra ngay hoặc bật băng tải để phân loại.";
            } else {
                els.heroCard.className = "hero-card mood-calm";
                els.heroHeadline.textContent = "Hệ thống đang nghỉ ngơi";
                els.heroSummary.textContent =
                    "Cả băng tải và Mắt thần AI đều đang tạm dừng. Chạm nhẹ vào công tắc bên dưới bất cứ lúc nào để hoạt động lại.";
            }
        }

        // 6. Bộ đếm sản lượng từng Khay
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

        const shapeSnaps = state.shape_snapshots || {};
        const detectedByShape = (vision && vision.detected_by_shape) || {};

        SHAPES.forEach((shape) => {
            const val = counts[shape] || 0;
            const sharePct = total > 0 ? Math.round((val / total) * 100) : 0;
            const shapeViLabel = SHAPE_VI[shape] || shape;

            els.counts[shape].textContent = String(val);
            els.bars[shape].style.width = sharePct + "%";
            if (els.shares[shape]) {
                els.shares[shape].textContent =
                    total > 0 ? `Chiếm ${sharePct}% mẻ hàng` : "Chưa có vật phẩm";
            }

            if (shapeToCyl[shape]) {
                els.trays[shape].textContent = "Khay số " + shapeToCyl[shape];
            }

            // Hiển thị ảnh snapshot tương ứng trực tiếp với từng loại vật thể
            const snapRec = shapeSnaps[shape];
            const shapeSnapUrl = snapRec && snapRec.url ? resolveSnapshotUrl(snapRec.url) : "";
            const slotEl = els.snapSlots[shape];
            const btnEl = els.snapBtns[shape];
            const imgEl = els.snapImgs[shape];
            const emptyEl = els.snapEmpties[shape];
            const titleEl = els.snapTitles[shape];
            const subEl = els.snapSubs[shape];

            if (shapeSnapUrl) {
                if (slotEl) slotEl.classList.add("has-photo");
                if (imgEl) {
                    setImgSrcNoFlicker(imgEl, shapeSnapUrl);
                    imgEl.style.display = "";
                }
                if (emptyEl) emptyEl.style.display = "none";
                const confLabel =
                    snapRec.confidence !== null && snapRec.confidence !== undefined
                        ? `${Math.round(Number(snapRec.confidence) * 100)}%`
                        : "";
                const timeLabel = snapRec.time ? `Lúc ${snapRec.time}` : "Vừa chụp";
                const capSeq = Number(snapRec.capture_seq || detectedByShape[shape] || 0);
                const seqSuffix = capSeq > 0 ? ` #${capSeq}` : "";
                if (titleEl) {
                    titleEl.textContent = `Ảnh chụp ${shapeViLabel}${seqSuffix}`;
                }
                if (subEl) {
                    subEl.textContent =
                        timeLabel +
                        (confLabel ? ` • Tin cậy ${confLabel}` : "") +
                        " • Chạm để xem lớn";
                }
                if (btnEl) {
                    btnEl.disabled = false;
                    btnEl.dataset.snapUrl = shapeSnapUrl;
                    btnEl.dataset.snapTitle = `Ảnh chụp: ${shapeViLabel}${seqSuffix}`;
                    btnEl.dataset.snapMeta =
                        timeLabel + (confLabel ? ` • Độ tin cậy ${confLabel}` : "");
                }
                if (!isFirstRender && shapeSnapUrl !== previousSnapUrls[shape]) {
                    triggerPulse(els.cards[shape], "pulse", 950);
                    triggerPulse(slotEl, "snap-flash", 1100);
                }
            } else {
                if (slotEl) slotEl.classList.remove("has-photo", "snap-flash");
                if (imgEl) {
                    imgEl.style.display = "none";
                    setImgSrcNoFlicker(imgEl, "");
                }
                if (emptyEl) emptyEl.style.display = "";
                if (titleEl) titleEl.textContent = "Chưa có ảnh chụp";
                if (subEl) subEl.textContent = `Tự động chụp & đẩy lên khi nhận diện ${shapeViLabel.toLowerCase()}`;
                if (btnEl) {
                    btnEl.disabled = true;
                    btnEl.dataset.snapUrl = "";
                }
            }
            previousSnapUrls[shape] = shapeSnapUrl;

            if (!isFirstRender && val > (previousCounts[shape] || 0)) {
                triggerPulse(els.cards[shape], "pulse", 950);
                flashShapeLiveTag(shape, "✓ Vừa vào khay!", 1800);
            }
            previousCounts[shape] = val;
        });

        // 7. Cánh tay khí nén, Kho Ảnh Toàn Bộ Vật Thể & Toàn Bộ Nhật Ký
        els.lastRawMsg.textContent = state.last_cylinder_message || "Đang chờ hoạt động mới";

        for (let i = 1; i <= 3; i++) {
            const cData = cylinders["xilanh" + i] || {};
            const mapped = cData.mapped_class;
            els.cylClasses[i].textContent = SHAPE_VI[mapped] || mapped || "--";
            els.cylCounts[i].textContent = String(cData.push_count || 0);
        }

        const recentEvents = state.recent_events || [];
        if (recentEvents.length > 0) {
            const newest = recentEvents[0];
            if (!isFirstRender && newest.id > lastEventId) {
                if (newest.kind !== "detect" && Array.isArray(newest.cylinders)) {
                    newest.cylinders.forEach((cylIdx) => flashCylinder(cylIdx));
                }
            }
            if (newest.id > lastEventId) {
                lastEventId = newest.id;
            }
        }

        syncHistoryFromState(state);
        renderHistoryViews();

        isFirstRender = false;
    }

    // ==================================================
    // FULL OBJECT LOG & SNAPSHOT GALLERY ENGINE (100% HISTORY)
    // ==================================================

    function clearClientHistory(newBatchId) {
        historyStore.batchId = newBatchId || null;
        historyStore.events = [];
        historyStore.eventMap.clear();
        historyStore.maxEventId = 0;
        historyStore.snapshots = [];
        historyStore.snapMap.clear();
        historyStore.maxSnapSeq = 0;
        lastEventId = 0;
        galleryDomState.count = -1;
        logDomState.count = -1;
    }

    function compareSnapshotsDesc(a, b) {
        const seqA = Number(a.seq || 0);
        const seqB = Number(b.seq || 0);
        if (seqA > 0 && seqB > 0 && seqA !== seqB) {
            return seqB - seqA;
        }
        const tsA = Number(a.timestamp || 0);
        const tsB = Number(b.timestamp || 0);
        if (tsA && tsB && tsA !== tsB) {
            return tsB - tsA;
        }
        return String(b.key || "").localeCompare(String(a.key || ""));
    }

    function ingestSnapshots(list) {
        if (!Array.isArray(list) || list.length === 0) return false;
        let added = false;
        let changed = false;

        for (let i = 0; i < list.length; i++) {
            const raw = list[i];
            if (!raw || !raw.url) continue;
            const key = normalizeSnapKey(raw.url);
            if (!key) continue;

            const seqNum = Number(raw.seq || 0);
            if (seqNum > historyStore.maxSnapSeq) {
                historyStore.maxSnapSeq = seqNum;
            }

            const existing = historyStore.snapMap.get(key);
            if (existing) {
                if (seqNum && !existing.seq) {
                    existing.seq = seqNum;
                    changed = true;
                }
                if (raw.confidence !== null && raw.confidence !== undefined && existing.confidence !== raw.confidence) {
                    existing.confidence = raw.confidence;
                    changed = true;
                }
                if (raw.capture_seq && !existing.capture_seq) {
                    existing.capture_seq = raw.capture_seq;
                    changed = true;
                }
                if (raw.target_cylinder && !existing.target_cylinder) {
                    existing.target_cylinder = raw.target_cylinder;
                    changed = true;
                }
                if (raw.time && !existing.time) {
                    existing.time = raw.time;
                    changed = true;
                }
                if (raw.timestamp && !existing.timestamp) {
                    existing.timestamp = raw.timestamp;
                    changed = true;
                }
            } else {
                const rec = {
                    key: key,
                    seq: seqNum || 0,
                    url: raw.url,
                    shape: raw.shape || "Object",
                    confidence:
                        raw.confidence !== null && raw.confidence !== undefined
                            ? Number(raw.confidence)
                            : null,
                    time: raw.time || "",
                    timestamp: Number(raw.timestamp || 0),
                    target_cylinder: raw.target_cylinder || null,
                    conveyor_running:
                        typeof raw.conveyor_running === "boolean" ? raw.conveyor_running : null,
                    capture_seq: Number(raw.capture_seq || 0) || null,
                };
                historyStore.snapMap.set(key, rec);
                historyStore.snapshots.push(rec);
                added = true;
            }
        }

        if (added) {
            historyStore.snapshots.sort(compareSnapshotsDesc);
            while (historyStore.snapshots.length > MAX_CLIENT_SNAPSHOTS) {
                const dropped = historyStore.snapshots.pop();
                if (dropped && dropped.key) {
                    historyStore.snapMap.delete(dropped.key);
                }
            }
        }
        return added || changed;
    }

    function ingestEvents(list) {
        if (!Array.isArray(list) || list.length === 0) return false;
        let added = false;
        let changed = false;
        const derivedSnaps = [];

        for (let i = 0; i < list.length; i++) {
            const evt = list[i];
            if (!evt || typeof evt !== "object") continue;
            const id = Number(evt.id || 0);
            if (id <= 0) continue;

            if (id > historyStore.maxEventId) {
                historyStore.maxEventId = id;
            }

            const existing = historyStore.eventMap.get(id);
            if (existing) {
                if (evt.snapshot_url && !existing.snapshot_url) {
                    existing.snapshot_url = evt.snapshot_url;
                    changed = true;
                }
            } else {
                const copy = Object.assign({}, evt, { id: id });
                historyStore.eventMap.set(id, copy);
                historyStore.events.push(copy);
                added = true;
            }

            if (evt.kind === "detect" && evt.snapshot_url) {
                const sKey = normalizeSnapKey(evt.snapshot_url);
                if (sKey && !historyStore.snapMap.has(sKey)) {
                    derivedSnaps.push({
                        url: evt.snapshot_url,
                        shape: evt.shape,
                        confidence: evt.confidence,
                        time: evt.time,
                        timestamp: evt.timestamp || id,
                        target_cylinder: evt.target_cylinder,
                        conveyor_running: evt.conveyor_running,
                        capture_seq: evt.capture_seq,
                    });
                }
            }
        }

        if (derivedSnaps.length > 0) {
            ingestSnapshots(derivedSnaps);
        }

        if (added) {
            historyStore.events.sort((a, b) => b.id - a.id);
            while (historyStore.events.length > MAX_CLIENT_EVENTS) {
                const dropped = historyStore.events.pop();
                if (dropped && dropped.id) {
                    historyStore.eventMap.delete(dropped.id);
                }
            }
        }
        return added || changed;
    }

    async function requestHistorySync() {
        if (runtimeCfg.demoMode || historyStore.syncInFlight) return;

        const now = Date.now();
        const elapsed = now - historyStore.lastSyncAttemptAt;
        if (elapsed < 900) {
            if (!historyStore.syncRetryTimer) {
                historyStore.syncRetryTimer = setTimeout(function () {
                    historyStore.syncRetryTimer = null;
                    requestHistorySync();
                }, 900 - elapsed);
            }
            return;
        }

        historyStore.syncInFlight = true;
        historyStore.lastSyncAttemptAt = now;

        try {
            const res = await fetch(apiUrl("/api/history"), { cache: "no-store" });
            if (res.status === 404) {
                // Tương thích ngược với server.py bản cũ chưa có route /api/history
                historyStore.initialSynced = true;
                return;
            }
            if (!res.ok) return;
            const data = await res.json();
            if (!data || !data.ok) return;

            if (data.batch_id && historyStore.batchId && data.batch_id !== historyStore.batchId) {
                clearClientHistory(data.batch_id);
            } else if (data.batch_id && !historyStore.batchId) {
                historyStore.batchId = data.batch_id;
            }

            ingestSnapshots(data.snapshots || []);
            ingestEvents(data.events || []);
            historyStore.initialSynced = true;
            renderHistoryViews();
        } catch (_err) {
            // Sẽ tự động đồng bộ lại ở bản tin trạng thái kế tiếp
        } finally {
            historyStore.syncInFlight = false;
        }
    }

    function syncHistoryFromState(state) {
        const srvBatch = state.batch_id || null;
        const srvEventsTotal =
            typeof state.events_total === "number"
                ? state.events_total
                : Array.isArray(state.recent_events)
                ? state.recent_events.length
                : 0;
        const srvSnapsTotal =
            state.snapshot_storage && typeof state.snapshot_storage.count === "number"
                ? state.snapshot_storage.count
                : 0;

        if (srvBatch && historyStore.batchId && srvBatch !== historyStore.batchId) {
            clearClientHistory(srvBatch);
        } else if (
            !srvBatch &&
            srvEventsTotal === 0 &&
            srvSnapsTotal === 0 &&
            (!state.recent_events || state.recent_events.length === 0) &&
            (historyStore.events.length > 0 || historyStore.snapshots.length > 0)
        ) {
            clearClientHistory(null);
        }
        if (srvBatch && !historyStore.batchId) {
            historyStore.batchId = srvBatch;
        }

        if (Array.isArray(state.recent_snapshots) && state.recent_snapshots.length > 0) {
            ingestSnapshots(state.recent_snapshots);
        }
        if (state.shape_snapshots) {
            const fallbackShapeSnaps = [];
            SHAPES.forEach((sh) => {
                const sRec = state.shape_snapshots[sh];
                if (sRec && sRec.url) {
                    const key = normalizeSnapKey(sRec.url);
                    if (key && !historyStore.snapMap.has(key)) {
                        fallbackShapeSnaps.push(sRec);
                    }
                }
            });
            if (fallbackShapeSnaps.length > 0) {
                ingestSnapshots(fallbackShapeSnaps);
            }
        }
        if (Array.isArray(state.recent_events) && state.recent_events.length > 0) {
            ingestEvents(state.recent_events);
        }

        if (!runtimeCfg.demoMode) {
            const missingEvents = srvEventsTotal > historyStore.events.length;
            const missingSnaps = srvSnapsTotal > historyStore.snapshots.length;
            if (!historyStore.initialSynced || missingEvents || missingSnaps) {
                requestHistorySync();
            }
        }
    }

    function buildGalleryCardHtml(rec, displaySeq) {
        const imgUrl = resolveSnapshotUrl(rec.url);
        const viName = SHAPE_VI[rec.shape] || rec.shape || "Vật thể";
        const seqNum = rec.seq || displaySeq || rec.capture_seq || "";
        const shapeSeq = rec.capture_seq ? ` #${rec.capture_seq}` : "";
        const confPct =
            rec.confidence !== null && rec.confidence !== undefined
                ? `${Math.round(Number(rec.confidence) * 100)}%`
                : "";
        const destText =
            rec.conveyor_running === false
                ? "Băng dừng"
                : rec.target_cylinder
                ? `Khay ${rec.target_cylinder}`
                : "Camera AI";
        const timeText = rec.time || "--:--:--";

        return (
            `<button type="button" class="snap-gallery-card" data-snap-key="${escapeHtml(
                rec.key
            )}" data-snap-url="${escapeHtml(imgUrl)}" title="Chạm để phóng to ảnh ${escapeHtml(
                viName + shapeSeq
            )}">` +
            `<div class="snap-card-media">` +
            `<img src="${escapeHtml(imgUrl)}" alt="${escapeHtml(
                viName + shapeSeq
            )}" loading="lazy" decoding="async" />` +
            (seqNum ? `<span class="snap-card-seq">#${escapeHtml(seqNum)}</span>` : "") +
            (confPct ? `<span class="snap-card-conf">${escapeHtml(confPct)}</span>` : "") +
            `</div>` +
            `<div class="snap-card-body">` +
            `<div class="snap-card-title-row">` +
            `<span class="snap-card-shape">${escapeHtml(viName + shapeSeq)}</span>` +
            `<span class="snap-shape-dot dot-${escapeHtml(rec.shape || "Object")}"></span>` +
            `</div>` +
            `<div class="snap-card-meta">` +
            `<span>${escapeHtml(timeText)}</span>` +
            `<span>${escapeHtml(destText)}</span>` +
            `</div>` +
            `</div>` +
            `</button>`
        );
    }

    function buildEventRowHtml(evt) {
        const viName = SHAPE_VI[evt.shape] || evt.shape || "Vật thể";
        const idLabel = evt.id ? `#${evt.id}` : "";

        if (evt.kind === "detect") {
            const confStr =
                evt.confidence !== null && evt.confidence !== undefined
                    ? ` (${Math.round(Number(evt.confidence) * 100)}%)`
                    : "";
            const seqSuffix = evt.capture_seq ? ` #${evt.capture_seq}` : "";
            let destStr = "";
            if (evt.conveyor_running === false) {
                destStr = " • Nhận diện khi băng tải đang dừng";
            } else if (evt.target_cylinder) {
                destStr = ` → điều hướng về Khay số ${evt.target_cylinder}`;
            }
            const evtSnapUrl = resolveSnapshotUrl(evt.snapshot_url);
            const thumbHtml = evtSnapUrl
                ? `<button type="button" class="evt-thumb-btn" data-snap-url="${escapeHtml(
                      evtSnapUrl
                  )}" data-snap-title="${escapeHtml(
                      "Ảnh chụp: " + viName + seqSuffix
                  )}" data-snap-meta="${escapeHtml(
                      "Chụp lúc " + evt.time + confStr
                  )}" title="Chạm để xem ảnh chụp vật thể"><img src="${escapeHtml(
                      evtSnapUrl
                  )}" alt="${escapeHtml(viName)}" loading="lazy" decoding="async" /></button>`
                : "";
            return (
                `<li data-evt-id="${escapeHtml(evt.id)}">` +
                `<span class="evt-left">` +
                (idLabel ? `<span class="evt-id-tag">${escapeHtml(idLabel)}</span>` : "") +
                `<span class="evt-time">${escapeHtml(evt.time)}</span>` +
                `<span class="evt-badge evt-badge-detect">AI nhận diện</span>` +
                thumbHtml +
                `<span>Phát hiện <strong>${escapeHtml(viName + seqSuffix)}</strong>${escapeHtml(
                    confStr
                )}${escapeHtml(destStr)}</span>` +
                `</span>` +
                `<span class="evt-raw">${escapeHtml(evt.raw)}</span>` +
                `</li>`
            );
        }

        const cylLabel =
            evt.cylinders && evt.cylinders.length
                ? "Khay số " + evt.cylinders.join(", ")
                : "Khay hàng";
        const pushSeqSuffix = evt.push_seq ? ` #${evt.push_seq}` : "";
        const pushSnapUrl = resolveSnapshotUrl(evt.snapshot_url);
        const pushThumbHtml = pushSnapUrl
            ? `<button type="button" class="evt-thumb-btn" data-snap-url="${escapeHtml(
                  pushSnapUrl
              )}" data-snap-title="${escapeHtml(
                  "Ảnh vật thể vào " + cylLabel + ": " + viName + pushSeqSuffix
              )}" data-snap-meta="${escapeHtml(
                  "Phân loại lúc " + evt.time
              )}" title="Chạm để xem ảnh vật thể"><img src="${escapeHtml(
                  pushSnapUrl
              )}" alt="${escapeHtml(viName)}" loading="lazy" decoding="async" /></button>`
            : "";
        return (
            `<li data-evt-id="${escapeHtml(evt.id)}">` +
            `<span class="evt-left">` +
            (idLabel ? `<span class="evt-id-tag">${escapeHtml(idLabel)}</span>` : "") +
            `<span class="evt-time">${escapeHtml(evt.time)}</span>` +
            `<span class="evt-badge evt-badge-push">Đã phân loại</span>` +
            pushThumbHtml +
            `<span><strong>${escapeHtml(cylLabel)}</strong> đã đón thành công <strong>${escapeHtml(
                viName + pushSeqSuffix
            )}</strong></span>` +
            `</span>` +
            `<span class="evt-raw">${escapeHtml(evt.raw)}</span>` +
            `</li>`
        );
    }

    function renderGalleryDOM() {
        const allSnaps = historyStore.snapshots;
        const shapeCounts = { Cuboid: 0, Cube: 0, Cylinder: 0 };
        for (let i = 0; i < allSnaps.length; i++) {
            const sh = allSnaps[i].shape;
            if (shapeCounts[sh] !== undefined) {
                shapeCounts[sh] += 1;
            }
        }

        if (els.snapFilterCounts.all) {
            els.snapFilterCounts.all.textContent = allSnaps.length.toLocaleString("vi-VN");
        }
        SHAPES.forEach((sh) => {
            if (els.snapFilterCounts[sh]) {
                els.snapFilterCounts[sh].textContent = shapeCounts[sh].toLocaleString("vi-VN");
            }
            const viewAllBtn = els.snapViewAllBtns[sh];
            if (viewAllBtn) {
                if (shapeCounts[sh] > 0) {
                    viewAllBtn.style.display = "";
                    viewAllBtn.textContent = `Xem toàn bộ ${shapeCounts[sh].toLocaleString("vi-VN")} ảnh →`;
                } else {
                    viewAllBtn.style.display = "none";
                }
            }
        });

        const activeFilter = historyStore.snapFilter;
        const filtered =
            activeFilter === "all"
                ? allSnaps
                : allSnaps.filter((item) => item.shape === activeFilter);

        if (els.galleryTotalBadge) {
            els.galleryTotalBadge.textContent =
                activeFilter === "all"
                    ? `Toàn bộ: ${allSnaps.length.toLocaleString("vi-VN")} ảnh`
                    : `Đang lọc: ${filtered.length.toLocaleString("vi-VN")} / ${allSnaps.length.toLocaleString("vi-VN")} ảnh`;
        }

        if (!els.snapshotGallery) return;

        if (filtered.length === 0) {
            if (galleryDomState.count !== 0 || galleryDomState.filter !== activeFilter) {
                const emptyText =
                    allSnaps.length === 0
                        ? "Chưa có ảnh vật thể nào trong mẻ này — Mọi vật thể được nhận diện sẽ tự động lưu và hiển thị đầy đủ ảnh tại đây!"
                        : `Chưa có ảnh chụp nào thuộc nhóm ${SHAPE_VI[activeFilter] || activeFilter}.`;
                els.snapshotGallery.innerHTML = `<div class="gallery-empty">${escapeHtml(emptyText)}</div>`;
                galleryDomState.batchId = historyStore.batchId;
                galleryDomState.filter = activeFilter;
                galleryDomState.count = 0;
                galleryDomState.firstKey = "";
                galleryDomState.lastKey = "";
            }
            return;
        }

        const firstKey = filtered[0].key;
        const lastKey = filtered[filtered.length - 1].key;

        if (
            galleryDomState.batchId === historyStore.batchId &&
            galleryDomState.filter === activeFilter &&
            galleryDomState.count === filtered.length &&
            galleryDomState.firstKey === firstKey &&
            galleryDomState.lastKey === lastKey
        ) {
            return;
        }

        const delta = filtered.length - galleryDomState.count;
        const canPrepend =
            galleryDomState.batchId === historyStore.batchId &&
            galleryDomState.filter === activeFilter &&
            galleryDomState.count > 0 &&
            delta >= 1 &&
            delta <= 16 &&
            filtered[delta] &&
            filtered[delta].key === galleryDomState.firstKey &&
            lastKey === galleryDomState.lastKey;

        if (canPrepend) {
            const newCardsHtml = filtered
                .slice(0, delta)
                .map((rec, idx) => buildGalleryCardHtml(rec, filtered.length - idx))
                .join("");
            els.snapshotGallery.insertAdjacentHTML("afterbegin", newCardsHtml);
        } else {
            els.snapshotGallery.innerHTML = filtered
                .map((rec, idx) => buildGalleryCardHtml(rec, filtered.length - idx))
                .join("");
        }

        galleryDomState.batchId = historyStore.batchId;
        galleryDomState.filter = activeFilter;
        galleryDomState.count = filtered.length;
        galleryDomState.firstKey = firstKey;
        galleryDomState.lastKey = lastKey;
    }

    function renderEventLogDOM() {
        const allEvts = historyStore.events;
        let detectCnt = 0;
        let pushCnt = 0;
        for (let i = 0; i < allEvts.length; i++) {
            if (allEvts[i].kind === "detect") detectCnt += 1;
            else pushCnt += 1;
        }

        if (els.logKindCounts.all) {
            els.logKindCounts.all.textContent = allEvts.length.toLocaleString("vi-VN");
        }
        if (els.logKindCounts.detect) {
            els.logKindCounts.detect.textContent = detectCnt.toLocaleString("vi-VN");
        }
        if (els.logKindCounts.push) {
            els.logKindCounts.push.textContent = pushCnt.toLocaleString("vi-VN");
        }

        const kindFilter = historyStore.logKindFilter;
        const shapeFilter = historyStore.logShapeFilter;
        const filtered = allEvts.filter((evt) => {
            if (kindFilter !== "all" && evt.kind !== kindFilter) return false;
            if (shapeFilter !== "all" && evt.shape !== shapeFilter) return false;
            return true;
        });

        if (els.logTotalBadge) {
            els.logTotalBadge.textContent =
                kindFilter === "all" && shapeFilter === "all"
                    ? `Toàn bộ: ${allEvts.length.toLocaleString("vi-VN")} log`
                    : `Đang lọc: ${filtered.length.toLocaleString("vi-VN")} / ${allEvts.length.toLocaleString("vi-VN")} log`;
        }

        if (!els.eventLog) return;

        if (filtered.length === 0) {
            if (
                logDomState.count !== 0 ||
                logDomState.kindFilter !== kindFilter ||
                logDomState.shapeFilter !== shapeFilter
            ) {
                const emptyMsg =
                    allEvts.length === 0
                        ? "Chưa có hoạt động nào trong phiên này — Hãy bật băng tải hoặc đưa vật vào Camera để bắt đầu!"
                        : "Không có dòng nhật ký nào khớp với bộ lọc hiện tại.";
                els.eventLog.innerHTML = `<li class="event-empty">${escapeHtml(emptyMsg)}</li>`;
                logDomState.batchId = historyStore.batchId;
                logDomState.kindFilter = kindFilter;
                logDomState.shapeFilter = shapeFilter;
                logDomState.count = 0;
                logDomState.firstId = 0;
                logDomState.lastId = 0;
                logDomState.firstSnap = "";
            }
            return;
        }

        const firstId = filtered[0].id;
        const lastId = filtered[filtered.length - 1].id;
        const firstSnap = filtered[0].snapshot_url || "";

        if (
            logDomState.batchId === historyStore.batchId &&
            logDomState.kindFilter === kindFilter &&
            logDomState.shapeFilter === shapeFilter &&
            logDomState.count === filtered.length &&
            logDomState.firstId === firstId &&
            logDomState.lastId === lastId &&
            logDomState.firstSnap === firstSnap
        ) {
            return;
        }

        const delta = filtered.length - logDomState.count;
        const canPrepend =
            logDomState.batchId === historyStore.batchId &&
            logDomState.kindFilter === kindFilter &&
            logDomState.shapeFilter === shapeFilter &&
            logDomState.count > 0 &&
            delta >= 1 &&
            delta <= 16 &&
            filtered[delta] &&
            filtered[delta].id === logDomState.firstId &&
            lastId === logDomState.lastId;

        if (canPrepend) {
            const newRowsHtml = filtered.slice(0, delta).map(buildEventRowHtml).join("");
            els.eventLog.insertAdjacentHTML("afterbegin", newRowsHtml);
        } else {
            els.eventLog.innerHTML = filtered.map(buildEventRowHtml).join("");
        }

        logDomState.batchId = historyStore.batchId;
        logDomState.kindFilter = kindFilter;
        logDomState.shapeFilter = shapeFilter;
        logDomState.count = filtered.length;
        logDomState.firstId = firstId;
        logDomState.lastId = lastId;
        logDomState.firstSnap = firstSnap;
    }

    function renderHistoryViews() {
        renderGalleryDOM();
        renderEventLogDOM();
    }

    function setGalleryFilter(filterVal) {
        historyStore.snapFilter = filterVal || "all";
        if (els.galleryFilterGroup) {
            const chips = els.galleryFilterGroup.querySelectorAll("[data-snap-filter]");
            chips.forEach((btn) => {
                btn.classList.toggle("active", btn.getAttribute("data-snap-filter") === historyStore.snapFilter);
            });
        }
        renderGalleryDOM();
    }

    function setLogKindFilter(kindVal) {
        historyStore.logKindFilter = kindVal || "all";
        if (els.logKindGroup) {
            const chips = els.logKindGroup.querySelectorAll("[data-log-kind]");
            chips.forEach((btn) => {
                btn.classList.toggle("active", btn.getAttribute("data-log-kind") === historyStore.logKindFilter);
            });
        }
        renderEventLogDOM();
    }

    function applyExpandStates() {
        if (els.snapshotGalleryWrap && els.btnGalleryExpand) {
            els.snapshotGalleryWrap.classList.toggle("is-expanded", historyStore.galleryExpanded);
            els.btnGalleryExpand.classList.toggle("is-expanded", historyStore.galleryExpanded);
            els.btnGalleryExpand.textContent = historyStore.galleryExpanded
                ? "Thu gọn khung cuộn"
                : "Mở rộng hết trang";
        }
        if (els.eventLogContainer && els.btnLogExpand) {
            els.eventLogContainer.classList.toggle("is-expanded", historyStore.logExpanded);
            els.btnLogExpand.classList.toggle("is-expanded", historyStore.logExpanded);
            els.btnLogExpand.textContent = historyStore.logExpanded
                ? "Thu gọn khung cuộn"
                : "Mở rộng hết trang";
        }
    }

    function initHistoryControls() {
        try {
            historyStore.galleryExpanded = localStorage.getItem(STORAGE_GALLERY_EXPAND_KEY) === "1";
            historyStore.logExpanded = localStorage.getItem(STORAGE_LOG_EXPAND_KEY) === "1";
        } catch (_e) {}
        applyExpandStates();

        if (els.btnGalleryExpand) {
            els.btnGalleryExpand.addEventListener("click", function () {
                historyStore.galleryExpanded = !historyStore.galleryExpanded;
                try {
                    localStorage.setItem(
                        STORAGE_GALLERY_EXPAND_KEY,
                        historyStore.galleryExpanded ? "1" : "0"
                    );
                } catch (_e) {}
                applyExpandStates();
            });
        }

        if (els.btnLogExpand) {
            els.btnLogExpand.addEventListener("click", function () {
                historyStore.logExpanded = !historyStore.logExpanded;
                try {
                    localStorage.setItem(
                        STORAGE_LOG_EXPAND_KEY,
                        historyStore.logExpanded ? "1" : "0"
                    );
                } catch (_e) {}
                applyExpandStates();
            });
        }

        if (els.galleryFilterGroup) {
            els.galleryFilterGroup.addEventListener("click", function (evt) {
                const chip = evt.target && evt.target.closest
                    ? evt.target.closest("[data-snap-filter]")
                    : null;
                if (chip) {
                    setGalleryFilter(chip.getAttribute("data-snap-filter"));
                }
            });
        }

        SHAPES.forEach((shape) => {
            const viewAllBtn = els.snapViewAllBtns[shape];
            if (viewAllBtn) {
                viewAllBtn.addEventListener("click", function () {
                    setGalleryFilter(shape);
                    if (els.galleryPanel && typeof els.galleryPanel.scrollIntoView === "function") {
                        els.galleryPanel.scrollIntoView({ behavior: "smooth", block: "start" });
                    }
                });
            }
        });

        if (els.snapshotGallery) {
            els.snapshotGallery.addEventListener(
                "error",
                function (evt) {
                    if (evt.target && evt.target.tagName === "IMG") {
                        const card = evt.target.closest ? evt.target.closest(".snap-gallery-card") : null;
                        if (card) card.style.display = "none";
                    }
                },
                true
            );
            els.snapshotGallery.addEventListener("click", function (evt) {
                const card = evt.target && evt.target.closest
                    ? evt.target.closest(".snap-gallery-card")
                    : null;
                if (!card || !card.dataset.snapUrl) return;
                const activeFilter = historyStore.snapFilter;
                const contextList =
                    activeFilter === "all"
                        ? historyStore.snapshots
                        : historyStore.snapshots.filter((item) => item.shape === activeFilter);
                openSnapshotModal(card.dataset.snapUrl, "", "", contextList);
            });
        }

        if (els.logKindGroup) {
            els.logKindGroup.addEventListener("click", function (evt) {
                const chip = evt.target && evt.target.closest
                    ? evt.target.closest("[data-log-kind]")
                    : null;
                if (chip) {
                    setLogKindFilter(chip.getAttribute("data-log-kind"));
                }
            });
        }

        if (els.logShapeSelect) {
            els.logShapeSelect.addEventListener("change", function () {
                historyStore.logShapeFilter = els.logShapeSelect.value || "all";
                renderEventLogDOM();
            });
        }

        if (els.btnLightboxPrev) {
            els.btnLightboxPrev.addEventListener("click", function () {
                stepLightbox(-1);
            });
        }
        if (els.btnLightboxNext) {
            els.btnLightboxNext.addEventListener("click", function () {
                stepLightbox(1);
            });
        }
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

    function buildClientDemoSvgUrl(shapeName, confVal, timeStr) {
        const themes = {
            Cuboid: {
                color: "#a78bfa",
                box: "#7c3aed",
                geom: '<polygon points="150,56 260,96 260,174 190,210 90,170 90,92" fill="rgba(124,58,237,0.34)" stroke="#a78bfa" stroke-width="3"/>',
            },
            Cube: {
                color: "#38bdf8",
                box: "#0284c7",
                geom: '<polygon points="175,54 248,96 248,178 175,220 102,178 102,96" fill="rgba(2,132,199,0.34)" stroke="#38bdf8" stroke-width="3"/>',
            },
            Cylinder: {
                color: "#34d399",
                box: "#059669",
                geom: '<ellipse cx="175" cy="82" rx="64" ry="24" fill="rgba(5,150,105,0.42)" stroke="#34d399" stroke-width="3"/><path d="M111 82V186C111 200 140 212 175 212C210 212 239 200 239 186V82" fill="rgba(5,150,105,0.28)" stroke="#34d399" stroke-width="3"/>',
            },
        };
        const t = themes[shapeName] || themes.Cube;
        const pct = Math.round(Number(confVal || 0.96) * 100);
        const svg =
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 350 250">' +
            '<rect width="350" height="250" fill="#0f172a"/>' +
            '<line x1="0" y1="60" x2="350" y2="60" stroke="rgba(148,163,184,0.16)" stroke-dasharray="6 6"/>' +
            '<line x1="0" y1="196" x2="350" y2="196" stroke="rgba(148,163,184,0.16)" stroke-dasharray="6 6"/>' +
            t.geom +
            `<rect x="74" y="40" width="202" height="186" rx="8" fill="none" stroke="${t.color}" stroke-width="2.5"/>` +
            `<rect x="74" y="20" width="166" height="22" rx="5" fill="${t.box}"/>` +
            `<text x="82" y="35" fill="#ffffff" font-family="monospace" font-size="11" font-weight="bold">${shapeName} ${pct}%</text>` +
            `<text x="14" y="238" fill="#94a3b8" font-family="sans-serif" font-size="11">DEMO CAMERA • ${timeStr}</text>` +
            "</svg>";
        return "data:image/svg+xml;utf8," + encodeURIComponent(svg);
    }

    function buildDemoSnapshot() {
        const total =
            demoSim.counts.Cube + demoSim.counts.Cuboid + demoSim.counts.Cylinder;
        return {
            batch_id: demoSim.batchId,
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
            vision: Object.assign({}, demoSim.vision, {
                detected_by_shape: Object.assign({}, demoSim.detectedByShape),
            }),
            shape_snapshots: {
                Cuboid: demoSim.shapeSnapshots.Cuboid,
                Cube: demoSim.shapeSnapshots.Cube,
                Cylinder: demoSim.shapeSnapshots.Cylinder,
            },
            snapshot_storage: {
                count: demoSim.snapshotCount,
                max: 10000,
            },
            presets: {
                slow: { pwm_percent: 50, speed_ms: pwmToMs(50) },
                medium: { pwm_percent: 65, speed_ms: pwmToMs(65) },
                fast: { pwm_percent: 80, speed_ms: pwmToMs(80) },
            },
            cylinders: {
                xilanh1: { push_count: demoSim.cylCounts[1], mapped_class: "Cuboid" },
                xilanh2: { push_count: demoSim.cylCounts[2], mapped_class: "Cylinder" },
                xilanh3: { push_count: demoSim.cylCounts[3], mapped_class: "Cube" },
            },
            esp32_connected: true,
            esp32_virtual: true,
            last_cylinder_message: demoSim.lastRaw,
            events_total: demoSim.recentEvents.length,
            last_event_id: demoSim.eventSeq,
            recent_events: demoSim.recentEvents.slice(),
            recent_snapshots: demoSim.allSnapshots.slice(),
        };
    }

    function startClientDemoSimulation() {
        const shapeDefs = [
            { cid: 0, name: "Cuboid", cyl: 1 },
            { cid: 1, name: "Cube", cyl: 3 },
            { cid: 2, name: "Cylinder", cyl: 2 },
        ];

        setWebConnectionStatus("demo");
        renderState(buildDemoSnapshot());

        setInterval(function () {
            const effectiveTarget = demoSim.running ? demoSim.configuredPwm : 0;
            const diff = effectiveTarget - demoSim.currentPwm;
            if (Math.abs(diff) <= 4.0) {
                demoSim.currentPwm = effectiveTarget;
            } else if (diff > 0) {
                demoSim.currentPwm = Math.round((demoSim.currentPwm + 4.0) * 10) / 10;
            } else {
                demoSim.currentPwm = Math.round((demoSim.currentPwm - 4.0) * 10) / 10;
            }

            demoSim.tick += 1;
            const cycle = demoSim.tick % 16;

            if (demoSim.detectionEnabled && demoSim.tick >= 4) {
                if (cycle === 4) {
                    demoSim.activeItem =
                        shapeDefs[Math.floor(Math.random() * shapeDefs.length)];
                    demoSim.vision.stage = "scanning";
                    demoSim.vision.shape = demoSim.activeItem.name;
                    demoSim.vision.target_cylinder = demoSim.activeItem.cyl;
                    demoSim.vision.confidence = 0.89;
                    demoSim.vision.snapshot_url = null;
                } else if (cycle === 6 && demoSim.activeItem) {
                    const picked = demoSim.activeItem;
                    const conf = 0.94 + Math.round(Math.random() * 5) / 100;
                    const nowStr = new Date().toTimeString().slice(0, 8);
                    const snapDataUrl = buildClientDemoSvgUrl(picked.name, conf, nowStr);

                    demoSim.vision.stage = "confirmed";
                    demoSim.vision.shape = picked.name;
                    demoSim.vision.target_cylinder = picked.cyl;
                    demoSim.vision.confidence = conf;
                    demoSim.vision.in_transit_count = demoSim.running ? 1 : 0;
                    demoSim.vision.snapshot_url = snapDataUrl;
                    demoSim.vision.last_snapshot_url = snapDataUrl;
                    demoSim.vision.last_snapshot_shape = picked.name;
                    demoSim.vision.last_snapshot_confidence = conf;
                    demoSim.vision.last_snapshot_time = nowStr;
                    demoSim.snapshotCount = Math.min(MAX_CLIENT_SNAPSHOTS, demoSim.snapshotCount + 1);
                    demoSim.snapSeq += 1;
                    demoSim.detectedByShape[picked.name] =
                        (demoSim.detectedByShape[picked.name] || 0) + 1;
                    const capSeq = demoSim.detectedByShape[picked.name];
                    demoSim.activeSnapUrl = snapDataUrl;
                    const snapRecord = {
                        seq: demoSim.snapSeq,
                        url: snapDataUrl,
                        shape: picked.name,
                        confidence: conf,
                        time: nowStr,
                        timestamp: Date.now() / 1000,
                        target_cylinder: picked.cyl,
                        conveyor_running: demoSim.running,
                        capture_seq: capSeq,
                    };
                    demoSim.shapeSnapshots[picked.name] = snapRecord;
                    demoSim.allSnapshots.unshift(snapRecord);
                    if (demoSim.allSnapshots.length > MAX_CLIENT_SNAPSHOTS) {
                        demoSim.allSnapshots.pop();
                    }

                    demoSim.eventSeq += 1;
                    demoSim.recentEvents.unshift({
                        id: demoSim.eventSeq,
                        kind: "detect",
                        time: nowStr,
                        timestamp: snapRecord.timestamp,
                        cylinders: [],
                        target_cylinder: picked.cyl,
                        conveyor_running: demoSim.running,
                        shape: picked.name,
                        confidence: conf,
                        capture_seq: capSeq,
                        snapshot_url: snapDataUrl,
                        raw: demoSim.running
                            ? `camera:${picked.name.toLowerCase()} -> khay ${picked.cyl}`
                            : `camera:${picked.name.toLowerCase()} [băng dừng]`,
                    });
                    if (demoSim.recentEvents.length > MAX_CLIENT_EVENTS) {
                        demoSim.recentEvents.pop();
                    }
                } else if (cycle === 9 && demoSim.activeItem) {
                    demoSim.vision.stage = "idle";
                    demoSim.vision.shape = null;
                    demoSim.vision.confidence = null;
                    demoSim.vision.snapshot_url = null;
                } else if (cycle === 12 && demoSim.activeItem) {
                    if (demoSim.running) {
                        const picked = demoSim.activeItem;
                        demoSim.counts[picked.name] += 1;
                        demoSim.cylCounts[picked.cyl] += 1;
                        demoSim.vision.in_transit_count = 0;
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
                            kind: "push",
                            time: nowStr,
                            timestamp: Date.now() / 1000,
                            cylinders: [picked.cyl],
                            shape: picked.name,
                            push_seq: demoSim.counts[picked.name],
                            snapshot_url: demoSim.activeSnapUrl,
                            raw: rawLine,
                        });
                        if (demoSim.recentEvents.length > MAX_CLIENT_EVENTS) {
                            demoSim.recentEvents.pop();
                        }
                    }
                    demoSim.activeItem = null;
                    demoSim.activeSnapUrl = null;
                }
            } else {
                demoSim.activeItem = null;
                demoSim.vision.stage = demoSim.detectionEnabled ? "idle" : "paused";
                demoSim.vision.shape = null;
                demoSim.vision.in_transit_count = 0;
            }

            renderState(buildDemoSnapshot());
        }, 250);
    }

    // ==================================================
    // ULTRA-FAST COMMAND TRANSPORT (WS PRIMARY -> PREFLIGHT-FREE HTTP)
    // ==================================================

    function sendCommandOverWS(action, payload) {
        return new Promise((resolve, reject) => {
            if (!wsConnected || !wsSocket || wsSocket.readyState !== WebSocket.OPEN) {
                reject(new Error("WS_NOT_READY"));
                return;
            }
            wsReqSeq += 1;
            const reqId = "r" + wsReqSeq;
            const timer = setTimeout(() => {
                delete wsPendingReqs[reqId];
                reject(new Error("WS_TIMEOUT"));
            }, 2200);

            wsPendingReqs[reqId] = { resolve: resolve, reject: reject, timer: timer };
            try {
                wsSocket.send(
                    JSON.stringify({
                        type: "cmd",
                        req_id: reqId,
                        action: action,
                        token: authState.token,
                        payload: payload || {},
                    })
                );
            } catch (err) {
                clearTimeout(timer);
                delete wsPendingReqs[reqId];
                reject(err);
            }
        });
    }

    async function sendCommandOverHTTP(endpoint, payload) {
        const isCrossOrigin = Boolean(runtimeCfg.apiBase);
        const serverSupportsBodyToken = Boolean(latestState && latestState.vision);
        const bodyObj = Object.assign({}, payload || {}, { token: authState.token });

        // Nếu Pi đang chạy server.py mới, gửi text/plain để bỏ bước chờ CORS OPTIONS;
        // Nếu Pi đang chạy server.py bản cũ (chưa có trường vision), gửi chuẩn Authorization: Bearer để không bị lỗi 401!
        const useFastSimplePost = isCrossOrigin && serverSupportsBodyToken;
        const headers = useFastSimplePost
            ? { "Content-Type": "text/plain;charset=UTF-8" }
            : buildAuthHeaders({ "Content-Type": "application/json" });

        let res = await fetch(apiUrl(endpoint), {
            method: "POST",
            headers: headers,
            body: JSON.stringify(bodyObj),
        });

        // Dự phòng an toàn: nếu gửi nhanh mà gặp 401 do khác phiên bản server, thử lại ngay bằng Bearer Header chuẩn
        if (res.status === 401 && useFastSimplePost && authState.token) {
            res = await fetch(apiUrl(endpoint), {
                method: "POST",
                headers: buildAuthHeaders({ "Content-Type": "application/json" }),
                body: JSON.stringify(payload || {}),
            });
        }

        let data = {};
        try {
            data = await res.json();
        } catch (_e) {
            data = {};
        }
        return Object.assign({ status: res.status, ok: res.ok && data.ok !== false }, data);
    }

    async function dispatchControl(action, endpoint, payload) {
        try {
            return await sendCommandOverWS(action, payload);
        } catch (_wsErr) {
            return await sendCommandOverHTTP(endpoint, payload);
        }
    }

    // ==================================================
    // OPTIMISTIC SMART-HOME CONTROL ACTIONS (0ms UI DELAY)
    // ==================================================

    async function requestConveyorRunning(runningBool) {
        if (!requireAuthOrPrompt()) return;

        const targetRun = Boolean(runningBool);

        if (runtimeCfg.demoMode) {
            demoSim.running = targetRun;
            renderState(buildDemoSnapshot());
            showToast(
                targetRun ? "▶️ Băng tải đã bắt đầu lướt êm" : "⏹️ Đã dừng băng tải an toàn",
                false
            );
            return;
        }

        // Cập nhật giao diện tức thì (0ms Optimistic UI)
        optimisticLocks.runningUntil = Date.now() + 950;
        optimisticLocks.runningVal = targetRun;
        if (latestState) {
            const optimistic = applyOptimisticOverrides(latestState);
            renderState(optimistic, { optimistic: true });
        }

        try {
            const reply = await dispatchControl("conveyor", "/api/conveyor", {
                running: targetRun,
            });
            if (reply.status === 401) {
                optimisticLocks.runningUntil = 0;
                if (latestState) renderState(latestState);
                handleUnauthorizedResponse(reply.error);
                return;
            }
            if (!reply.ok) {
                optimisticLocks.runningUntil = 0;
                if (latestState) renderState(latestState);
                showToast(reply.error || "Không thể điều khiển băng tải", true);
                return;
            }
            if (reply.state) {
                renderState(reply.state);
            }
            showToast(
                targetRun ? "▶️ Đã khởi động băng tải" : "⏹️ Đã dừng băng tải",
                false
            );
        } catch (_err) {
            optimisticLocks.runningUntil = 0;
            if (latestState) renderState(latestState);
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
                    ? "👁️ Đã bật Mắt thần AI nhận diện"
                    : "😌 Mắt thần AI tạm nghỉ (Băng tải vẫn chạy)",
                false
            );
            return;
        }

        optimisticLocks.detectionUntil = Date.now() + 950;
        optimisticLocks.detectionVal = targetEnabled;
        if (latestState) {
            const optimistic = applyOptimisticOverrides(latestState);
            renderState(optimistic, { optimistic: true });
        }

        try {
            const reply = await dispatchControl("detection", "/api/detection", {
                enabled: targetEnabled,
            });
            if (reply.status === 401) {
                optimisticLocks.detectionUntil = 0;
                if (latestState) renderState(latestState);
                handleUnauthorizedResponse(reply.error);
                return;
            }
            if (!reply.ok) {
                optimisticLocks.detectionUntil = 0;
                if (latestState) renderState(latestState);
                showToast(reply.error || "Không thể đổi trạng thái nhận diện", true);
                return;
            }
            if (reply.state) {
                renderState(reply.state);
            }
            showToast(
                targetEnabled
                    ? "👁️ Đã bật Mắt thần AI nhận diện"
                    : "😌 Mắt thần AI tạm nghỉ (Băng tải vẫn chạy)",
                false
            );
        } catch (_err) {
            optimisticLocks.detectionUntil = 0;
            if (latestState) renderState(latestState);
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
            const label = LEVEL_VI[level] || level;
            const suffix = demoSim.running ? "" : " (Bật băng tải để chạy)";
            showToast(
                `⚡ Đã chọn chế độ ${label}: ${pwmToMs(pwm).toFixed(2)} m/s${suffix}`,
                false
            );
            return;
        }

        optimisticLocks.levelUntil = Date.now() + 950;
        optimisticLocks.levelVal = level;
        if (latestState) {
            const optimistic = applyOptimisticOverrides(latestState);
            renderState(optimistic, { optimistic: true });
        }

        try {
            const reply = await dispatchControl("speed", "/api/speed", { level: level });
            if (reply.status === 401) {
                optimisticLocks.levelUntil = 0;
                if (latestState) renderState(latestState);
                handleUnauthorizedResponse(reply.error);
                return;
            }
            if (!reply.ok) {
                optimisticLocks.levelUntil = 0;
                if (latestState) renderState(latestState);
                showToast(reply.error || "Không thể đổi tốc độ băng tải", true);
                return;
            }
            if (reply.state) {
                renderState(reply.state);
            }
            const label = LEVEL_VI[reply.level || level] || level;
            const suffix = reply.running === false ? " (Chạm công tắc Băng tải để chạy)" : "";
            showToast(
                `⚡ Chế độ ${label}: ${Number(reply.speed_ms || pwmToMs(DEMO_SPEED_PRESETS[level])).toFixed(2)} m/s${suffix}`,
                false
            );
        } catch (_err) {
            optimisticLocks.levelUntil = 0;
            if (latestState) renderState(latestState);
            showToast("Mất kết nối tới Raspberry Pi Web Server", true);
        }
    }

    async function executeResetCounts() {
        closeModal(els.resetModal);
        closeModal(els.snapshotModal);
        if (els.snapshotModalImg) {
            els.snapshotModalImg.removeAttribute("src");
        }

        if (runtimeCfg.demoMode) {
            demoSim.batchId = "demo-batch-" + Date.now();
            demoSim.counts = { Cube: 0, Cuboid: 0, Cylinder: 0 };
            demoSim.detectedByShape = { Cube: 0, Cuboid: 0, Cylinder: 0 };
            demoSim.cylCounts = { 1: 0, 2: 0, 3: 0 };
            demoSim.shapeSnapshots = { Cuboid: null, Cube: null, Cylinder: null };
            demoSim.allSnapshots = [];
            demoSim.snapSeq = 0;
            demoSim.snapshotCount = 0;
            demoSim.eventSeq = 0;
            demoSim.activeSnapUrl = null;
            demoSim.vision.snapshot_url = null;
            demoSim.vision.last_snapshot_url = null;
            demoSim.vision.last_snapshot_shape = null;
            demoSim.vision.last_snapshot_confidence = null;
            demoSim.vision.last_snapshot_time = null;
            demoSim.lastRaw = null;
            demoSim.recentEvents = [];
            previousCounts = { Cube: 0, Cuboid: 0, Cylinder: 0 };
            previousSnapUrls = { Cube: "", Cuboid: "", Cylinder: "" };
            clearClientHistory(demoSim.batchId);
            renderState(buildDemoSnapshot());
            showToast("✨ Đã làm mới mẻ hàng & xóa sạch thư mục ảnh snapshot", false);
            return;
        }

        try {
            const reply = await dispatchControl("reset", "/api/reset", {});
            if (reply.status === 401) {
                handleUnauthorizedResponse(reply.error);
                return;
            }
            if (reply.ok) {
                previousCounts = { Cube: 0, Cuboid: 0, Cylinder: 0 };
                previousSnapUrls = { Cube: "", Cuboid: "", Cylinder: "" };
                clearClientHistory(reply.state ? reply.state.batch_id : null);
                if (reply.state) renderState(reply.state);
                else renderHistoryViews();
                const removedCnt = Number(reply.removed_snapshots || 0);
                const msg =
                    removedCnt > 0
                        ? `✨ Đã làm mới mẻ hàng & xóa sạch ${removedCnt.toLocaleString("vi-VN")} ảnh snapshot trên Pi`
                        : "✨ Đã làm mới mẻ hàng & dọn sạch thư mục ảnh snapshot trên Pi";
                showToast(msg, false);
            }
        } catch (_err) {
            showToast("Không thể kết nối tới Server để làm mới bộ đếm", true);
        }
    }

    // ==================================================
    // REALTIME CONNECTION ENGINE (WEBSOCKET -> SSE -> POLLING)
    // ==================================================

    async function fetchStatusOnce() {
        try {
            const t0 = performance.now();
            const res = await fetch(apiUrl("/api/status"), { cache: "no-store" });
            if (!res.ok) throw new Error("HTTP " + res.status);
            const data = await res.json();
            const rtt = Math.max(1, Math.round(performance.now() - t0));
            if (!wsConnected) {
                setWebConnectionStatus("online", sseSource ? "Trực tuyến" : "Đồng bộ");
                updateLatencyBadge(rtt);
            }
            renderState(data);
        } catch (_err) {
            if (!wsConnected) {
                setWebConnectionStatus("offline");
            }
        }
    }

    function startPollingFallback() {
        if (pollIntervalId !== null || wsConnected) return;
        pollIntervalId = setInterval(fetchStatusOnce, 1200);
    }

    function stopPollingFallback() {
        if (pollIntervalId !== null) {
            clearInterval(pollIntervalId);
            pollIntervalId = null;
        }
    }

    function stopSSEFallback() {
        if (sseSource) {
            try {
                sseSource.close();
            } catch (_e) {}
            sseSource = null;
        }
    }

    function startSSEFallback() {
        if (wsConnected || sseSource) return;
        if (!window.EventSource) {
            startPollingFallback();
            return;
        }

        const source = new EventSource(apiUrl("/api/events"));
        sseSource = source;

        source.onopen = function () {
            if (!wsConnected) {
                setWebConnectionStatus("online", "Trực tuyến");
                stopPollingFallback();
            }
        };

        source.onmessage = function (event) {
            if (wsConnected) return;
            try {
                const snapshot = JSON.parse(event.data);
                setWebConnectionStatus("online", "Trực tuyến");
                renderState(snapshot);
            } catch (_e) {}
        };

        source.onerror = function () {
            if (!wsConnected) {
                setWebConnectionStatus("connecting");
                startPollingFallback();
            }
        };
    }

    function flushPendingWsRequests(errReason) {
        Object.keys(wsPendingReqs).forEach((reqId) => {
            const item = wsPendingReqs[reqId];
            clearTimeout(item.timer);
            delete wsPendingReqs[reqId];
            item.reject(new Error(errReason || "WS_CLOSED"));
        });
    }

    function sendWsPing() {
        if (!wsConnected || !wsSocket || wsSocket.readyState !== WebSocket.OPEN) return;
        try {
            wsSocket.send(
                JSON.stringify({
                    type: "ping",
                    client_ts: performance.now(),
                })
            );
        } catch (_e) {}
    }

    function connectWebSocket() {
        if (!window.WebSocket) {
            startSSEFallback();
            return;
        }
        if (wsSocket && (wsSocket.readyState === WebSocket.OPEN || wsSocket.readyState === WebSocket.CONNECTING)) {
            return;
        }

        if (!sseSource && !wsConnected) {
            setWebConnectionStatus("connecting");
        }

        // Nếu sau 2s WebSocket chưa kịp thông qua mạng di động/proxy, tự bật song song SSE để không phải chờ
        if (wsConnectFallbackTimer) clearTimeout(wsConnectFallbackTimer);
        wsConnectFallbackTimer = setTimeout(() => {
            if (!wsConnected) {
                startSSEFallback();
            }
        }, 2000);

        let sock;
        try {
            sock = new WebSocket(wsUrl("/api/ws"));
        } catch (_err) {
            startSSEFallback();
            return;
        }
        wsSocket = sock;

        sock.onopen = function () {
            wsConnected = true;
            wsBackoffMs = 1000;
            if (wsConnectFallbackTimer) clearTimeout(wsConnectFallbackTimer);
            stopSSEFallback();
            stopPollingFallback();
            setWebConnectionStatus("online", "Trực tuyến");
            sendWsPing();
            if (wsPingTimer) clearInterval(wsPingTimer);
            wsPingTimer = setInterval(sendWsPing, 6000);
        };

        sock.onmessage = function (event) {
            let msg;
            try {
                msg = JSON.parse(event.data);
            } catch (_e) {
                return;
            }
            if (!msg || typeof msg !== "object") return;

            if (msg.type === "state" && msg.state) {
                renderState(msg.state);
            } else if (msg.type === "pong" && typeof msg.client_ts === "number") {
                const rtt = Math.max(1, Math.round(performance.now() - msg.client_ts));
                updateLatencyBadge(rtt);
            } else if (msg.type === "cmd_ack" && msg.req_id) {
                const pending = wsPendingReqs[msg.req_id];
                if (pending) {
                    clearTimeout(pending.timer);
                    delete wsPendingReqs[msg.req_id];
                    pending.resolve(msg);
                }
            }
        };

        sock.onerror = function () {
            // Handled cleanly in onclose
        };

        sock.onclose = function () {
            wsConnected = false;
            wsSocket = null;
            if (wsPingTimer) {
                clearInterval(wsPingTimer);
                wsPingTimer = null;
            }
            flushPendingWsRequests("WS_DISCONNECTED");
            startSSEFallback();

            // Nếu Pi đang chạy server.py bản cũ chưa hỗ trợ /api/ws (chưa có trường vision), giữ nguyên kênh SSE mượt mà
            if (latestState && !latestState.vision) {
                return;
            }
            if (wsReconnectTimer) clearTimeout(wsReconnectTimer);
            const waitMs = wsBackoffMs;
            wsBackoffMs = Math.min(6000, Math.round(wsBackoffMs * 1.6));
            wsReconnectTimer = setTimeout(connectWebSocket, waitMs);
        };
    }

    // Tự động làm tươi kết nối ngay khi người dùng mở lại tab trình duyệt trên điện thoại / máy tính
    document.addEventListener("visibilitychange", function () {
        if (document.visibilityState === "visible" && !runtimeCfg.demoMode) {
            if (!wsConnected) {
                connectWebSocket();
                fetchStatusOnce();
            } else {
                sendWsPing();
            }
        }
    });

    // ==================================================
    // EVENT LISTENERS
    // ==================================================

    if (els.btnLogin) els.btnLogin.addEventListener("click", openLoginModal);
    if (els.btnBannerLogin) els.btnBannerLogin.addEventListener("click", openLoginModal);
    if (els.btnLogout) els.btnLogout.addEventListener("click", handleLogout);
    if (els.btnLoginClose) els.btnLoginClose.addEventListener("click", closeLoginModal);
    if (els.btnLoginCancel) els.btnLoginCancel.addEventListener("click", closeLoginModal);

    [els.loginModal, els.serverModal, els.resetModal, els.snapshotModal].forEach((modalEl) => {
        if (!modalEl) return;
        modalEl.addEventListener("click", function (evt) {
            if (evt.target === modalEl) closeModal(modalEl);
        });
    });

    document.addEventListener("keydown", function (evt) {
        if (evt.key === "Escape") {
            [els.loginModal, els.serverModal, els.resetModal, els.snapshotModal].forEach((m) => {
                if (m && m.classList.contains("open")) closeModal(m);
            });
        } else if (els.snapshotModal && els.snapshotModal.classList.contains("open")) {
            if (evt.key === "ArrowLeft") {
                evt.preventDefault();
                stepLightbox(-1);
            } else if (evt.key === "ArrowRight") {
                evt.preventDefault();
                stepLightbox(1);
            }
        }
    });

    if (els.btnSnapshotClose) {
        els.btnSnapshotClose.addEventListener("click", function () {
            closeModal(els.snapshotModal);
        });
    }

    if (els.visionSnapImg) {
        els.visionSnapImg.addEventListener("error", function () {
            els.visionSnapImg.dataset.currentUrl = "";
            if (els.visionSnapBtn) {
                els.visionSnapBtn.style.display = "none";
                els.visionSnapBtn.dataset.snapUrl = "";
            }
            if (els.visionVisualArea) els.visionVisualArea.classList.remove("has-snapshot");
            if (els.visionRadarRing) els.visionRadarRing.style.display = "";
            if (els.visionShapeIcon) els.visionShapeIcon.style.display = "";
        });
    }

    if (els.visionSnapBtn) {
        els.visionSnapBtn.addEventListener("click", function () {
            if (els.visionSnapBtn.dataset.snapUrl) {
                openSnapshotModal(
                    els.visionSnapBtn.dataset.snapUrl,
                    els.visionSnapBtn.dataset.snapTitle,
                    els.visionSnapBtn.dataset.snapMeta
                );
            }
        });
    }

    SHAPES.forEach((shape) => {
        const snapBtn = els.snapBtns[shape];
        const snapImg = els.snapImgs[shape];
        if (snapImg) {
            snapImg.addEventListener("error", function () {
                snapImg.dataset.currentUrl = "";
                snapImg.style.display = "none";
                if (els.snapEmpties[shape]) els.snapEmpties[shape].style.display = "";
                if (els.snapSlots[shape]) els.snapSlots[shape].classList.remove("has-photo");
                if (snapBtn) {
                    snapBtn.disabled = true;
                    snapBtn.dataset.snapUrl = "";
                }
            });
        }
        if (snapBtn) {
            snapBtn.addEventListener("click", function () {
                if (snapBtn.dataset.snapUrl) {
                    const shapeList = historyStore.snapshots.filter((item) => item.shape === shape);
                    openSnapshotModal(
                        snapBtn.dataset.snapUrl,
                        snapBtn.dataset.snapTitle,
                        snapBtn.dataset.snapMeta,
                        shapeList
                    );
                }
            });
        }
    });

    if (els.eventLog) {
        els.eventLog.addEventListener(
            "error",
            function (evt) {
                if (evt.target && evt.target.tagName === "IMG") {
                    const btn = evt.target.closest ? evt.target.closest(".evt-thumb-btn") : null;
                    if (btn) btn.style.display = "none";
                }
            },
            true
        );
        els.eventLog.addEventListener("click", function (evt) {
            const thumbBtn = evt.target && evt.target.closest
                ? evt.target.closest(".evt-thumb-btn")
                : null;
            if (thumbBtn && thumbBtn.dataset.snapUrl) {
                openSnapshotModal(
                    thumbBtn.dataset.snapUrl,
                    thumbBtn.dataset.snapTitle,
                    thumbBtn.dataset.snapMeta
                );
            }
        });
    }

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

    // Smart Home Switches & Quick Buttons
    if (els.btnConveyorToggle) {
        els.btnConveyorToggle.addEventListener("click", function () {
            const cur = runtimeCfg.demoMode
                ? demoSim.running
                : Boolean(latestState && latestState.conveyor && latestState.conveyor.running);
            const effCur =
                Date.now() < optimisticLocks.runningUntil ? optimisticLocks.runningVal : cur;
            requestConveyorRunning(!effCur);
        });
    }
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

    if (els.btnDetectionToggle) {
        els.btnDetectionToggle.addEventListener("click", function () {
            const srvDet =
                latestState && typeof latestState.detection_enabled === "boolean"
                    ? latestState.detection_enabled
                    : true;
            const cur = runtimeCfg.demoMode ? demoSim.detectionEnabled : srvDet;
            const effCur =
                Date.now() < optimisticLocks.detectionUntil ? optimisticLocks.detectionVal : cur;
            requestDetectionEnabled(!effCur);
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

    // Server Pairing Sheet (GitHub Pages / Remote Tunnel)
    function saveServerBaseUrl(rawUrl) {
        const cleaned = normalizeBaseUrl(rawUrl);
        try {
            if (cleaned) {
                localStorage.setItem(STORAGE_API_KEY, cleaned);
            } else {
                localStorage.removeItem(STORAGE_API_KEY);
            }
        } catch (_e) {}
        const cleanUrl = window.location.origin + window.location.pathname;
        window.location.href = cleanUrl;
    }

    if (els.btnServerCfg && (runtimeCfg.isStaticHost || runtimeCfg.apiBase || runtimeCfg.demoMode)) {
        els.btnServerCfg.style.display = "";
        if (els.btnServerCfgLabel) {
            els.btnServerCfgLabel.textContent = runtimeCfg.apiBase ? "Đổi trạm Pi" : "Kết nối Pi thật";
        }
        els.btnServerCfg.addEventListener("click", function () {
            if (els.serverUrlInput) {
                els.serverUrlInput.value = runtimeCfg.apiBase || OFFICIAL_PI_DOMAIN;
            }
            openModal(els.serverModal, els.serverUrlInput);
        });
    }
    if (els.btnServerClose) {
        els.btnServerClose.addEventListener("click", function () {
            closeModal(els.serverModal);
        });
    }
    if (els.btnServerSave) {
        els.btnServerSave.addEventListener("click", function () {
            saveServerBaseUrl(els.serverUrlInput ? els.serverUrlInput.value : "");
        });
    }
    if (els.btnServerDemo) {
        els.btnServerDemo.addEventListener("click", function () {
            saveServerBaseUrl("");
        });
    }
    if (els.serverUrlInput) {
        els.serverUrlInput.addEventListener("keydown", function (evt) {
            if (evt.key === "Enter") {
                evt.preventDefault();
                saveServerBaseUrl(els.serverUrlInput.value);
            }
        });
    }

    // Friendly Reset Modal
    if (els.btnReset) {
        els.btnReset.addEventListener("click", function () {
            if (!requireAuthOrPrompt()) return;
            openModal(els.resetModal, els.btnResetConfirm);
        });
    }
    if (els.btnResetClose) {
        els.btnResetClose.addEventListener("click", function () {
            closeModal(els.resetModal);
        });
    }
    if (els.btnResetCancel) {
        els.btnResetCancel.addEventListener("click", function () {
            closeModal(els.resetModal);
        });
    }
    if (els.btnResetConfirm) {
        els.btnResetConfirm.addEventListener("click", executeResetCounts);
    }

    // ==================================================
    // BOOTSTRAP
    // ==================================================

    initTheme();
    initHistoryControls();
    updateClockAndGreeting();
    setInterval(updateClockAndGreeting, 15000);
    restoreAuthSession();

    if (runtimeCfg.demoMode) {
        startClientDemoSimulation();
    } else {
        fetchStatusOnce();
        requestHistorySync();
        connectWebSocket();
    }
})();
