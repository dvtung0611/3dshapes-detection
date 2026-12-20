// app.js - Smart-Home & realtime weather-style UI for the 3D Shape Sorting System
// Ultra-low latency: bidirectional WebSocket (/api/ws) + Optimistic UI (0 ms) + chunked SSE fallback
// Keeps role-based permissions (guest = view only / operator = control), supports Pi 5 & GitHub Pages.

(function () {
    "use strict";

    const GAUGE_ARC_LENGTH = 298.45;
    const SHAPES = ["Cuboid", "Cube", "Cylinder"];

    const SHAPE_LABEL = {
        Cuboid: "Rectangular prism",
        Cube: "Cube",
        Cylinder: "Cylinder",
    };

    const LEVEL_LABEL = {
        slow: "Smooth",
        medium: "Standard",
        fast: "Fast",
    };

    const SHAPE_TO_CYLINDER = {
        Cuboid: 1,
        Cube: 3,
        Cylinder: 2,
    };

    const DEMO_SPEED_PRESETS = {
        slow: 30,
        medium: 60,
        fast: 90,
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

        // When opened directly on the Raspberry Pi (3dshapes-detection.online or LAN IP),
        // always talk to the same origin (never reuse an old tunnel URL from localStorage)!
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
        activeObjects: document.getElementById("active-objects"),
        activeObjectsList: document.getElementById("active-objects-list"),
        activeObjectsCount: document.getElementById("active-objects-count"),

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

    // Client-side store holding the full history of logs and snapshots for every object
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

    // Hold the just-clicked UI state for 900 ms so in-flight status messages do not cause flicker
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

    // Browser-side simulation state (used on GitHub Pages when no Pi is connected)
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
            fps: 30.0,
            inference_ms: 24.5,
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
        activeObjects: [],
        objSeq: 0,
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
                        ? "🌙 Switched to Aurora Night theme"
                        : "☀️ Switched to Bright Sky theme",
                    false
                );
            });
        }
    }

    function updateClockAndGreeting() {
        const now = new Date();
        const hr = now.getHours();
        let greet = "Good afternoon";
        if (hr >= 5 && hr < 11) {
            greet = "Good morning ☀️";
        } else if (hr >= 11 && hr < 13) {
            greet = "Good noon 🌤️";
        } else if (hr >= 13 && hr < 18) {
            greet = "Good afternoon 👋";
        } else if (hr >= 18 && hr < 22) {
            greet = "Good evening 🌙";
        } else {
            greet = "Have a smooth shift ✨";
        }
        if (els.greetingText) {
            els.greetingText.textContent = authState.authenticated
                ? `${greet}, ${authState.username}`
                : greet;
        }

        if (els.liveClock) {
            const days = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];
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
                els.authRoleText.textContent = "Operator: " + (authState.username || "Admin");
            } else {
                els.authRoleBadge.className = "pill pill-guest";
                els.authRoleText.textContent = "Guest";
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

        // Keep click events active so a guest tapping a switch opens the friendly login dialog
        protectedControls.forEach((btn) => {
            if (isAuth) {
                btn.classList.remove("auth-locked");
                btn.setAttribute("aria-disabled", "false");
                btn.title = btn.dataset.origTitle || "";
            } else {
                btn.classList.add("auth-locked");
                btn.setAttribute("aria-disabled", "true");
                btn.title = "Sign in to control this device";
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
                title: item.customTitle || "Object snapshot from the AI camera",
                meta: item.customMeta || "Captured automatically when an object is detected",
            };
        }
        const shapeName = SHAPE_LABEL[item.shape] || item.shape || "Object";
        const seqLabel = item.seq ? ` #${item.seq}` : item.capture_seq ? ` #${item.capture_seq}` : "";
        const confStr =
            item.confidence !== null && item.confidence !== undefined
                ? ` • Confidence ${Math.round(Number(item.confidence) * 100)}%`
                : "";
        const trayStr =
            item.conveyor_running === false
                ? " • Conveyor stopped"
                : item.target_cylinder
                ? ` • Tray ${item.target_cylinder}`
                : "";
        const timeStr = item.time ? `Captured at ${item.time}` : "Live snapshot";
        return {
            title: `Object snapshot${seqLabel}: ${shapeName}`,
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
                    els.snapshotModalCounter.textContent = `Image ${idx + 1} / ${list.length}`;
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
            username: username || "Operator",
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
                        username: String(parsed.username || "Operator"),
                    };
                }
            }
        } catch (_e) {}

        try {
            const legacyTok = sessionStorage.getItem(STORAGE_TOKEN_KEY) || "";
            if (legacyTok && legacyTok !== "demo-session") {
                return { token: legacyTok, username: "Operator" };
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
            errMsg || "Session expired — please sign in again",
            true
        );
    }

    function requireAuthOrPrompt() {
        if (authState.authenticated && authState.token) return true;
        openLoginModal();
        showToast("Sign in to unlock the control switches", false);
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

        // Restore instantly on page reload (0 ms) so the user can keep working without signing in again
        authState.authenticated = true;
        authState.username = saved.username;
        authState.token = saved.token;
        applyAuthUI();

        try {
            // Always send Authorization: Bearer for full compatibility with both old and new server.py on the Pi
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
            // Flaky network right after F5 -> keep the current session, do not log out on our own
        }
    }

    async function handleLoginSubmit(evt) {
        if (evt && typeof evt.preventDefault === "function") {
            evt.preventDefault();
        }
        const username = String(els.loginUsername ? els.loginUsername.value : "").trim();
        const password = String(els.loginPassword ? els.loginPassword.value : "");

        if (runtimeCfg.demoMode) {
            const demoLabel = username || "Operator";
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
            showToast("✨ Demo controls unlocked", false);
            return;
        }

        if (!username || !password) {
            if (els.loginError) {
                els.loginError.textContent = "Please enter both username and password.";
                els.loginError.style.display = "block";
            }
            return;
        }

        if (els.btnLoginSubmit) {
            els.btnLoginSubmit.disabled = true;
            els.btnLoginSubmit.textContent = "Signing in...";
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
                            "The web server on the Raspberry Pi is outdated. Sync the new web folder to the Pi and restart!";
                    } else {
                        els.loginError.textContent = data.error || "Incorrect username or password.";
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
            showToast("✨ Welcome " + authState.username + " — Controls unlocked!", false);
        } catch (_err) {
            if (els.loginError) {
                els.loginError.textContent = "Cannot connect to the Raspberry Pi web server.";
                els.loginError.style.display = "block";
            }
        } finally {
            if (els.btnLoginSubmit) {
                els.btnLoginSubmit.disabled = false;
                els.btnLoginSubmit.textContent = "Sign in";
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

        showToast("Signed out — Switched to Guest view", false);
    }

    // ==================================================
    // STATUS, WEATHER ATMOSPHERE & SMART-HOME RENDERING
    // ==================================================

    function setWebConnectionStatus(state, transportLabel) {
        if (!els.webBadge || !els.webText) return;
        els.webBadge.className = "pill";
        if (state === "online") {
            els.webBadge.classList.add("pill-online");
            els.webText.textContent = transportLabel || "Online";
        } else if (state === "demo") {
            els.webBadge.classList.add("pill-virtual");
            els.webText.textContent = "Demo mode";
            if (els.latencyTag) els.latencyTag.style.display = "none";
        } else if (state === "connecting") {
            els.webBadge.classList.add("pill-connecting");
            els.webText.textContent = "Connecting...";
        } else {
            els.webBadge.classList.add("pill-offline");
            els.webText.textContent = "Disconnected";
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
        lamp.textContent = "Pushing!";

        if (cylTimers[cylIndex]) {
            clearTimeout(cylTimers[cylIndex]);
        }
        cylTimers[cylIndex] = setTimeout(() => {
            box.classList.remove("active-push");
            lamp.textContent = "Ready";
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
                const p = DEMO_SPEED_PRESETS[optimisticLocks.levelVal] || 60;
                state.conveyor.level = optimisticLocks.levelVal;
                state.conveyor.target_percent = p;
                state.conveyor.target_ms = pwmToMs(p);
            }
        }

        return state;
    }

    function renderActiveObjects(vision) {
        if (!els.activeObjectsList) return;
        const rawList = Array.isArray(vision.active_objects) ? vision.active_objects : [];
        const items = rawList
            .filter((o) => o && o.id !== null && o.id !== undefined)
            .slice()
            .sort((a, b) => Number(a.id) - Number(b.id));
        if (els.activeObjectsCount) {
            els.activeObjectsCount.textContent = items.length.toLocaleString("en-US");
        }
        if (items.length === 0) {
            const emptyHtml = '<li class="active-objects-empty">No objects on the line</li>';
            if (els.activeObjectsList.dataset.signature !== "empty") {
                els.activeObjectsList.innerHTML = emptyHtml;
                els.activeObjectsList.dataset.signature = "empty";
            }
            return;
        }
        const signature = items
            .map((o) => `${o.id}:${o.shape || o.class_id}:${o.count}:${o.state || ""}`)
            .join("|");
        if (els.activeObjectsList.dataset.signature === signature) return;
        els.activeObjectsList.dataset.signature = signature;
        els.activeObjectsList.innerHTML = items
            .map((o) => {
                const shapeKey = o.shape || "";
                const shapeText = escapeHtml(SHAPE_LABEL[shapeKey] || shapeKey || "Object");
                const objId = escapeHtml(String(o.id));
                const remaining = Number(o.count);
                const countText = Number.isFinite(remaining) ? Math.max(0, remaining) : 0;
                const targetCyl = o.target_cylinder || SHAPE_TO_CYLINDER[shapeKey] || "";
                const stateText =
                    o.state === "in_transit"
                        ? `Pushing at Cylinder ${escapeHtml(String(targetCyl))}`
                        : "Waiting for the belt";
                const shapeClass = ["Cuboid", "Cube", "Cylinder"].includes(shapeKey)
                    ? ` active-object-${shapeKey.toLowerCase()}`
                    : "";
                return (
                    `<li class="active-object-item${shapeClass}">` +
                    `<span class="active-object-id">ID #${objId}</span>` +
                    `<span class="active-object-shape">${shapeText}</span>` +
                    `<span class="active-object-count" title="Remaining sensors before pushing">count ${countText}</span>` +
                    `<span class="active-object-state">${stateText}</span>` +
                    "</li>"
                );
            })
            .join("");
    }

    function renderState(incomingState, opts) {
        if (!incomingState) return;
        const isOptimistic = Boolean(opts && opts.optimistic);
        if (!isOptimistic) {
            latestState = incomingState;
        }
        const state = isOptimistic ? incomingState : applyOptimisticOverrides(incomingState);

        // 1. ESP32 controller board status
        if (state.esp32_connected && state.esp32_virtual) {
            els.espBadge.className = "pill pill-virtual";
            els.espText.textContent = "Board: Smart simulation";
        } else if (state.esp32_connected) {
            els.espBadge.className = "pill pill-online";
            els.espText.textContent = "Board: USB connected";
        } else {
            els.espBadge.className = "pill pill-offline";
            els.espText.textContent = "Board: Waiting for signal";
        }

        // 2. AI detection & conveyor status
        const detectionEnabled =
            state.detection && typeof state.detection.enabled === "boolean"
                ? state.detection.enabled
                : typeof state.detection_enabled === "boolean"
                ? state.detection_enabled
                : true;

        const conveyor = state.conveyor || {};
        const speedPct = Math.max(0, Math.min(100, Number(conveyor.speed_percent || 0)));
        const targetPct = Number(conveyor.target_percent || 60);
        const speedMs = Number(conveyor.speed_ms || 0);
        const maxMs = Number(conveyor.max_speed_ms || 0.20);
        const levelKey = conveyor.level || "medium";
        const levelLabel = LEVEL_LABEL[levelKey] || "Standard";
        const conveyorRunning = Boolean(conveyor.running);

        // 3. Update the two smart-home device tiles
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
                els.conveyorStatusText.textContent = `Running • ${levelLabel}`;
            } else if (speedPct > 0.2) {
                els.conveyorStatusText.textContent = "Slowing down...";
            } else {
                els.conveyorStatusText.textContent = "Idle";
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
                    ? "Watching automatically"
                    : "Watching (belt stopped)";
            } else {
                els.detectionStatusText.textContent = conveyorRunning
                    ? "Paused (belt still running)"
                    : "Paused";
            }
        }

        // 4. Speed gauge & three speed presets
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
                ? `${speedMs.toFixed(2)} m/s (${levelLabel})`
                : "Stopped";
        }

        const ratio = maxMs > 0 ? Math.max(0, Math.min(1, speedMs / maxMs)) : 0;
        const dashOffset = GAUGE_ARC_LENGTH * (1 - ratio);
        els.gaugeArc.style.strokeDashoffset = dashOffset.toFixed(2);

        els.speedPwmTag.textContent = `${levelLabel} • ${Math.round(speedPct)}%`;
        setActivePresetButton(levelKey);

        if (conveyorRunning || speedPct > 0.2) {
            els.modeBadge.className = "state-pill state-running";
            els.modeBadge.textContent = conveyorRunning ? "Running" : "Stopping...";
        } else {
            els.modeBadge.className = "state-pill state-stopped";
            els.modeBadge.textContent = "Idle";
        }

        if (!conveyorRunning && speedPct <= 0.2) {
            els.speedStateLabel.textContent = `Idle • ${levelLabel} preset selected (${targetPct}% PWM)`;
            els.beltStripes.style.animationPlayState = "paused";
        } else if (!conveyorRunning && speedPct > 0.2) {
            els.speedStateLabel.textContent = "Decelerating smoothly to 0 m/s...";
            const animDuration = Math.max(0.24, 1.5 - (speedPct / 100) * 1.2);
            els.beltStripes.style.animationDuration = animDuration.toFixed(2) + "s";
            els.beltStripes.style.animationPlayState = "running";
        } else {
            if (Math.abs(speedPct - targetPct) <= 1.5) {
                els.speedStateLabel.textContent = detectionEnabled
                    ? `Cruising steadily at ${levelLabel}`
                    : "Conveyor running free (AI vision paused)";
            } else if (speedPct < targetPct) {
                els.speedStateLabel.textContent = `Accelerating smoothly to ${levelLabel}...`;
            } else {
                els.speedStateLabel.textContent = `Adjusting speed to ${levelLabel}...`;
            }
            const animDuration = Math.max(0.24, 1.5 - (speedPct / 100) * 1.2);
            els.beltStripes.style.animationDuration = animDuration.toFixed(2) + "s";
            els.beltStripes.style.animationPlayState = "running";
        }

        // 5. AI camera view & hero card atmosphere
        const vision = state.vision || {};
        const vStage = !detectionEnabled ? "paused" : vision.stage || "idle";
        const vShape = vision.shape;
        const vShapeLabel = vShape ? SHAPE_LABEL[vShape] || vShape : "";
        const vConfPct =
            vision.confidence !== null && vision.confidence !== undefined
                ? Math.round(Number(vision.confidence) * 100)
                : null;
        const vTargetCyl = vision.target_cylinder;
        const inTransit = Number(vision.in_transit_count || 0);

        if (els.detectText) {
            els.detectText.textContent = detectionEnabled ? "Watching" : "Paused";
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
                els.aiPerfMetric.textContent = detectionEnabled ? "Ready" : "Paused";
            }
        }
        if (els.inTransitMetric) {
            els.inTransitMetric.textContent =
                inTransit > 0 ? `${inTransit} object${inTransit === 1 ? "" : "s"} heading to trays` : "All clear";
        }

        renderActiveObjects(vision);

        if (els.visionCard) {
            els.visionCard.className = "vision-widget stage-" + vStage;
        }

        // Snapshot storage on the Pi (max 10,000 images)
        if (els.snapshotCountBadge) {
            const snapStore = state.snapshot_storage || {};
            const curCount = Number(snapStore.count || 0);
            const maxCount = Number(snapStore.max || 10000);
            els.snapshotCountBadge.textContent = `${curCount.toLocaleString("en-US")} / ${maxCount.toLocaleString("en-US")} images`;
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
                const snapShapeLabel = SHAPE_LABEL[snapShapeKey] || snapShapeKey || "Object";
                const snapConfVal =
                    vStage === "confirmed" && vConfPct !== null
                        ? vConfPct
                        : vision.last_snapshot_confidence !== null &&
                          vision.last_snapshot_confidence !== undefined
                        ? Math.round(Number(vision.last_snapshot_confidence) * 100)
                        : null;
                const snapTimeStr = vision.last_snapshot_time || "";
                let captionStr = "";
                if (vStage === "scanning" && vShapeLabel) {
                    captionStr = `🔍 Locking target: ${vShapeLabel}...`;
                } else if (vStage === "confirmed") {
                    captionStr =
                        `📸 Just captured: ${snapShapeLabel}` + (snapConfVal ? ` • ${snapConfVal}%` : "");
                } else {
                    captionStr =
                        `Latest snapshot: ${snapShapeLabel}` + (snapTimeStr ? ` • ${snapTimeStr}` : "");
                }
                if (els.visionSnapCaption) {
                    els.visionSnapCaption.textContent = captionStr;
                }
                els.visionSnapBtn.dataset.snapUrl = liveSnapUrl;
                els.visionSnapBtn.dataset.snapTitle = `Camera AI: ${snapShapeLabel}`;
                els.visionSnapBtn.dataset.snapMeta =
                    (snapTimeStr ? `Captured at ${snapTimeStr}` : "Live snapshot") +
                    (snapConfVal ? ` • Confidence ${snapConfVal}%` : "");
            } else {
                els.visionSnapBtn.style.display = "none";
                els.visionSnapBtn.dataset.snapUrl = "";
                setImgSrcNoFlicker(els.visionSnapImg, "");
            }
        }

        if (vStage === "paused") {
            setVisionIcon("paused");
            els.visionConfBadge.textContent = "Paused";
            els.visionStatusTitle.textContent = "AI vision is paused";
            els.visionStatusSub.textContent = conveyorRunning
                ? "The conveyor keeps running as you set"
                : "Turn AI vision back on to resume detection";
        } else if (vStage === "confirmed" && vShape) {
            setVisionIcon(vShape);
            els.visionConfBadge.textContent = vConfPct ? `${vConfPct}% confident` : "Confirmed";
            els.visionStatusTitle.textContent = `Detected: ${vShapeLabel}!`;
            els.visionStatusSub.textContent = conveyorRunning
                ? vTargetCyl
                    ? `Heading smoothly to Tray ${vTargetCyl}`
                    : "Sorting command sent to the conveyor"
                : `Conveyor stopped • Start the belt to send it to Tray ${vTargetCyl || 1}`;
            if (!isFirstRender) {
                flashShapeLiveTag(
                    vShape,
                    conveyorRunning
                        ? `→ Heading to Tray ${vTargetCyl || ""}`
                        : "👁️ Under the camera",
                    2400
                );
            }
        } else if (vStage === "scanning" && vShape) {
            setVisionIcon(vShape);
            els.visionConfBadge.textContent = vConfPct ? `Scanning ${vConfPct}%` : "Scanning...";
            els.visionStatusTitle.textContent = `Detected ${vShapeLabel}...`;
            els.visionStatusSub.textContent = "Holding steady to confirm the 3D shape";
        } else {
            setVisionIcon("idle");
            els.visionConfBadge.textContent = "Live";
            els.visionStatusTitle.textContent = "Watching the detection zone";
            els.visionStatusSub.textContent = conveyorRunning
                ? "Place a 3D shape on the belt to sort it automatically"
                : "Conveyor stopped • Objects under the camera are still detected instantly";
        }

        // Update the hero card headline and summary
        if (els.heroCard && els.heroHeadline && els.heroSummary) {
            if (vStage === "confirmed" && vShape) {
                els.heroCard.className = "hero-card mood-detect";
                els.heroHeadline.textContent = conveyorRunning
                    ? `Just detected ${vShapeLabel}!`
                    : `Detected ${vShapeLabel} (belt stopped)`;
                els.heroSummary.textContent = conveyorRunning
                    ? `AI vision detected ${vShapeLabel}` +
                      (vConfPct ? ` with ${vConfPct}% confidence` : "") +
                      ` and queued the Tray ${vTargetCyl || 1} arm to receive it.`
                    : `The AI camera is live and sees ${vShapeLabel}` +
                      (vConfPct ? ` (${vConfPct}%)` : "") +
                      `. If you start the belt now, the object will be sent to Tray ${vTargetCyl || 1}.`;
            } else if (vStage === "scanning" && vShape) {
                els.heroCard.className = "hero-card mood-detect";
                els.heroHeadline.textContent = `Looking at ${vShapeLabel}...`;
                els.heroSummary.textContent =
                    "A new object just entered the Pi 5 camera frame — the system is locking on to it.";
            } else if (conveyorRunning && detectionEnabled) {
                els.heroCard.className = "hero-card mood-active";
                els.heroHeadline.textContent = "Everything is running smoothly";
                els.heroSummary.textContent =
                    `The belt is cruising at ${levelLabel} (${speedMs.toFixed(2)} m/s) and ` +
                    "the AI camera is ready to sort each item.";
            } else if (conveyorRunning && !detectionEnabled) {
                els.heroCard.className = "hero-card mood-manual";
                els.heroHeadline.textContent = "Conveyor running free";
                els.heroSummary.textContent =
                    "AI detection is paused by your choice — objects on the belt pass straight through without triggering any cylinder.";
            } else if (!conveyorRunning && detectionEnabled) {
                els.heroCard.className = "hero-card mood-calm";
                els.heroHeadline.textContent = "Conveyor stopped • AI camera still on";
                els.heroSummary.textContent =
                    "AI vision is still detecting live under the lens. You can place a 3D shape to test right away or start the belt to sort.";
            } else {
                els.heroCard.className = "hero-card mood-calm";
                els.heroHeadline.textContent = "System is idle";
                els.heroSummary.textContent =
                    "Both the conveyor and AI vision are paused. Tap a switch below at any time to resume.";
            }
        }

        // 6. Per-tray item counters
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
            const shapeLabel = SHAPE_LABEL[shape] || shape;

            els.counts[shape].textContent = String(val);
            els.bars[shape].style.width = sharePct + "%";
            if (els.shares[shape]) {
                els.shares[shape].textContent =
                    total > 0 ? `${sharePct}% of the batch` : "No items yet";
            }

            if (shapeToCyl[shape]) {
                els.trays[shape].textContent = "Tray " + shapeToCyl[shape];
            }

            // Show the latest snapshot for each shape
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
                const timeLabel = snapRec.time ? `At ${snapRec.time}` : "Just now";
                const capSeq = Number(snapRec.capture_seq || detectedByShape[shape] || 0);
                const seqSuffix = capSeq > 0 ? ` #${capSeq}` : "";
                if (titleEl) {
                    titleEl.textContent = `${shapeLabel} snapshot${seqSuffix}`;
                }
                if (subEl) {
                    subEl.textContent =
                        timeLabel +
                        (confLabel ? ` • Confidence ${confLabel}` : "") +
                        " • Tap to enlarge";
                }
                if (btnEl) {
                    btnEl.disabled = false;
                    btnEl.dataset.snapUrl = shapeSnapUrl;
                    btnEl.dataset.snapTitle = `Snapshot: ${shapeLabel}${seqSuffix}`;
                    btnEl.dataset.snapMeta =
                        timeLabel + (confLabel ? ` • Confidence ${confLabel}` : "");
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
                if (titleEl) titleEl.textContent = "No snapshot yet";
                if (subEl) subEl.textContent = `Captured automatically when a ${shapeLabel.toLowerCase()} is detected`;
                if (btnEl) {
                    btnEl.disabled = true;
                    btnEl.dataset.snapUrl = "";
                }
            }
            previousSnapUrls[shape] = shapeSnapUrl;

            if (!isFirstRender && val > (previousCounts[shape] || 0)) {
                triggerPulse(els.cards[shape], "pulse", 950);
                flashShapeLiveTag(shape, "✓ Arrived in tray!", 1800);
            }
            previousCounts[shape] = val;
        });

        // 7. Pneumatic arms, full snapshot gallery & full object log
        els.lastRawMsg.textContent = state.last_cylinder_message || "Waiting for new activity";

        for (let i = 1; i <= 3; i++) {
            const cData = cylinders["xilanh" + i] || {};
            const mapped = cData.mapped_class;
            els.cylClasses[i].textContent = SHAPE_LABEL[mapped] || mapped || "--";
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
                // Backward compatibility with older server.py versions without the /api/history route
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
            // Will resync automatically on the next status message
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
        const shapeName = SHAPE_LABEL[rec.shape] || rec.shape || "Object";
        const seqNum = rec.seq || displaySeq || rec.capture_seq || "";
        const shapeSeq = rec.capture_seq ? ` #${rec.capture_seq}` : "";
        const confPct =
            rec.confidence !== null && rec.confidence !== undefined
                ? `${Math.round(Number(rec.confidence) * 100)}%`
                : "";
        const destText =
            rec.conveyor_running === false
                ? "Belt stopped"
                : rec.target_cylinder
                ? `Tray ${rec.target_cylinder}`
                : "AI camera";
        const timeText = rec.time || "--:--:--";

        return (
            `<button type="button" class="snap-gallery-card" data-snap-key="${escapeHtml(
                rec.key
            )}" data-snap-url="${escapeHtml(imgUrl)}" title="Tap to enlarge ${escapeHtml(
                shapeName + shapeSeq
            )}">` +
            `<div class="snap-card-media">` +
            `<img src="${escapeHtml(imgUrl)}" alt="${escapeHtml(
                shapeName + shapeSeq
            )}" loading="lazy" decoding="async" />` +
            (seqNum ? `<span class="snap-card-seq">#${escapeHtml(seqNum)}</span>` : "") +
            (confPct ? `<span class="snap-card-conf">${escapeHtml(confPct)}</span>` : "") +
            `</div>` +
            `<div class="snap-card-body">` +
            `<div class="snap-card-title-row">` +
            `<span class="snap-card-shape">${escapeHtml(shapeName + shapeSeq)}</span>` +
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
        const shapeName = SHAPE_LABEL[evt.shape] || evt.shape || "Object";
        const idLabel = evt.id ? `#${evt.id}` : "";
        const objLabel = evt.object_id ? `ID #${evt.object_id}` : "";

        if (evt.kind === "detect") {
            const confStr =
                evt.confidence !== null && evt.confidence !== undefined
                    ? ` (${Math.round(Number(evt.confidence) * 100)}%)`
                    : "";
            let destStr = "";
            if (evt.conveyor_running === false) {
                destStr = " • Detected while the conveyor was stopped";
            } else if (evt.target_cylinder) {
                destStr = ` → routed to Tray ${evt.target_cylinder}`;
            }
            const evtSnapUrl = resolveSnapshotUrl(evt.snapshot_url);
            const thumbHtml = evtSnapUrl
                ? `<button type="button" class="evt-thumb-btn" data-snap-url="${escapeHtml(
                      evtSnapUrl
                  )}" data-snap-title="${escapeHtml(
                      "Snapshot: " + shapeName + (objLabel ? " (" + objLabel + ")" : "")
                  )}" data-snap-meta="${escapeHtml(
                      "Captured at " + evt.time + confStr
                  )}" title="Tap to view the object snapshot"><img src="${escapeHtml(
                      evtSnapUrl
                  )}" alt="${escapeHtml(shapeName)}" loading="lazy" decoding="async" /></button>`
                : "";
            return (
                `<li data-evt-id="${escapeHtml(evt.id)}">` +
                `<span class="evt-left">` +
                (idLabel ? `<span class="evt-id-tag">${escapeHtml(idLabel)}</span>` : "") +
                `<span class="evt-time">${escapeHtml(evt.time)}</span>` +
                `<span class="evt-badge evt-badge-detect">AI detected</span>` +
                thumbHtml +
                `<span>Detected <strong>${escapeHtml(shapeName)}</strong>` +
                (objLabel ? ` <span class="evt-obj-tag">${escapeHtml(objLabel)}</span>` : "") +
                `${escapeHtml(confStr)}${escapeHtml(destStr)}</span>` +
                `</span>` +
                `<span class="evt-raw">${escapeHtml(evt.raw)}</span>` +
                `</li>`
            );
        }

        if (evt.kind === "miss") {
            const missCyl = evt.miss_cylinder || evt.target_cylinder;
            const missSnapUrl = resolveSnapshotUrl(evt.snapshot_url);
            const missThumbHtml = missSnapUrl
                ? `<button type="button" class="evt-thumb-btn" data-snap-url="${escapeHtml(
                      missSnapUrl
                  )}" data-snap-title="${escapeHtml(
                      "Snapshot: " + shapeName + (objLabel ? " (" + objLabel + ")" : "")
                  )}" data-snap-meta="${escapeHtml(
                      "Missed at " + evt.time
                  )}" title="Tap to view the object snapshot"><img src="${escapeHtml(
                      missSnapUrl
                  )}" alt="${escapeHtml(shapeName)}" loading="lazy" decoding="async" /></button>`
                : "";
            return (
                `<li data-evt-id="${escapeHtml(evt.id)}">` +
                `<span class="evt-left">` +
                (idLabel ? `<span class="evt-id-tag">${escapeHtml(idLabel)}</span>` : "") +
                `<span class="evt-time">${escapeHtml(evt.time)}</span>` +
                `<span class="evt-badge evt-badge-miss">Missed</span>` +
                missThumbHtml +
                `<span><strong>${escapeHtml(shapeName)}</strong>` +
                (objLabel ? ` <span class="evt-obj-tag">${escapeHtml(objLabel)}</span>` : "") +
                ` missed Cylinder ${escapeHtml(String(missCyl || "?"))} — object discarded</span>` +
                `</span>` +
                `<span class="evt-raw">${escapeHtml(evt.raw)}</span>` +
                `</li>`
            );
        }

        const cylLabel =
            evt.cylinders && evt.cylinders.length
                ? "Tray " + evt.cylinders.join(", ")
                : "Tray";
        const pushSeqSuffix = evt.push_seq ? ` #${evt.push_seq}` : "";
        const pushSnapUrl = resolveSnapshotUrl(evt.snapshot_url);
        const pushThumbHtml = pushSnapUrl
            ? `<button type="button" class="evt-thumb-btn" data-snap-url="${escapeHtml(
                  pushSnapUrl
              )}" data-snap-title="${escapeHtml(
                  "Object sorted into " + cylLabel + ": " + shapeName + (objLabel ? " (" + objLabel + ")" : "")
              )}" data-snap-meta="${escapeHtml(
                  "Sorted at " + evt.time
              )}" title="Tap to view the object snapshot"><img src="${escapeHtml(
                  pushSnapUrl
              )}" alt="${escapeHtml(shapeName)}" loading="lazy" decoding="async" /></button>`
            : "";
        return (
            `<li data-evt-id="${escapeHtml(evt.id)}">` +
            `<span class="evt-left">` +
            (idLabel ? `<span class="evt-id-tag">${escapeHtml(idLabel)}</span>` : "") +
            `<span class="evt-time">${escapeHtml(evt.time)}</span>` +
            `<span class="evt-badge evt-badge-push">Sorted</span>` +
            pushThumbHtml +
            `<span><strong>${escapeHtml(cylLabel)}</strong> received <strong>${escapeHtml(
                shapeName
            )}</strong>` +
            (objLabel ? ` <span class="evt-obj-tag">${escapeHtml(objLabel)}</span>` : "") +
            (pushSeqSuffix ? escapeHtml(pushSeqSuffix) : "") +
            `</span>` +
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
            els.snapFilterCounts.all.textContent = allSnaps.length.toLocaleString("en-US");
        }
        SHAPES.forEach((sh) => {
            if (els.snapFilterCounts[sh]) {
                els.snapFilterCounts[sh].textContent = shapeCounts[sh].toLocaleString("en-US");
            }
            const viewAllBtn = els.snapViewAllBtns[sh];
            if (viewAllBtn) {
                if (shapeCounts[sh] > 0) {
                    viewAllBtn.style.display = "";
                    viewAllBtn.textContent = `View all ${shapeCounts[sh].toLocaleString("en-US")} images →`;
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
                    ? `All: ${allSnaps.length.toLocaleString("en-US")} images`
                    : `Filtered: ${filtered.length.toLocaleString("en-US")} / ${allSnaps.length.toLocaleString("en-US")} images`;
        }

        if (!els.snapshotGallery) return;

        if (filtered.length === 0) {
            if (galleryDomState.count !== 0 || galleryDomState.filter !== activeFilter) {
                const emptyText =
                    allSnaps.length === 0
                        ? "No object snapshots in this batch yet — every detected object is saved and shown here automatically!"
                        : `No snapshots in the ${SHAPE_LABEL[activeFilter] || activeFilter} group yet.`;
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
            els.logKindCounts.all.textContent = allEvts.length.toLocaleString("en-US");
        }
        if (els.logKindCounts.detect) {
            els.logKindCounts.detect.textContent = detectCnt.toLocaleString("en-US");
        }
        if (els.logKindCounts.push) {
            els.logKindCounts.push.textContent = pushCnt.toLocaleString("en-US");
        }

        const kindFilter = historyStore.logKindFilter;
        const shapeFilter = historyStore.logShapeFilter;
        const filtered = allEvts.filter((evt) => {
            if (kindFilter !== "all") {
                if (kindFilter === "push") {
                    if (evt.kind !== "push" && evt.kind !== "miss") return false;
                } else if (evt.kind !== kindFilter) {
                    return false;
                }
            }
            if (shapeFilter !== "all" && evt.shape !== shapeFilter) return false;
            return true;
        });

        if (els.logTotalBadge) {
            els.logTotalBadge.textContent =
                kindFilter === "all" && shapeFilter === "all"
                    ? `All: ${allEvts.length.toLocaleString("en-US")} log entries`
                    : `Filtered: ${filtered.length.toLocaleString("en-US")} / ${allEvts.length.toLocaleString("en-US")} log entries`;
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
                        ? "No activity in this session yet — start the conveyor or place an object under the camera to begin!"
                        : "No log entries match the current filter.";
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
                ? "Collapse scrolling box"
                : "Expand all";
        }
        if (els.eventLogContainer && els.btnLogExpand) {
            els.eventLogContainer.classList.toggle("is-expanded", historyStore.logExpanded);
            els.btnLogExpand.classList.toggle("is-expanded", historyStore.logExpanded);
            els.btnLogExpand.textContent = historyStore.logExpanded
                ? "Collapse scrolling box"
                : "Expand all";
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
                active_objects: demoSim.activeObjects.map(function (o) {
                    return Object.assign({}, o);
                }),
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
                slow: { pwm_percent: 30, speed_ms: pwmToMs(30) },
                medium: { pwm_percent: 60, speed_ms: pwmToMs(60) },
                fast: { pwm_percent: 90, speed_ms: pwmToMs(90) },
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

            if (demoSim.running) {
                for (let oi = 0; oi < demoSim.activeObjects.length; oi++) {
                    const o = demoSim.activeObjects[oi];
                    if (o.count > 0) o.count -= 1;
                }
                demoSim.vision.in_transit_count = demoSim.activeObjects.length;
            }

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

                    demoSim.objSeq += 1;
                    const newObjId = demoSim.objSeq;
                    demoSim.activeObjects.push({
                        id: newObjId,
                        class_id: picked.cid,
                        shape: picked.name,
                        target_cylinder: picked.cyl,
                        count: picked.cyl,
                        state: demoSim.running ? "in_transit" : "confirmed",
                        snapshot_url: snapDataUrl,
                    });
                    demoSim.vision.object_id = newObjId;
                    demoSim.vision.stage = "confirmed";
                    demoSim.vision.shape = picked.name;
                    demoSim.vision.target_cylinder = picked.cyl;
                    demoSim.vision.confidence = conf;
                    demoSim.vision.in_transit_count = demoSim.running ? demoSim.activeObjects.length : 0;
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
                        object_id: newObjId,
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
                        object_id: newObjId,
                        raw: demoSim.running
                            ? `camera:${picked.name.toLowerCase()} -> tray ${picked.cyl}`
                            : `camera:${picked.name.toLowerCase()} [belt stopped]`,
                    });
                    if (demoSim.recentEvents.length > MAX_CLIENT_EVENTS) {
                        demoSim.recentEvents.pop();
                    }
                } else if (cycle === 9 && demoSim.activeItem) {
                    demoSim.vision.stage = "idle";
                    demoSim.vision.shape = null;
                    demoSim.vision.confidence = null;
                    demoSim.vision.snapshot_url = null;
                    demoSim.vision.object_id = null;
                } else if (cycle === 12 && demoSim.activeItem) {
                    if (demoSim.running) {
                        const picked = demoSim.activeItem;
                        const pushedObj = demoSim.activeObjects.shift();
                        const pushedObjId = pushedObj ? pushedObj.id : null;
                        demoSim.counts[picked.name] += 1;
                        demoSim.cylCounts[picked.cyl] += 1;
                        demoSim.vision.in_transit_count = demoSim.activeObjects.length;
                        demoSim.eventSeq += 1;

                        const rawLine =
                            `xilanh1:${picked.cyl === 1 ? "y" : "n"}, ` +
                            `xilanh2:${picked.cyl === 2 ? "y" : "n"}, ` +
                            `xilanh3:${picked.cyl === 3 ? "y" : "n"}, ` +
                            `class_id:${picked.cid}` +
                            (pushedObjId !== null ? `, id:${pushedObjId}` : "");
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
                            object_id: pushedObjId,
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

        // If the Pi runs the new server.py, send text/plain to skip the CORS OPTIONS preflight;
        // If the Pi runs an older server.py (no vision field), send the standard Authorization: Bearer to avoid 401!
        const useFastSimplePost = isCrossOrigin && serverSupportsBodyToken;
        const headers = useFastSimplePost
            ? { "Content-Type": "text/plain;charset=UTF-8" }
            : buildAuthHeaders({ "Content-Type": "application/json" });

        let res = await fetch(apiUrl(endpoint), {
            method: "POST",
            headers: headers,
            body: JSON.stringify(bodyObj),
        });

        // Safety fallback: if the fast POST gets a 401 from a different server version, retry at once with the standard Bearer header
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
                targetRun ? "▶️ Conveyor started smoothly" : "⏹️ Conveyor stopped safely",
                false
            );
            return;
        }

        // Update the UI instantly (0 ms optimistic UI)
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
                showToast(reply.error || "Unable to control the conveyor", true);
                return;
            }
            if (reply.state) {
                renderState(reply.state);
            }
            showToast(
                targetRun ? "▶️ Conveyor started" : "⏹️ Conveyor stopped",
                false
            );
        } catch (_err) {
            optimisticLocks.runningUntil = 0;
            if (latestState) renderState(latestState);
            showToast("Lost connection to the Raspberry Pi web server", true);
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
                    ? "👁️ AI vision enabled"
                    : "😌 AI vision paused (conveyor still running)",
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
                showToast(reply.error || "Unable to change the detection state", true);
                return;
            }
            if (reply.state) {
                renderState(reply.state);
            }
            showToast(
                targetEnabled
                    ? "👁️ AI vision enabled"
                    : "😌 AI vision paused (conveyor still running)",
                false
            );
        } catch (_err) {
            optimisticLocks.detectionUntil = 0;
            if (latestState) renderState(latestState);
            showToast("Lost connection to the Raspberry Pi web server", true);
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
            const label = LEVEL_LABEL[level] || level;
            const suffix = demoSim.running ? "" : " (Start the conveyor to run)";
            showToast(
                `⚡ ${label} mode selected: ${pwmToMs(pwm).toFixed(2)} m/s${suffix}`,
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
                showToast(reply.error || "Unable to change the conveyor speed", true);
                return;
            }
            if (reply.state) {
                renderState(reply.state);
            }
            const label = LEVEL_LABEL[reply.level || level] || level;
            const suffix = reply.running === false ? " (Tap the Conveyor switch to run)" : "";
            showToast(
                `⚡ ${label} mode: ${Number(reply.speed_ms || pwmToMs(DEMO_SPEED_PRESETS[level])).toFixed(2)} m/s${suffix}`,
                false
            );
        } catch (_err) {
            optimisticLocks.levelUntil = 0;
            if (latestState) renderState(latestState);
            showToast("Lost connection to the Raspberry Pi web server", true);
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
            showToast("✨ New batch started & snapshot folder cleared", false);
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
                        ? `✨ New batch started & ${removedCnt.toLocaleString("en-US")} snapshots deleted on the Pi`
                        : "✨ New batch started & snapshot folder cleaned on the Pi";
                showToast(msg, false);
            }
        } catch (_err) {
            showToast("Unable to reach the server to reset the counters", true);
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
                setWebConnectionStatus("online", sseSource ? "Online" : "Synced");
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
                setWebConnectionStatus("online", "Online");
                stopPollingFallback();
            }
        };

        source.onmessage = function (event) {
            if (wsConnected) return;
            try {
                const snapshot = JSON.parse(event.data);
                setWebConnectionStatus("online", "Online");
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

        // If the WebSocket has not connected after 2 s (mobile network/proxy), enable SSE in parallel so nothing waits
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
            setWebConnectionStatus("online", "Online");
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

            // If the Pi runs an older server.py without /api/ws (no vision field), keep the smooth SSE channel
            if (latestState && !latestState.vision) {
                return;
            }
            if (wsReconnectTimer) clearTimeout(wsReconnectTimer);
            const waitMs = wsBackoffMs;
            wsBackoffMs = Math.min(6000, Math.round(wsBackoffMs * 1.6));
            wsReconnectTimer = setTimeout(connectWebSocket, waitMs);
        };
    }

    // Refresh the connection automatically when the user reopens the browser tab on phone / desktop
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
                els.btnTogglePw.textContent = currentlyMasked ? "Hide" : "Show";
            } else {
                const isHidden = els.loginPassword.type === "password";
                els.loginPassword.type = isHidden ? "text" : "password";
                els.btnTogglePw.textContent = isHidden ? "Hide" : "Show";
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
            els.btnServerCfgLabel.textContent = runtimeCfg.apiBase ? "Change Pi station" : "Connect real Pi";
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
