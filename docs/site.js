(() => {
  "use strict";

  const prefersReducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;

  // Mobile navigation drawer
  const navToggle = document.querySelector(".nav-toggle");
  const mobileNav = document.getElementById("mobile-nav");
  if (navToggle && mobileNav) {
    navToggle.addEventListener("click", () => {
      const open = navToggle.getAttribute("aria-expanded") === "true";
      navToggle.setAttribute("aria-expanded", String(!open));
      mobileNav.hidden = open;
    });
    mobileNav.querySelectorAll("a").forEach((link) => {
      link.addEventListener("click", () => {
        navToggle.setAttribute("aria-expanded", "false");
        mobileNav.hidden = true;
      });
    });
  }

  // Tabbed quick start
  const tabButtons = Array.from(document.querySelectorAll(".tab-btn"));
  const tabPanels = Array.from(document.querySelectorAll(".tab-panel"));
  tabButtons.forEach((btn) => {
    btn.addEventListener("click", () => {
      const target = btn.dataset.tab;
      tabButtons.forEach((b) => {
        const active = b === btn;
        b.classList.toggle("is-active", active);
        b.setAttribute("aria-selected", String(active));
      });
      tabPanels.forEach((panel) => {
        const match = panel.id === `panel-${target}`;
        panel.hidden = !match;
        panel.classList.toggle("is-active", match);
      });
    });
  });

  // Copy buttons
  document.querySelectorAll(".copy-btn").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const targetId = btn.dataset.copyTarget;
      const codeEl = targetId ? document.getElementById(targetId) : null;
      if (!codeEl) return;
      const text = codeEl.textContent || "";
      try {
        await navigator.clipboard.writeText(text);
      } catch {
        const ta = document.createElement("textarea");
        ta.value = text;
        ta.setAttribute("readonly", "");
        ta.style.position = "fixed";
        ta.style.opacity = "0";
        document.body.appendChild(ta);
        ta.select();
        document.execCommand("copy");
        document.body.removeChild(ta);
      }
      btn.textContent = "Copied";
      btn.classList.add("is-copied");
      window.setTimeout(() => {
        btn.textContent = "Copy";
        btn.classList.remove("is-copied");
      }, 1800);
    });
  });

  // Simulator DOM references
  const simStage = document.getElementById("sim-stage");
  const island = document.getElementById("glass-island");
  const islandTitle = document.getElementById("island-title");
  const islandDetail = document.getElementById("island-detail");
  const islandCounter = document.getElementById("island-counter");
  const islandStopBtn = document.getElementById("island-stop-btn");
  const islandConfirmRow = document.getElementById("island-confirm-row");
  const tier2Badge = document.getElementById("tier2-badge");
  const confirmPrompt = document.getElementById("confirm-prompt");
  const confirmTimerBar = document.getElementById("confirm-timer-bar");
  const islandYesBtn = document.getElementById("island-yes-btn");
  const islandNoBtn = document.getElementById("island-no-btn");

  const cursorLayer = document.getElementById("doit-cursor-layer");
  const cursorTag = document.getElementById("doit-cursor-tag");
  const rippleEl = document.getElementById("doit-ripple");

  const deskEnvText = document.getElementById("desk-env-text");
  const deskStatusPill = document.getElementById("desk-status-pill");
  const simCompLabel = document.getElementById("sim-comp-label");
  const simRouteLabel = document.getElementById("sim-route-label");

  const winChromium = document.getElementById("win-chromium");
  const chromiumTitle = document.getElementById("chromium-title");
  const chromiumBadge = document.getElementById("chromium-badge");
  const chromiumUrl = document.getElementById("chromium-url");
  const ytView = document.getElementById("yt-view");
  const ytSearchText = document.getElementById("yt-search-text");
  const mailView = document.getElementById("mail-view");
  const simSendBtn = document.getElementById("sim-send-btn");
  const mailSentBanner = document.getElementById("mail-sent-banner");

  const winFiles = document.getElementById("win-files");
  const transferLabel = document.getElementById("transfer-progress-label");
  const transferFill = document.getElementById("transfer-fill");

  const phoneWrap = document.getElementById("phone-mirror-wrap");
  const phoneNormalView = document.getElementById("phone-normal-view");
  const phoneMaskedView = document.getElementById("phone-masked-view");
  const phoneFileName = document.getElementById("phone-file-name");
  const phoneFileSub = document.getElementById("phone-file-sub");
  const privacyToggleBtn = document.getElementById("privacy-toggle-btn");

  const winReflex = document.getElementById("win-reflex");
  const reflexGrid = document.getElementById("reflex-grid");
  const reflexCells = reflexGrid ? Array.from(reflexGrid.querySelectorAll(".reflex-cell")) : [];
  const reflexHitsEl = document.getElementById("reflex-hits");
  const reflexCpmEl = document.getElementById("reflex-cpm");
  const reflexRestartBtn = document.getElementById("reflex-restart-btn");

  const termLog1 = document.getElementById("term-log-1");
  const termLog2 = document.getElementById("term-log-2");
  const termLog3 = document.getElementById("term-log-3");

  const waveformCanvas = document.getElementById("island-waveform");
  const waveCtx = waveformCanvas ? waveformCanvas.getContext("2d") : null;

  let activeTimers = [];
  let reflexTimer = null;
  let confirmTimerInterval = null;
  let currentScenario = "chromium";
  let currentCompositor = "hyprland";
  let lastEscTime = 0;
  let userInteracted = false;

  function schedule(fn, delayMs) {
    const id = window.setTimeout(fn, delayMs);
    activeTimers.push(id);
    return id;
  }

  function clearAllTimers() {
    activeTimers.forEach((id) => window.clearTimeout(id));
    activeTimers = [];
    if (reflexTimer !== null) {
      window.clearTimeout(reflexTimer);
      reflexTimer = null;
    }
    if (confirmTimerInterval !== null) {
      window.clearInterval(confirmTimerInterval);
      confirmTimerInterval = null;
    }
  }

  // Animated amber voice waveform on the glass island canvas
  function renderWaveform(time) {
    if (!waveCtx || !waveformCanvas) return;
    if (island && island.dataset.state === "listening") {
      waveCtx.clearRect(0, 0, waveformCanvas.width, waveformCanvas.height);
      const bars = [0.45, 0.8, 1.0, 0.72, 0.4];
      const t = prefersReducedMotion ? 0 : time * 0.008;
      waveCtx.fillStyle = "#ffc23d";
      bars.forEach((amp, i) => {
        const wave = prefersReducedMotion ? amp : 0.35 + 0.65 * Math.abs(Math.sin(t + i * 0.85)) * amp;
        const h = Math.max(4, Math.round(wave * 14));
        const x = 2 + i * 5;
        const y = Math.round((waveformCanvas.height - h) / 2);
        waveCtx.beginPath();
        waveCtx.roundRect(x, y, 3, h, 1.5);
        waveCtx.fill();
      });
    }
    window.requestAnimationFrame(renderWaveform);
  }

  if (waveCtx) {
    window.requestAnimationFrame(renderWaveform);
  }

  function setIslandState({ state, title, detailHtml = "", counter = "", showConfirm = false, prompt = "", review = "" }) {
    if (!island) return;
    island.dataset.state = state;
    islandTitle.textContent = title;
    islandDetail.innerHTML = detailHtml;
    if (counter) {
      islandCounter.textContent = counter;
      islandCounter.hidden = false;
    } else {
      islandCounter.textContent = "";
      islandCounter.hidden = true;
    }
    islandConfirmRow.hidden = !showConfirm;
    if (showConfirm) {
      if (review) tier2Badge.textContent = review;
      if (prompt) confirmPrompt.textContent = prompt;
      if (confirmTimerBar) {
        confirmTimerBar.style.width = "100%";
        let pct = 100;
        if (confirmTimerInterval) window.clearInterval(confirmTimerInterval);
        confirmTimerInterval = window.setInterval(() => {
          pct = Math.max(8, pct - 2);
          confirmTimerBar.style.width = `${pct}%`;
        }, 180);
      }
    } else if (confirmTimerInterval) {
      window.clearInterval(confirmTimerInterval);
      confirmTimerInterval = null;
    }
  }

  function moveCursorTo(targetEl, tagText, options = {}) {
    if (!simStage || !cursorLayer || !targetEl) return null;
    const stageRect = simStage.getBoundingClientRect();
    const targetRect = targetEl.getBoundingClientRect();
    const x = Math.round(targetRect.left - stageRect.left + targetRect.width * (options.xRatio ?? 0.5));
    const y = Math.round(targetRect.top - stageRect.top + targetRect.height * (options.yRatio ?? 0.5));
    cursorLayer.classList.toggle("is-fast", Boolean(options.fast));
    cursorLayer.classList.toggle("flip-left", x > stageRect.width - 175);
    cursorLayer.classList.toggle("flip-up", y > stageRect.height - 130);
    cursorLayer.classList.add("is-visible");
    cursorLayer.style.transform = `translate3d(${x}px, ${y}px, 0)`;
    if (cursorTag) {
      cursorTag.textContent = tagText;
      cursorTag.classList.toggle("is-stopped", Boolean(options.stopped));
    }
    return { x, y };
  }

  function pulseClickAt(coords) {
    if (!coords || !rippleEl || !cursorLayer) return;
    cursorLayer.classList.add("is-pressing");
    window.setTimeout(() => cursorLayer.classList.remove("is-pressing"), 110);
    rippleEl.style.left = `${coords.x}px`;
    rippleEl.style.top = `${coords.y}px`;
    rippleEl.classList.remove("is-pulsing");
    void rippleEl.offsetWidth;
    rippleEl.classList.add("is-pulsing");
  }

  function hideCursor() {
    if (cursorLayer) cursorLayer.classList.remove("is-visible");
  }

  function resetStageWindows() {
    winChromium.classList.remove("is-visible");
    winChromium.hidden = true;
    ytView.hidden = true;
    mailView.hidden = true;
    mailSentBanner.hidden = true;
    simSendBtn.classList.remove("is-ringed");
    winFiles.hidden = true;
    transferFill.style.width = "0%";
    transferLabel.textContent = "Queued";
    phoneWrap.hidden = true;
    phoneNormalView.hidden = false;
    phoneMaskedView.hidden = true;
    privacyToggleBtn.classList.remove("is-on");
    winReflex.hidden = true;
    reflexCells.forEach((c) => c.classList.remove("is-lit"));
    hideCursor();
  }

  function stopAllRuns() {
    clearAllTimers();
    simSendBtn.classList.remove("is-ringed");
    setIslandState({
      state: "stopped",
      title: "Stopped",
      detailHtml: "Nothing is held down",
    });
    if (cursorLayer && cursorLayer.classList.contains("is-visible")) {
      cursorTag.textContent = "Stopped. It is yours.";
      cursorTag.classList.add("is-stopped");
      schedule(() => hideCursor(), 1400);
    }
    deskStatusPill.textContent = "Stopped · Esc x2";
    termLog3.textContent = "[stop] released held keys and returned desktop";
  }

  function applyCompositor(mode) {
    currentCompositor = mode;
    document.querySelectorAll(".comp-btn").forEach((b) => {
      b.classList.toggle("is-active", b.dataset.compositor === mode);
    });
    if (mode === "hyprland") {
      deskEnvText.textContent = "Hyprland 0.57 · DP-1";
      simCompLabel.textContent = "Hyprland IPC + virtual pointer";
      termLog1.textContent = "[island] gtk4-layer-shell bound on DP-1 (Hyprland)";
    } else {
      deskEnvText.textContent = "KDE Plasma 6 · KWin";
      simCompLabel.textContent = "KWin IPC + RemoteDesktop portal";
      termLog1.textContent = "[island] gtk4-layer-shell bound above Plasma panel";
    }
  }

  function runChromiumScenario() {
    resetStageWindows();
    simRouteLabel.textContent = "Fast path -> Claude MCP";
    deskStatusPill.textContent = "Listening";
    termLog2.textContent = '[voice] heard: "Open Chromium and YouTube"';
    termLog3.textContent = '[act] open "Chromium" -> focus -> youtube.com';

    setIslandState({
      state: "listening",
      title: "Listening",
      detailHtml: 'Open <span class="entity">Chromium</span> and <span class="entity">YouTube</span>',
    });

    schedule(() => {
      setIslandState({
        state: "acting",
        title: 'Opening "Chromium"',
        detailHtml: "1 step, no launcher typing",
        counter: "1/2",
      });
      winChromium.hidden = false;
      chromiumTitle.textContent = "Chromium";
      chromiumBadge.textContent = "AT-SPI on";
      chromiumUrl.textContent = "about:blank";
      ytView.hidden = false;
      ytSearchText.textContent = "Loading...";
      requestAnimationFrame(() => winChromium.classList.add("is-visible"));
      moveCursorTo(chromiumUrl, "Focusing Chromium");
    }, 650);

    schedule(() => {
      const pos = moveCursorTo(chromiumUrl, "Opening YouTube");
      pulseClickAt(pos);
      setIslandState({
        state: "acting",
        title: 'Going to "youtube.com"',
        detailHtml: "In Chromium",
        counter: "2/2",
      });
      chromiumUrl.textContent = "https://www.youtube.com";
      chromiumTitle.textContent = "YouTube - Chromium";
      ytSearchText.textContent = "Search YouTube";
      deskStatusPill.textContent = "Chromium · workspace 1";
    }, 1500);

    schedule(() => {
      setIslandState({
        state: "done",
        title: "Done",
        detailHtml: "Opened Chromium on YouTube.",
      });
      hideCursor();
    }, 2350);
  }

  function runPhoneScenario() {
    resetStageWindows();
    simRouteLabel.textContent = "adb + scrcpy 120 fps USB";
    deskStatusPill.textContent = "Phone linked · USB";
    winFiles.hidden = false;
    phoneWrap.hidden = false;
    phoneFileName.textContent = "Waiting for transfer...";
    phoneFileSub.textContent = "Movies/Do It";
    termLog2.textContent = '[phone] scrcpy mirror pinned top-right (120 fps)';
    termLog3.textContent = '[act] transfer "~/Videos/goa-trip.mp4"';

    setIslandState({
      state: "listening",
      title: "Listening",
      detailHtml: 'Send <span class="entity">this video</span> to <span class="entity">my phone</span>',
    });

    schedule(() => {
      setIslandState({
        state: "thinking",
        title: "Thinking",
        detailHtml: "Checking non-secret path & adb link",
      });
    }, 650);

    schedule(() => {
      const row = document.getElementById("file-video-row");
      const pos = moveCursorTo(row, "Transferring goa-trip.mp4");
      pulseClickAt(pos);
      setIslandState({
        state: "acting",
        title: "Transferring video",
        detailHtml: "adb push -> Movies/Do It",
        counter: "1/2",
      });
      transferLabel.textContent = "Pushing 42.8 MB";
      transferFill.style.width = "55%";
    }, 1300);

    schedule(() => {
      transferFill.style.width = "100%";
      transferLabel.textContent = "Transferred";
      const galleryCard = document.getElementById("phone-gallery-card");
      const pos = moveCursorTo(galleryCard, "Scanning into gallery");
      pulseClickAt(pos);
      phoneFileName.textContent = "goa-trip.mp4";
      phoneFileSub.textContent = "Movies/Do It · ready";
      setIslandState({
        state: "acting",
        title: "Opening Gallery",
        detailHtml: "on Pixel 8",
        counter: "2/2",
      });
    }, 2150);

    schedule(() => {
      setIslandState({
        state: "done",
        title: "Done",
        detailHtml: "Sent goa-trip.mp4 to Pixel 8.",
      });
      hideCursor();
    }, 2900);
  }

  function runConfirmScenario() {
    resetStageWindows();
    simRouteLabel.textContent = "Tier 1 + Tier 2 + Yes/No";
    deskStatusPill.textContent = "Safeguard active";
    winChromium.hidden = false;
    chromiumTitle.textContent = "Reply to Alex - Mail";
    chromiumBadge.textContent = "Mail window";
    chromiumUrl.textContent = "https://mail.example.org/compose";
    mailView.hidden = false;
    requestAnimationFrame(() => winChromium.classList.add("is-visible"));
    termLog2.textContent = '[guard] mail window detected -> Tier 2 review';
    termLog3.textContent = '[confirm] waiting for Yes or No on island';

    setIslandState({
      state: "listening",
      title: "Listening",
      detailHtml: 'Send <span class="entity">this reply</span> to <span class="entity">Alex</span>',
    });

    schedule(() => {
      setIslandState({
        state: "thinking",
        title: "Checking",
        detailHtml: "Second model reviewing Send target",
      });
      moveCursorTo(simSendBtn, "Checking Send");
    }, 650);

    schedule(() => {
      simSendBtn.classList.add("is-ringed");
      moveCursorTo(simSendBtn, "Waiting for you");
      setIslandState({
        state: "waiting",
        title: "Waiting for you",
        detailHtml: "Reply to Alex",
        showConfirm: true,
        review: "Tier 2 · Gemini review: safe",
        prompt: 'Click "Send" in Reply to Alex?',
      });
    }, 1450);
  }

  function runReflexScenario() {
    resetStageWindows();
    simRouteLabel.textContent = "Standing order · 0 model calls";
    deskStatusPill.textContent = "Reflex · 30 fps local";
    winReflex.hidden = false;
    reflexHitsEl.textContent = "0 hits";
    reflexCpmEl.textContent = "0 clicks/min";
    termLog2.textContent = '[brain] armed: reflex click like lit square';
    termLog3.textContent = '[reflex] running locally with zero AI calls';

    setIslandState({
      state: "listening",
      title: "Listening",
      detailHtml: 'Click <span class="entity">the blue square</span>',
    });

    schedule(() => {
      setIslandState({
        state: "thinking",
        title: "Thinking",
        detailHtml: "Arming standing order",
      });
    }, 550);

    schedule(() => {
      startReflexLoop();
    }, 1150);
  }

  function startReflexLoop() {
    if (!reflexCells.length) return;
    let hits = 0;
    let lastIdx = -1;
    const startMs = performance.now();
    const maxHits = 42;

    function nextCell() {
      let idx = Math.floor(Math.random() * reflexCells.length);
      if (idx === lastIdx) idx = (idx + 1) % reflexCells.length;
      lastIdx = idx;
      reflexCells.forEach((c, i) => c.classList.toggle("is-lit", i === idx));
      return reflexCells[idx];
    }

    function step() {
      if (currentScenario !== "reflex" || island.dataset.state === "stopped") return;
      const cell = nextCell();
      const pos = moveCursorTo(cell, "Clicking by itself", { fast: true });
      setIslandState({
        state: "reflex",
        title: "Clicking by itself",
        detailHtml: "",
        counter: `· ${hits}`,
      });

      reflexTimer = window.setTimeout(() => {
        if (currentScenario !== "reflex" || island.dataset.state === "stopped") return;
        pulseClickAt(pos);
        hits += 1;
        const elapsedMin = Math.max(0.015, (performance.now() - startMs) / 60000);
        const cpm = Math.min(875, Math.round(hits / elapsedMin));
        reflexHitsEl.textContent = `${hits} hits`;
        reflexCpmEl.textContent = `${cpm} clicks/min`;
        setIslandState({
          state: "reflex",
          title: "Clicking by itself",
          detailHtml: "",
          counter: `· ${hits}`,
        });

        if (hits >= maxHits) {
          reflexCells.forEach((c) => c.classList.remove("is-lit"));
          setIslandState({
            state: "done",
            title: "Done",
            detailHtml: `Completed ${hits} hits, 0 misses.`,
          });
          hideCursor();
          return;
        }
        reflexTimer = window.setTimeout(step, prefersReducedMotion ? 260 : 95);
      }, prefersReducedMotion ? 200 : 85);
    }

    step();
  }

  function startScenario(name) {
    clearAllTimers();
    currentScenario = name;
    document.querySelectorAll(".scenario-btn").forEach((btn) => {
      const active = btn.dataset.scenario === name;
      btn.classList.toggle("is-active", active);
      btn.setAttribute("aria-selected", String(active));
    });

    if (name === "chromium") runChromiumScenario();
    else if (name === "phone") runPhoneScenario();
    else if (name === "confirm") runConfirmScenario();
    else if (name === "reflex") runReflexScenario();
  }

  // Event bindings
  document.querySelectorAll(".comp-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      userInteracted = true;
      applyCompositor(btn.dataset.compositor);
    });
  });

  document.querySelectorAll(".scenario-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      userInteracted = true;
      startScenario(btn.dataset.scenario);
    });
  });

  if (privacyToggleBtn) {
    privacyToggleBtn.addEventListener("click", () => {
      const masked = phoneMaskedView.hidden;
      phoneMaskedView.hidden = !masked;
      phoneNormalView.hidden = masked;
      privacyToggleBtn.classList.toggle("is-on", masked);
      privacyToggleBtn.textContent = masked ? "Show gallery" : "Banking mask";
    });
  }

  if (islandYesBtn) {
    islandYesBtn.addEventListener("click", () => {
      clearAllTimers();
      const pos = moveCursorTo(simSendBtn, 'Clicking "Send"');
      pulseClickAt(pos);
      simSendBtn.classList.remove("is-ringed");
      mailSentBanner.hidden = false;
      deskStatusPill.textContent = "Confirmed by user";
      termLog3.textContent = '[guard] verdict=allow why="user clicked Yes"';
      setIslandState({
        state: "done",
        title: "Done",
        detailHtml: "Sent reply to Alex.",
      });
      schedule(() => hideCursor(), 1100);
    });
  }

  if (islandNoBtn) {
    islandNoBtn.addEventListener("click", () => {
      clearAllTimers();
      simSendBtn.classList.remove("is-ringed");
      deskStatusPill.textContent = "Cancelled · safe";
      termLog3.textContent = '[guard] verdict=deny why="user clicked No"';
      setIslandState({
        state: "done",
        title: "Cancelled",
        detailHtml: "Nothing sent.",
      });
      hideCursor();
    });
  }

  if (islandStopBtn) {
    islandStopBtn.addEventListener("click", stopAllRuns);
  }

  if (reflexRestartBtn) {
    reflexRestartBtn.addEventListener("click", () => startScenario("reflex"));
  }

  // Esc twice within 1 second halts active simulator run
  document.addEventListener("keydown", (event) => {
    if (event.key !== "Escape") return;
    const now = performance.now();
    if (now - lastEscTime <= 1000) {
      lastEscTime = 0;
      stopAllRuns();
    } else {
      lastEscTime = now;
    }
  });

  // Initialize default scenario when page loads, and replay once when #demo enters viewport
  applyCompositor("hyprland");
  startScenario("chromium");

  if ("IntersectionObserver" in window && simStage) {
    let replayedOnView = false;
    const observer = new IntersectionObserver(
      (entries) => {
        if (replayedOnView || userInteracted) return;
        if (entries.some((entry) => entry.isIntersecting)) {
          replayedOnView = true;
          startScenario("chromium");
          observer.disconnect();
        }
      },
      { threshold: 0.35 }
    );
    observer.observe(simStage);
  }
})();
