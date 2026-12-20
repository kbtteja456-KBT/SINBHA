(function () {
  const BACKEND_URL = 'https://sinbha-backend.onrender.com';
  const RELEASES_REPO = 'kbtteja456-KBT/sinbha-releases';
  let latestData = null;
  let pgMode = 'demo';
  let liveAuthToken = '';
  let liveUserEmail = '';
  try {
    liveAuthToken = sessionStorage.getItem('sinbha_pg_token') || '';
    liveUserEmail = sessionStorage.getItem('sinbha_pg_email') || '';
  } catch (_) {}

  // ---------------- 1. SPA Router & 3D Scroll Reveal ----------------
  const pages = ['home', 'downloads', 'playground', 'updates', 'setup'];
  const scrollBar = document.getElementById('scrollProgressBar');
  const navbarEl = document.querySelector('.navbar');

  let revealObserver = null;
  function initScrollRevealsForPage(pageEl) {
    if (!pageEl) return;
    const targets = pageEl.querySelectorAll('.hero-grid > div, .section-head, .feat-card, .dl-card, .flow-node, .studio-pane, .step-card, .rel-item');
    targets.forEach((el, idx) => {
      el.classList.add('reveal-item');
      el.classList.remove('is-revealed');
      el.style.setProperty('--reveal-delay', `${Math.min((idx % 6) * 65, 325)}ms`);
    });

    if (revealObserver) revealObserver.disconnect();
    if ('IntersectionObserver' in window) {
      revealObserver = new IntersectionObserver(
        (entries) => {
          entries.forEach((entry) => {
            if (entry.isIntersecting) {
              entry.target.classList.add('is-revealed');
              revealObserver.unobserve(entry.target);
            }
          });
        },
        { threshold: 0.08, rootMargin: '0px 0px -24px 0px' }
      );
      targets.forEach((el) => revealObserver.observe(el));
    } else {
      targets.forEach((el) => el.classList.add('is-revealed'));
    }

    // Immediately reveal items already in the initial viewport
    requestAnimationFrame(() => {
      const vh = window.innerHeight || 800;
      targets.forEach((el) => {
        const rect = el.getBoundingClientRect();
        if (rect.top < vh * 0.96) el.classList.add('is-revealed');
      });
    });
  }

  function updateScrollEffects() {
    const scrollTop = window.scrollY || window.pageYOffset || 0;
    const maxScroll = Math.max(1, document.documentElement.scrollHeight - window.innerHeight);
    if (scrollBar) {
      scrollBar.style.width = `${Math.min(100, Math.max(0, (scrollTop / maxScroll) * 100))}%`;
    }
    if (navbarEl) {
      navbarEl.classList.toggle('scrolled', scrollTop > 20);
    }
  }
  window.addEventListener('scroll', updateScrollEffects, { passive: true });
  updateScrollEffects();

  function navigate(route) {
    const clean = pages.includes(route) ? route : 'home';
    document.querySelectorAll('.page').forEach((el) => el.classList.remove('active'));
    const activePage = document.getElementById(`page-${clean}`);
    activePage?.classList.add('active');
    document.querySelectorAll('.nav-btn[data-route]').forEach((btn) => {
      btn.classList.toggle('active', btn.dataset.route === clean);
    });
    if (window.location.hash !== `#${clean}`) {
      history.replaceState(null, '', `#${clean}`);
    }
    if (window.setSinbha3DPage) window.setSinbha3DPage(clean);
    initScrollRevealsForPage(activePage);
    window.scrollTo({ top: 0, behavior: 'smooth' });
    setTimeout(updateScrollEffects, 120);
  }
  document.querySelectorAll('[data-route]').forEach((el) => {
    el.addEventListener('click', (e) => {
      e.preventDefault();
      navigate(el.dataset.route);
    });
  });
  window.addEventListener('hashchange', () => navigate(window.location.hash.replace('#', '') || 'home'));
  navigate(window.location.hash.replace('#', '') || 'home');

  // Setup sub-tabs
  document.querySelectorAll('[data-setup-tab]').forEach((btn) => {
    btn.addEventListener('click', () => {
      document.querySelectorAll('[data-setup-tab]').forEach((b) => b.classList.remove('active'));
      btn.classList.add('active');
      document.querySelectorAll('.setup-panel').forEach((p) => (p.style.display = 'none'));
      const tgt = document.getElementById(`setup-${btn.dataset.setupTab}`);
      if (tgt) tgt.style.display = 'block';
    });
  });

  // ---------------- 2. 3D Perspective Tilt Cards ----------------
  function bindTiltCards() {
    document.querySelectorAll('.tilt-card').forEach((card) => {
      card.addEventListener('mousemove', (e) => {
        const r = card.getBoundingClientRect();
        const px = (e.clientX - r.left) / r.width;
        const py = (e.clientY - r.top) / r.height;
        const rx = (0.5 - py) * 10;
        const ry = (px - 0.5) * 10;
        card.style.transform = `perspective(1000px) rotateX(${rx}deg) rotateY(${ry}deg) translateY(-3px)`;
        card.style.setProperty('--mx', `${px * 100}%`);
        card.style.setProperty('--my', `${py * 100}%`);
      });
      card.addEventListener('mouseleave', () => {
        card.style.transform = 'perspective(1000px) rotateX(0deg) rotateY(0deg) translateY(0)';
      });
    });
  }
  bindTiltCards();

  // ---------------- 3. Constant Corner Bird + Click-to-Fly Transparent Video ----------------
  const dock = document.getElementById('cornerBirdDock');
  const birdBtn = document.getElementById('cornerBirdBtn');
  const flightStage = document.getElementById('birdFlightStage');
  const flightVideo = document.getElementById('birdFlightVideo');
  const flightFallback = document.getElementById('birdFlightFallback');
  const welcomeTitle = document.getElementById('birdWelcomeTitle');
  const welcomeText = document.getElementById('birdWelcomeText');

  const welcomeMessages = [
    {
      title: 'Hey, welcome to SINBHA! ✨',
      text: 'I carry actions across your PC & phone. Click me to watch me take flight!',
    },
    {
      title: 'Back on my perch! 🦜',
      text: 'Message delivered! Try the AI Playground or click me to fly again.',
    },
    {
      title: 'Ready when you are! 💌',
      text: 'Windows + Android + Browser + Safe Data Vault — all in one calm brain.',
    },
  ];
  let welcomeIdx = 0;
  let isBirdFlying = false;

  function finishFlight() {
    flightStage.classList.remove('active', 'use-fallback');
    flightStage.style.transform = '';
    if (flightFallback) flightFallback.src = '';
    dock.classList.remove('flying');
    welcomeIdx = (welcomeIdx + 1) % welcomeMessages.length;
    if (welcomeTitle) welcomeTitle.textContent = welcomeMessages[welcomeIdx].title;
    if (welcomeText) welcomeText.textContent = welcomeMessages[welcomeIdx].text;
    isBirdFlying = false;
  }

  function triggerBirdFlight() {
    if (isBirdFlying || !dock || !flightStage) return;
    isBirdFlying = true;
    dock.classList.add('flying');
    flightStage.classList.add('active');

    // Animate smooth glide from the top-left perch across & off the right edge as the video plays
    const startX = -110;
    const endX = window.innerWidth + 160;
    const durationMs = 4000;
    const t0 = performance.now();

    function moveFlight(now) {
      if (!isBirdFlying) return;
      const p = Math.min(1, (now - t0) / durationMs);
      const ease = p < 0.5 ? 2 * p * p : 1 - Math.pow(-2 * p + 2, 2) / 2;
      const x = startX + (endX - startX) * ease * 0.58;
      const y = 12 + Math.sin(p * Math.PI) * -36;
      const el = flightStage.classList.contains('use-fallback') ? flightFallback : flightVideo;
      if (el) el.style.transform = `translate3d(${x}px, ${y}px, 0)`;
      if (p < 1) {
        requestAnimationFrame(moveFlight);
      } else {
        setTimeout(finishFlight, 250);
      }
    }

    if (flightVideo && typeof flightVideo.play === 'function') {
      flightVideo.currentTime = 0;
      const playPromise = flightVideo.play();
      if (playPromise && typeof playPromise.then === 'function') {
        playPromise
          .then(() => requestAnimationFrame(moveFlight))
          .catch(() => {
            // Fallback to transparent animated WebP if video codec isn't supported
            flightStage.classList.add('use-fallback');
            if (flightFallback) flightFallback.src = `assets/bird/bird_fly_alpha.webp?t=${Date.now()}`;
            requestAnimationFrame(moveFlight);
          });
      } else {
        requestAnimationFrame(moveFlight);
      }
    } else {
      flightStage.classList.add('use-fallback');
      if (flightFallback) flightFallback.src = `assets/bird/bird_fly_alpha.webp?t=${Date.now()}`;
      requestAnimationFrame(moveFlight);
    }
  }

  const birdBubble = document.getElementById('birdWelcomeBubble');
  birdBtn?.addEventListener('click', triggerBirdFlight);
  birdBubble?.addEventListener('click', triggerBirdFlight);
  birdBubble?.addEventListener('keydown', (e) => {
    if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); triggerBirdFlight(); }
  });
  flightVideo?.addEventListener('ended', () => {
    if (isBirdFlying) finishFlight();
  });

  // ---------------- 4. Copy Buttons (with mobile/HTTP fallback) ----------------
  function fallbackCopy(text) {
    const ta = document.createElement('textarea');
    ta.value = text;
    ta.setAttribute('readonly', '');
    ta.style.position = 'fixed';
    ta.style.opacity = '0';
    document.body.appendChild(ta);
    ta.select();
    let ok = false;
    try { ok = document.execCommand('copy'); } catch (_) {}
    document.body.removeChild(ta);
    return ok;
  }
  function copyText(text, btn) {
    const showDone = () => {
      if (!btn) return;
      const orig = btn.textContent;
      btn.textContent = 'Copied ✓';
      setTimeout(() => (btn.textContent = orig), 1400);
    };
    if (navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
      navigator.clipboard.writeText(text).then(showDone).catch(() => {
        if (fallbackCopy(text)) showDone();
      });
    } else if (fallbackCopy(text)) {
      showDone();
    }
  }
  document.querySelectorAll('[data-copy-target]').forEach((btn) => {
    btn.addEventListener('click', () => {
      const el = document.getElementById(btn.dataset.copyTarget);
      if (el) copyText(el.textContent.replace(/^SHA-256:\s*/i, '').trim(), btn);
    });
  });
  document.getElementById('copyWinUrlBtn')?.addEventListener('click', function () {
    copyText(`${window.location.origin}/download/windows`, this);
  });
  document.getElementById('copyAndUrlBtn')?.addEventListener('click', function () {
    copyText(`${window.location.origin}/download/android`, this);
  });

  // ---------------- 5. Live Backend Health Pill ----------------
  async function checkBackend() {
    const pill = document.getElementById('backendLivePill');
    try {
      const res = await fetch(`${BACKEND_URL}/api/health`, { cache: 'no-store' });
      if (res.ok) {
        const d = await res.json();
        pill.innerHTML = `<span class="dot-pulse"></span> API Live · v${d.version}`;
        return;
      }
    } catch (_) {}
    pill.innerHTML = `<span class="dot-pulse" style="background:#f59e0b;"></span> API Standby`;
  }
  checkBackend();

  // ---------------- 6. Real-Time Release Sync (Website Proxy -> GitHub API fallback) ----------------
  function fmtSize(bytes) {
    if (!bytes) return '—';
    return `${(bytes / 1048576).toFixed(2)} MB`;
  }
  function fmtDate(iso) {
    if (!iso) return '—';
    return new Date(iso).toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' });
  }

  async function loadLatestReleases() {
    const label = document.getElementById('lastSyncedLabel');
    if (label) label.textContent = 'Syncing live…';

    let payload = null;
    // Try website serverless endpoint first (/api/latest.json)
    try {
      const r = await fetch('/api/latest.json', { cache: 'no-store' });
      if (r.ok) payload = await r.json();
    } catch (_) {}

    // Fallback to direct public API for static local preview
    if (!payload) {
      try {
        const r = await fetch(`https://api.github.com/repos/${RELEASES_REPO}/releases?per_page=100`, { cache: 'no-store' });
        if (r.ok) {
          const releases = await r.json();
          const sortDesc = (a, b) => new Date(b.published_at) - new Date(a.published_at);
          const winRel = releases.filter((x) => !x.draft && x.tag_name.startsWith('windows-v')).sort(sortDesc)[0];
          const andRel = releases.filter((x) => !x.draft && x.tag_name.startsWith('android-v')).sort(sortDesc)[0];
          const pick = (rel, n) => rel?.assets?.find((a) => a.name === n) || null;
          payload = {
            updated_at: new Date().toISOString(),
            source: 'live-release-feed',
            windows: winRel ? {
              tag: winRel.tag_name,
              version: winRel.tag_name.replace(/^windows-v/, ''),
              published_at: winRel.published_at,
              size_bytes: pick(winRel, 'SINBHA-Setup.exe')?.size || 0,
              download_url: '/download/windows',
              sha256: pick(winRel, 'SINBHA-Setup.exe')?.digest?.replace(/^sha256:/, '') || '',
              notes: winRel.body || '',
            } : null,
            android: andRel ? {
              tag: andRel.tag_name,
              version: andRel.tag_name.replace(/^android-v/, ''),
              published_at: andRel.published_at,
              size_bytes: pick(andRel, 'SINBHA.apk')?.size || 0,
              download_url: '/download/android',
              sha256: pick(andRel, 'SINBHA.apk')?.digest?.replace(/^sha256:/, '') || '',
              notes: andRel.body || '',
            } : null,
            history: releases
              .filter((x) => !x.draft && (x.tag_name.startsWith('windows-v') || x.tag_name.startsWith('android-v')))
              .sort(sortDesc)
              .slice(0, 8)
              .map((x) => ({
                tag: x.tag_name,
                platform: x.tag_name.startsWith('windows-') ? 'windows' : 'android',
                version: x.tag_name.replace(/^(windows|android)-v/, ''),
                published_at: x.published_at,
                name: x.name,
                notes: (x.body || '').replace(/\r?\n/g, ' ').slice(0, 140),
              })),
          };
        }
      } catch (_) {}
    }

    if (!payload) {
      if (label) label.textContent = 'Live feed unavailable — showing v1.4.32 info';
      return;
    }

    latestData = payload;
    const winV = payload.windows?.version || '1.4.32';
    const andV = payload.android?.version || '1.4.32';
    const topV = winV;

    document.getElementById('navVersionPill').textContent = `v${topV}`;
    document.getElementById('heroWinVer').textContent = `v${topV}`;
    document.getElementById('statVersion').textContent = `v${topV}`;
    document.getElementById('dlHeaderVer').textContent = `v${topV}`;

    if (payload.windows) {
      document.getElementById('winVerBadge').textContent = `v${winV}`;
      document.getElementById('winMetaVer').textContent = winV;
      document.getElementById('winMetaSize').textContent = fmtSize(payload.windows.size_bytes);
      document.getElementById('winDownloadBtn').href = '/download/windows';
      document.getElementById('winShaText').textContent = payload.windows.sha256 ? `SHA-256: ${payload.windows.sha256}` : 'SHA-256: available at /download/windows?file=sha256';
      document.getElementById('winBrandedUrl').textContent = `${window.location.origin}/download/windows`;
    }
    if (payload.android) {
      document.getElementById('andVerBadge').textContent = `v${andV}`;
      document.getElementById('andMetaVer').textContent = andV;
      document.getElementById('andMetaSize').textContent = fmtSize(payload.android.size_bytes);
      document.getElementById('andDownloadBtn').href = '/download/android';
      document.getElementById('andShaText').textContent = payload.android.sha256 ? `SHA-256: ${payload.android.sha256}` : 'SHA-256: available at /download/android?file=sha256';
      document.getElementById('andBrandedUrl').textContent = `${window.location.origin}/download/android`;
    }

    document.getElementById('manifestPreview').textContent = JSON.stringify({
      updated_at: payload.updated_at,
      windows: payload.windows ? { version: winV, url: `${window.location.origin}/download/windows`, size: fmtSize(payload.windows.size_bytes) } : null,
      android: payload.android ? { version: andV, url: `${window.location.origin}/download/android`, size: fmtSize(payload.android.size_bytes) } : null,
    }, null, 2);

    const tl = document.getElementById('releaseTimeline');
    if (tl && Array.isArray(payload.history) && payload.history.length) {
      tl.innerHTML = '';
      payload.history.forEach((h) => {
        const div = document.createElement('div');
        div.className = 'tilt-card rel-item';
        const isWin = h.platform === 'windows';
        div.innerHTML = `
          <div>
            <span class="tag-plat ${isWin ? 'tag-win' : 'tag-and'}">${isWin ? '🪟 Windows' : '🤖 Android'}</span>
            <strong>v${h.version}</strong>
            <div style="font-size:0.8rem; color:var(--text-muted); margin-top:4px;">${fmtDate(h.published_at)} &bull; <code>${h.tag}</code></div>
          </div>
          <a class="btn btn-soft btn-sm" href="/download/${h.platform}">⬇️ Download from Site</a>
        `;
        tl.appendChild(div);
      });
      bindTiltCards();
      if (document.getElementById('page-updates')?.classList.contains('active')) {
        initScrollRevealsForPage(document.getElementById('page-updates'));
      }
    }

    if (label) label.textContent = `Synced live at ${new Date().toLocaleTimeString()}`;
  }
  document.getElementById('refreshReleasesBtn')?.addEventListener('click', loadLatestReleases);
  loadLatestReleases();

  // ---------------- 7. SHA-256 Integrity Checker ----------------
  document.getElementById('shaVerifyBtn')?.addEventListener('click', () => {
    const val = (document.getElementById('shaVerifyInput')?.value || '').trim().toLowerCase().replace(/^sha256:/, '');
    const out = document.getElementById('shaVerifyResult');
    if (!val) { out.style.color = '#b45309'; out.textContent = 'Please paste a SHA-256 hash first.'; return; }
    const winSha = (latestData?.windows?.sha256 || '').toLowerCase();
    const andSha = (latestData?.android?.sha256 || '').toLowerCase();
    if (winSha && val === winSha) {
      out.style.color = '#15803d'; out.textContent = '✅ Exact match! Verified official SINBHA Windows installer.';
    } else if (andSha && val === andSha) {
      out.style.color = '#15803d'; out.textContent = '✅ Exact match! Verified official SINBHA Android APK.';
    } else {
      out.style.color = '#d93850'; out.textContent = '✕ Does not match the latest official Windows or Android release checksum.';
    }
  });

  // ---------------- 8. Google AI Studio Style Playground ----------------
  const pgTemp = document.getElementById('pgTemp');
  const pgTokens = document.getElementById('pgTokens');
  const pgModel = document.getElementById('pgModel');
  const pgDevice = document.getElementById('pgDevice');
  const pgStream = document.getElementById('pgStream');
  const pgToolJson = document.getElementById('pgToolJson');
  const pgStages = document.getElementById('pgStages');
  const pgLatency = document.getElementById('pgLatency');
  const pgActiveModel = document.getElementById('pgActiveModel');
  const pgStatusChip = document.getElementById('pgStatusChip');
  const pgLiveAuthBox = document.getElementById('pgLiveAuthBox');
  const pgAuthLoggedOut = document.getElementById('pgAuthLoggedOut');
  const pgAuthLoggedIn = document.getElementById('pgAuthLoggedIn');
  const pgConnectedUser = document.getElementById('pgConnectedUser');
  const pgLoginMsg = document.getElementById('pgLoginMsg');

  function syncLiveAuthUI() {
    if (pgLiveAuthBox) pgLiveAuthBox.style.display = pgMode === 'live' ? 'block' : 'none';
    const connected = Boolean(liveAuthToken);
    if (pgAuthLoggedOut) pgAuthLoggedOut.style.display = connected ? 'none' : 'block';
    if (pgAuthLoggedIn) pgAuthLoggedIn.style.display = connected ? 'block' : 'none';
    if (pgConnectedUser) pgConnectedUser.textContent = liveUserEmail || 'SINBHA User';
  }
  syncLiveAuthUI();

  pgTemp?.addEventListener('input', () => (document.getElementById('tempVal').textContent = pgTemp.value));
  pgTokens?.addEventListener('input', () => (document.getElementById('tokVal').textContent = pgTokens.value));
  pgModel?.addEventListener('change', () => (pgActiveModel.textContent = pgModel.value));

  document.getElementById('modeDemoBtn')?.addEventListener('click', (e) => {
    pgMode = 'demo';
    e.currentTarget.classList.add('active');
    document.getElementById('modeLiveBtn').classList.remove('active');
    document.getElementById('modeHint').textContent = 'Simulated locally with real tool schemas & 6-stage lifecycle trace. Zero login required.';
    syncLiveAuthUI();
  });
  document.getElementById('modeLiveBtn')?.addEventListener('click', (e) => {
    pgMode = 'live';
    e.currentTarget.classList.add('active');
    document.getElementById('modeDemoBtn').classList.remove('active');
    document.getElementById('modeHint').textContent = 'Talks directly to your live Render AI + Windows/Android devices via encrypted Bearer session.';
    syncLiveAuthUI();
  });

  async function loginPlaygroundLive() {
    const email = (document.getElementById('pgLoginEmail')?.value || '').trim();
    const password = document.getElementById('pgLoginPass')?.value || '';
    const btn = document.getElementById('pgLoginBtn');
    if (!email || !password) {
      if (pgLoginMsg) { pgLoginMsg.style.color = '#d93850'; pgLoginMsg.textContent = 'Please enter both your email and password.'; }
      return;
    }
    if (btn) { btn.disabled = true; btn.textContent = 'Connecting…'; }
    if (pgLoginMsg) { pgLoginMsg.style.color = 'var(--text-muted)'; pgLoginMsg.textContent = 'Signing in to live SINBHA backend…'; }
    try {
      const res = await fetch(`${BACKEND_URL}/api/auth/login`, {
        method: 'POST',
        credentials: 'include',
        headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'XMLHttpRequest' },
        body: JSON.stringify({ email, password }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.detail || `Login failed (${res.status})`);
      if (!data.token) throw new Error('Backend did not return a session token yet (redeploying?).');
      liveAuthToken = data.token;
      liveUserEmail = data.user?.email || email;
      try {
        sessionStorage.setItem('sinbha_pg_token', liveAuthToken);
        sessionStorage.setItem('sinbha_pg_email', liveUserEmail);
      } catch (_) {}
      if (document.getElementById('pgLoginPass')) document.getElementById('pgLoginPass').value = '';
      if (pgLoginMsg) pgLoginMsg.textContent = '';
      syncLiveAuthUI();
    } catch (err) {
      if (pgLoginMsg) { pgLoginMsg.style.color = '#d93850'; pgLoginMsg.textContent = err.message; }
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = 'Connect Live Backend ⚡'; }
    }
  }
  document.getElementById('pgLoginBtn')?.addEventListener('click', loginPlaygroundLive);
  document.getElementById('pgLoginPass')?.addEventListener('keydown', (e) => {
    if (e.key === 'Enter') { e.preventDefault(); loginPlaygroundLive(); }
  });
  document.getElementById('pgLogoutBtn')?.addEventListener('click', () => {
    liveAuthToken = '';
    liveUserEmail = '';
    try {
      sessionStorage.removeItem('sinbha_pg_token');
      sessionStorage.removeItem('sinbha_pg_email');
    } catch (_) {}
    syncLiveAuthUI();
  });

  document.querySelectorAll('[data-preset]').forEach((chip) => {
    chip.addEventListener('click', () => {
      document.getElementById('pgInput').value = chip.dataset.preset;
      runPlayground(chip.dataset.preset);
    });
  });

  document.getElementById('pgClearBtn')?.addEventListener('click', () => {
    pgStream.innerHTML = `<div class="pg-msg pg-ai">Playground cleared! Run any prompt to test tool calls &amp; receipts 🐘</div>`;
    pgToolJson.textContent = '{\n  "status": "idle"\n}';
    renderStages(null);
    pgLatency.textContent = '—';
  });

  function renderStages(okMap) {
    const names = ['created', 'delivered', 'received', 'started', 'result_sent', 'result_stored'];
    pgStages.innerHTML = names.map((n, i) => {
      const val = okMap ? (okMap[n] || 'MISSING') : '—';
      return `<div class="stage-row"><span>${i + 1}. ${n}</span><span class="${val === 'OK' ? 'stage-ok' : ''}">${val}</span></div>`;
    }).join('');
  }

  function simulateResponse(prompt) {
    const low = prompt.toLowerCase().trim();
    const target = pgDevice.value === 'windows' ? 'windows' : 'android';
    const ms = 220 + Math.floor(Math.random() * 380);
    const now = new Date().toISOString();

    if (low === 'stop') {
      return {
        reply: '🛑 Emergency STOP triggered immediately. All alarms, reminders, and queued device actions are paused (works offline without AI).',
        tool: { name: 'emergency_stop', bypassed_llm: true, args: { reason: 'user_stop_command' } },
        receipt: { status: 'succeeded', device: 'All Devices', route: 'offline_safety_gate', evidence: 'Halted before LLM call' },
        stages: { created: 'OK', delivered: 'OK', received: 'OK', started: 'OK', result_sent: 'OK', result_stored: 'OK' },
        ms: 18,
      };
    }
    if (low.includes('youtube')) {
      return {
        reply: `Opening YouTube on your ${target === 'android' ? 'Android phone' : 'Windows PC'}! Check the verified receipt below.`,
        tool: { name: 'open_app', args: { name: 'youtube', target_device: target }, timestamp: now },
        receipt: { status: 'succeeded', device: target === 'android' ? 'Android Companion' : 'Windows PC', route: target === 'android' ? 'overlay_window' : 'shell_launch_verified', evidence: target === 'android' ? 'com.google.android.youtube foreground confirmed' : 'Process window verified' },
        stages: { created: 'OK', delivered: 'OK', received: 'OK', started: 'OK', result_sent: 'OK', result_stored: 'OK' },
        ms,
      };
    }
    if (low.includes('bluetooth') || low.includes('settings')) {
      return {
        reply: `Opened Bluetooth Settings on your ${target === 'android' ? 'Android phone' : 'Windows PC'}!`,
        tool: { name: 'open_settings', args: { page: 'bluetooth', target_device: target } },
        receipt: { status: 'succeeded', device: target === 'android' ? 'Android Companion' : 'Windows PC', route: target === 'android' ? 'accessibility_service' : 'ms-settings:bluetooth', evidence: 'Settings window confirmed' },
        stages: { created: 'OK', delivered: 'OK', received: 'OK', started: 'OK', result_sent: 'OK', result_stored: 'OK' },
        ms,
      };
    }
    if (low.includes('notepad')) {
      return {
        reply: 'Notepad launched on your Windows PC and window appearance was confirmed.',
        tool: { name: 'open_app', args: { name: 'notepad', target_device: 'windows' } },
        receipt: { status: 'succeeded', device: 'Windows PC', route: 'safe_launch_verified', evidence: 'notepad.exe appeared in 410ms' },
        stages: { created: 'OK', delivered: 'OK', received: 'OK', started: 'OK', result_sent: 'OK', result_stored: 'OK' },
        ms: 410,
      };
    }
    if (low.includes('battery')) {
      return {
        reply: `Your ${target === 'android' ? 'Android phone' : 'Windows PC'} battery is at 84% (not charging).`,
        tool: { name: 'get_device_status', args: { target_device: target } },
        receipt: { status: 'succeeded', device: target, route: 'ws_telemetry', evidence: 'battery=84%, ws_connected=true' },
        stages: { created: 'OK', delivered: 'OK', received: 'OK', started: 'OK', result_sent: 'OK', result_stored: 'OK' },
        ms: 145,
      };
    }
    if (low.includes('gmail') || low.includes('email') || low.includes('inbox') || low.includes('mail')) {
      return {
        reply: 'Checking your unread priority emails cleanly via official Gmail OAuth (zero password scraping) — ready to summarize or draft replies!',
        tool: { name: 'gmail_search', args: { query: 'is:unread category:primary', max_results: 5 }, timestamp: now },
        receipt: { status: 'succeeded', device: 'Official API', route: 'gmail_oauth_v1', evidence: '3 unread emails fetched safely' },
        stages: { created: 'OK', delivered: 'OK', received: 'OK', started: 'OK', result_sent: 'OK', result_stored: 'OK' },
        ms: 340,
      };
    }
    if (low.includes('chrome') || low.includes('browser') || low.includes('search') || low.includes('web')) {
      return {
        reply: 'Launched isolated Chrome browser agent cleanly with prompt-injection defense enabled. Waiting for next action or confirmation before any form submit.',
        tool: { name: 'browser_open', args: { prompt, sandboxed: true }, timestamp: now },
        receipt: { status: 'succeeded', device: 'Windows PC Browser Agent', route: 'playwright_isolated_profile', evidence: 'Isolated session active' },
        stages: { created: 'OK', delivered: 'OK', received: 'OK', started: 'OK', result_sent: 'OK', result_stored: 'OK' },
        ms: 390,
      };
    }
    if (low.includes('remind') || low.includes('alarm') || low.includes('task')) {
      return {
        reply: `Got it! I prepared a reminder proposal for "${prompt}" — confirm to schedule the flying bird & alarm.`,
        tool: { name: 'create_task', args: { title: prompt, due_date: 'today at 7:00 PM' } },
        receipt: { status: 'awaiting_confirm', device: 'Encrypted Safe Data Vault', route: 'proposal_card', evidence: 'Requires user confirmation (Risk Level 2)' },
        stages: { created: 'OK', delivered: 'OK', received: 'OK', started: 'OK', result_sent: 'MISSING', result_stored: 'MISSING' },
        ms,
      };
    }
    return {
      reply: `Hey! I'm SINBHA 🐘 Running Instant Demo (${pgModel.value} · target: ${target}). Try asking me to open YouTube, check Gmail, launch Chrome browser, check phone battery, set a reminder, or connect your real account via "Live Backend" on the left!`,
      tool: { name: 'conversational_reply', mode: 'instant_demo', model: pgModel.value, temperature: Number(pgTemp.value), target_device: target },
      receipt: null,
      stages: null,
      ms,
    };
  }

  async function runPlayground(promptText) {
    const text = promptText.trim();
    if (!text) return;
    const uDiv = document.createElement('div');
    uDiv.className = 'pg-msg pg-user';
    uDiv.textContent = text;
    pgStream.appendChild(uDiv);
    pgStream.scrollTop = pgStream.scrollHeight;
    document.getElementById('pgInput').value = '';
    pgStatusChip.textContent = 'Running…';

    let out;
    if (pgMode === 'live') {
      const t0 = performance.now();
      if (!liveAuthToken) {
        const warnDiv = document.createElement('div');
        warnDiv.className = 'pg-msg pg-ai';
        warnDiv.innerHTML = 'Sign in with your SINBHA account on the left (<strong>Connect Your SINBHA Account</strong>) to run prompts on your live cloud &amp; devices — or click below to test in Instant Demo right now! <div style="margin-top:8px; display:flex; gap:8px; flex-wrap:wrap;"><button type="button" class="chip-btn" id="pgFocusLoginBtn">🔐 Sign In on Left</button><button type="button" class="chip-btn" id="pgSwitchDemoBtn">✨ Use Instant Demo</button></div>';
        pgStream.appendChild(warnDiv);
        pgStream.scrollTop = pgStream.scrollHeight;
        document.getElementById('pgFocusLoginBtn')?.addEventListener('click', () => document.getElementById('pgLoginEmail')?.focus());
        document.getElementById('pgSwitchDemoBtn')?.addEventListener('click', () => {
          document.getElementById('modeDemoBtn')?.click();
          runPlayground(text);
        });
        pgStatusChip.textContent = 'Sign In Needed';
        return;
      }
      try {
        const res = await fetch(`${BACKEND_URL}/api/chat`, {
          method: 'POST',
          credentials: 'include',
          headers: {
            'Content-Type': 'application/json',
            'X-Requested-With': 'XMLHttpRequest',
            'Authorization': `Bearer ${liveAuthToken}`,
          },
          body: JSON.stringify({
            message: text,
            tz_offset_minutes: new Date().getTimezoneOffset(),
            timezone: Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC',
          }),
        });
        const data = await res.json().catch(() => ({}));
        if (res.status === 401) {
          liveAuthToken = '';
          try { sessionStorage.removeItem('sinbha_pg_token'); } catch (_) {}
          syncLiveAuthUI();
          throw new Error('Session expired — please sign in again on the left.');
        }
        if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
        const traceModel = data.trace?.model_used || data.trace?.provider || 'live';
        if (pgActiveModel) pgActiveModel.textContent = traceModel;
        out = {
          reply: data.reply || '(empty reply)',
          tool: (Array.isArray(data.tool_calls_log) && data.tool_calls_log.length) ? data.tool_calls_log[data.tool_calls_log.length - 1] : (data.trace || { mode: 'live_backend', model: traceModel }),
          receipt: data.action_receipt || (data.proposal ? { status: 'awaiting_confirm', device: 'Encrypted Safe Data Vault', route: data.proposal.type || 'proposal', evidence: data.proposal.title || data.proposal.prompt || 'Confirmation required' } : null),
          stages: data.action_receipt ? { created: 'OK', delivered: 'OK', received: 'OK', started: 'OK', result_sent: 'OK', result_stored: 'OK' } : null,
          ms: Math.round(performance.now() - t0),
        };
      } catch (err) {
        out = {
          reply: `Live backend notice: ${err.message}`,
          tool: { error: err.message, mode: 'live_backend' },
          receipt: null,
          stages: null,
          ms: Math.round(performance.now() - t0),
        };
      }
    } else {
      await new Promise((r) => setTimeout(r, 240));
      out = simulateResponse(text);
    }

    const aDiv = document.createElement('div');
    aDiv.className = 'pg-msg pg-ai';
    aDiv.textContent = out.reply;
    if (out.receipt) {
      const rc = document.createElement('div');
      const st = String(out.receipt.status || 'info');
      rc.className = `receipt-mini ${st === 'awaiting_confirm' || st === 'failed' ? 'warn' : ''}`;
      rc.textContent = `${st === 'succeeded' ? '✓' : '⏳'} ${st.toUpperCase()} · ${out.receipt.device || 'device'} · route=${out.receipt.route || 'direct'} · ${out.receipt.evidence || ''}`;
      aDiv.appendChild(rc);
    }
    pgStream.appendChild(aDiv);
    pgStream.scrollTop = pgStream.scrollHeight;

    pgToolJson.textContent = JSON.stringify(out.tool, null, 2);
    renderStages(out.stages);
    pgLatency.textContent = `${out.ms} ms`;
    pgStatusChip.textContent = 'Ready';
  }

  document.getElementById('pgForm')?.addEventListener('submit', (e) => {
    e.preventDefault();
    runPlayground(document.getElementById('pgInput').value);
  });
})();
