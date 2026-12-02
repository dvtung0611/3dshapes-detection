// app.js - Frontend thời gian thực cho Hệ Thống Phân Loại Vật Thể 3D
// Hỗ trợ chạy trực tiếp trên Raspberry Pi 5 VÀ chạy trên GitHub Pages (Chế độ Demo + Kết nối Pi từ xa)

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
        targetPwm: DEMO_SPEED_PRESETS.medium,
        level: "medium",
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

        // 3. Tốc độ băng tải (m/s) & 3 mức Slow / Medium / Fast
        const conveyor = state.conveyor || {};
        const speedPct = Math.max(0, Math.min(100, Number(conveyor.speed_percent || 0)));
        const targetPct = Number(conveyor.target_percent || 0);
        const speedMs = Number(conveyor.speed_ms || 0);
        const maxMs = Number(conveyor.max_speed_ms || 0.20);
        const levelKey = conveyor.level || "medium";
        const levelLabel = LEVEL_LABELS[levelKey] || "Medium";

        els.speedValue.textContent = speedMs.toFixed(2);
        els.gaugeMaxLabel.textContent = maxMs.toFixed(2) + " m/s";

        const ratio = maxMs > 0 ? Math.max(0, Math.min(1, speedMs / maxMs)) : 0;
        const dashOffset = GAUGE_ARC_LENGTH * (1 - ratio);
        els.gaugeArc.style.strokeDashoffset = dashOffset.toFixed(2);

        els.speedPwmTag.textContent = `${levelLabel} • ${Math.round(speedPct)}% PWM`;
        setActivePresetButton(levelKey);

        if (conveyor.running || speedPct > 0.2) {
            els.modeBadge.className = "mode-badge mode-automatic";
            els.modeBadge.textContent = "Đang chạy";
        } else {
            els.modeBadge.className = "mode-badge mode-stopped";
            els.modeBadge.textContent = "Đang dừng";
        }

        if (speedPct <= 0.2) {
            els.speedStateLabel.textContent = `Mức đã chọn: ${levelLabel} (${targetPct}% PWM)`;
            els.beltStripes.style.animationPlayState = "paused";
        } else {
            if (Math.abs(speedPct - targetPct) <= 1.2) {
                els.speedStateLabel.textContent = "Đang chạy ổn định";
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
                target_percent: demoSim.targetPwm,
                speed_ms: pwmToMs(demoSim.currentPwm),
                target_ms: pwmToMs(demoSim.targetPwm),
                max_speed_ms: DEMO_MAX_SPEED_MS,
                level: demoSim.level,
                mode: "automatic",
                running: true,
            },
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
            const diff = demoSim.targetPwm - demoSim.currentPwm;
            if (Math.abs(diff) <= 2.5) {
                demoSim.currentPwm = demoSim.targetPwm;
            } else if (diff > 0) {
                demoSim.currentPwm = Math.round((demoSim.currentPwm + 2.5) * 10) / 10;
            } else {
                demoSim.currentPwm = Math.round((demoSim.currentPwm - 2.5) * 10) / 10;
            }

            demoSim.tick += 1;
            if (demoSim.tick > 0 && demoSim.tick % 14 === 0) {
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

    async function requestSpeedChange(level) {
        setActivePresetButton(level);

        if (runtimeCfg.demoMode) {
            const pwm = DEMO_SPEED_PRESETS[level];
            if (!pwm) return;
            demoSim.level = level;
            demoSim.targetPwm = pwm;
            renderState(buildDemoSnapshot());
            const label = LEVEL_LABELS[level] || level;
            showToast(
                `✓ Đã chọn mức ${label}: ${pwmToMs(pwm).toFixed(2)} m/s (${pwm}% PWM)`,
                false
            );
            return;
        }

        try {
            const res = await fetch(apiUrl("/api/speed"), {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ level: level }),
            });
            const data = await res.json();
            if (!res.ok) {
                showToast(data.error || "Không thể đổi tốc độ băng tải", true);
                return;
            }
            const label = LEVEL_LABELS[data.level] || level;
            showToast(
                `✓ Đã chọn mức ${label}: ${Number(data.speed_ms).toFixed(2)} m/s (${data.pwm_percent}% PWM)`,
                false
            );
        } catch (_err) {
            showToast("Mất kết nối tới Raspberry Pi Web Server", true);
        }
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
                "Nhập địa chỉ HTTPS của Raspberry Pi Web Server (ví dụ qua Cloudflare Tunnel: https://xxxx.trycloudflare.com).\n\nĐể trống rồi bấm OK nếu muốn chạy Chế độ Mô phỏng (Demo) ngay trên GitHub Pages:",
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
            const res = await fetch(apiUrl("/api/reset"), { method: "POST" });
            if (res.ok) {
                const payload = await res.json();
                previousCounts = { Cube: 0, Cuboid: 0, Cylinder: 0 };
                renderState(payload.state);
                showToast("✓ Đã đặt lại bộ đếm sản lượng về 0", false);
            }
        } catch (_err) {
            showToast("Không thể kết nối tới Server để đặt lại bộ đếm", true);
        }
    });

    if (runtimeCfg.demoMode) {
        startClientDemoSimulation();
    } else {
        fetchStatusOnce();
        connectSSE();
    }
})();
