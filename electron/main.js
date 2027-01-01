// ========================================================
// SINBHA - Electron Desktop Application (Windows)
// Connects to hosted cloud backend (https://sinbha-backend.onrender.com)
// Provides transparent click-through bird overlay, system tray,
// waking-up recovery screen, and background reminder notifications.
// ========================================================

const { app, BrowserWindow, Tray, Menu, ipcMain, screen, session, shell, dialog, Notification, globalShortcut } = require('electron');
const path = require('path');
const fs = require('fs');
const os = require('os');
const {
  safeLaunchDesktopApp,
  safeOpenSettings,
  safeTypeInput,
  safeDesktopScreenAction,
  safeLockWorkstation,
  safeGetDesktopBattery,
  checkForegroundFullscreenVideo,
  findInstalledApp,
  getInstalledApps,
  openUrlWithBrowser,
  openAppWithFallback,
  safePressKeys
} = require('./command_security');
const config = require('./config');

let mainWindow = null;
let overlayWindow = null;
let tray = null;
let isQuitting = false;

// Global application state
let remindersPaused = false;
let doNotDisturb = false;
let isBirdShowingOnOverlay = false;
let isOverlayQuickChatOpen = false;
let birdHitbox = { x: 0, y: 110, width: 105, height: 196 };
let overlayHoverHitActive = false;
let authNotificationShown = false;
const localSnoozeTimers = new Map();

// Auto-updater (only active in packaged app or when configured)
let autoUpdater = null;
try {
  autoUpdater = require('electron-updater').autoUpdater;
} catch (e) {
  console.log('electron-updater not loaded in dev mode');
}

// Helper to get active session token value / cookie header for authenticated background requests
async function getSessionTokenValue() {
  try {
    const cookies = await session.defaultSession.cookies.get({ url: config.BACKEND_URL, name: 'sinbha_session' });
    if (cookies && cookies.length > 0) {
      return cookies[0].value || null;
    }
  } catch (e) {}
  return null;
}

async function getSessionCookieHeader() {
  const val = await getSessionTokenValue();
  return val ? `sinbha_session=${val}` : null;
}

// ----------------- Window Management -----------------
function createMainWindow() {
  mainWindow = new BrowserWindow({
    width: 500,
    height: 820,
    minWidth: 380,
    minHeight: 520,
    backgroundColor: '#0f1117',
    title: 'SINBHA - Personal Habit & Task Companion',
    icon: path.join(__dirname, 'icon.png'),
    autoHideMenuBar: true,
    webPreferences: {
      preload: path.join(__dirname, 'preload.js'),
      nodeIntegration: false,
      contextIsolation: true,
      backgroundThrottling: false
    }
  });

  mainWindow.setMenu(null);

  // Zero-blank-screen protection: Load local waking screen in 0ms
  mainWindow.loadFile(path.join(__dirname, 'waking.html'));

  // Connect to backend once healthy
  let initialLoaded = false;
  async function connectBackend() {
    if (initialLoaded || !mainWindow || mainWindow.isDestroyed()) return;
    try {
      const controller = new AbortController();
      const timer = setTimeout(() => controller.abort(), 6000);
      const res = await fetch(`${config.BACKEND_URL}/api/health`, { signal: controller.signal });
      clearTimeout(timer);
      if (res.ok && !initialLoaded && mainWindow && !mainWindow.isDestroyed()) {
        initialLoaded = true;
        mainWindow.loadURL(config.BACKEND_URL);
      }
    } catch (_) {}
  }

  // Poll connection every 2 seconds
  const connInterval = setInterval(() => {
    if (initialLoaded) {
      clearInterval(connInterval);
    } else {
      connectBackend();
    }
  }, 2000);
  connectBackend();

  // Requirement 1: Reset notification flag & connect WS as soon as user logs in again
  session.defaultSession.cookies.on('changed', (_event, cookie, _cause, removed) => {
    if (cookie.name === 'sinbha_session' && !removed) {
      authNotificationShown = false;
      connectDesktopWebSocket();
    }
  });

  // Requirement 3: If server is sleeping or connection fails, show waking screen
  mainWindow.webContents.on('did-fail-load', (_event, errorCode, errorDescription) => {
    console.log(`Failed to load ${config.BACKEND_URL} (${errorCode}: ${errorDescription}). Showing waking recovery screen.`);
    mainWindow.loadFile(path.join(__dirname, 'waking.html'));
  });

  // Requirement 7: Electron Security Hardening
  // 1. Block navigation outside trusted domain
  mainWindow.webContents.on('will-navigate', (event, url) => {
    if (!url.startsWith(config.BACKEND_URL) && !url.startsWith('file://')) {
      event.preventDefault();
      shell.openExternal(url);
    }
  });

  // 2. Open any external links in the default browser
  mainWindow.webContents.setWindowOpenHandler(({ url }) => {
    shell.openExternal(url);
    return { action: 'deny' };
  });

  // 3. Disable DevTools in production release
  if (app.isPackaged) {
    mainWindow.webContents.on('devtools-opened', () => {
      mainWindow.webContents.closeDevTools();
    });
  }

  mainWindow.on('close', (event) => {
    if (!isQuitting) {
      event.preventDefault();
      mainWindow.hide();
    }
  });

  mainWindow.on('closed', () => {
    mainWindow = null;
  });
}

function createOverlayWindow() {
  const primaryDisplay = screen.getPrimaryDisplay();
  const { x, y, width, height } = primaryDisplay.bounds;

  overlayWindow = new BrowserWindow({
    x: x,
    y: y,
    width: width,
    height: height,
    transparent: true,
    frame: false,
    alwaysOnTop: true,
    skipTaskbar: true,
    hasShadow: false,
    resizable: false,
    movable: false,
    focusable: false,
    webPreferences: {
      preload: path.join(__dirname, 'preload.js'),
      nodeIntegration: false,
      contextIsolation: true,
      backgroundThrottling: false
    }
  });

  // Keep overlay above all regular desktop windows
  overlayWindow.setAlwaysOnTop(true, 'screen-saver');
  // Click-through by default
  overlayWindow.setIgnoreMouseEvents(true, { forward: true });

  overlayWindow.loadFile(path.join(__dirname, 'overlay.html'));

  overlayWindow.on('blur', () => {
    if (overlayWindow && !overlayWindow.isDestroyed()) {
      overlayWindow.webContents.send('overlay-blurred');
    }
  });

  overlayWindow.on('closed', () => {
    overlayWindow = null;
  });
}

function showMainWindow() {
  if (!mainWindow || mainWindow.isDestroyed()) {
    createMainWindow();
  } else {
    try {
      if (mainWindow.isMinimized()) mainWindow.restore();
      mainWindow.show();
      mainWindow.focus();
    } catch (e) {
      createMainWindow();
    }
  }
}

// ----------------- System Tray (Requirement 4) -----------------
function updateTrayMenu() {
  if (!tray) return;

  const startWithWindows = app.getLoginItemSettings().openAtLogin;

  const contextMenu = Menu.buildFromTemplate([
    {
      label: `🐘 Open SINBHA (v${app.getVersion()})`,
      click: () => showMainWindow()
    },
    {
      label: '💬 Open Quick Text Bird (Ctrl+Alt+B)',
      click: () => {
        if (!overlayWindow || overlayWindow.isDestroyed()) createOverlayWindow();
        if (overlayWindow && !overlayWindow.isDestroyed()) {
          overlayWindow.showInactive();
          overlayWindow.setAlwaysOnTop(true, 'screen-saver');
          overlayWindow.webContents.send('open-quick-chat');
        }
      }
    },
    { type: 'separator' },
    {
      label: remindersPaused ? '▶ Resume Reminders' : '⏸ Pause Reminders',
      click: () => {
        remindersPaused = !remindersPaused;
        updateTrayMenu();
        if (overlayWindow && !overlayWindow.isDestroyed()) overlayWindow.webContents.send('hide-bird');
      }
    },
    {
      label: '🌙 Do Not Disturb',
      type: 'checkbox',
      checked: doNotDisturb,
      click: (menuItem) => {
        doNotDisturb = menuItem.checked;
        if (doNotDisturb && overlayWindow && !overlayWindow.isDestroyed()) {
          overlayWindow.webContents.send('hide-bird');
        }
      }
    },
    {
      label: '🚀 Start with Windows',
      type: 'checkbox',
      checked: startWithWindows,
      click: (menuItem) => {
        app.setLoginItemSettings({
          openAtLogin: menuItem.checked,
          path: process.execPath
        });
        updateAutoStartState(menuItem.checked);
        updateTrayMenu();
      }
    },
    { type: 'separator' },
    {
      label: '🔄 Check for Updates...',
      click: () => checkMinimumSupportedVersion(true)
    },
    {
      label: '✨ What\'s New',
      click: () => showWhatsNewWindow(app.getVersion())
    },
    {
      label: '❌ Quit SINBHA',
      click: () => {
        isQuitting = true;
        app.quit();
      }
    }
  ]);

  tray.setContextMenu(contextMenu);
}

function createTray() {
  const iconPath = path.join(__dirname, 'tray_icon.png');
  tray = new Tray(iconPath);
  tray.setToolTip(`SINBHA - Habit & Task Companion (v${app.getVersion()})`);

  updateTrayMenu();

  tray.on('click', () => {
    showMainWindow();
  });
}

// ----------------- Background Reminder Poller (Requirement 2) -----------------
async function checkDueRemindersLoop() {
  if (remindersPaused || doNotDisturb || isBirdShowingOnOverlay) return;

  try {
    const cookieHeader = await getSessionCookieHeader();
    if (!cookieHeader) {
      // User is not logged in: overlay bird stays idle
      return;
    }

    const tzOffset = new Date().getTimezoneOffset();
    const url = `${config.BACKEND_URL}/api/reminders/check?tz_offset_minutes=${tzOffset}`;

    const res = await fetch(url, {
      headers: {
        'Cookie': cookieHeader,
        'X-Requested-With': 'XMLHttpRequest',
        'X-Client-Version': app.getVersion()
      }
    });

    if (res.ok) {
      authNotificationShown = false;
      const json = await res.json();
      if (json.reminder_needed && json.task && !json.emergency_stopped) {
        isBirdShowingOnOverlay = true;

        if (overlayWindow && !overlayWindow.isDestroyed()) {
          overlayWindow.webContents.send('show-bird', {
            task: json.task,
            reminder_id: json.reminder_id,
            is_explicit: json.is_explicit
          });
        }

        // Mark fired on backend
        if (json.reminder_id || json.is_explicit) {
          await fetch(`${config.BACKEND_URL}/api/reminders/fired`, {
            method: 'POST',
            headers: {
              'Content-Type': 'application/json',
              'Cookie': cookieHeader,
              'X-Requested-With': 'XMLHttpRequest'
            },
            body: JSON.stringify({ task_id: json.task.id, reminder_id: json.reminder_id })
          }).catch(() => {});
        }
      }
    } else if (res.status === 401) {
      // Requirement 3: 401 notification on Windows
      if (!authNotificationShown) {
        authNotificationShown = true;
        if (Notification.isSupported()) {
          const authNotif = new Notification({
            title: 'SINBHA Reminders',
            body: 'SINBHA reminders are paused, please open the app and log in again.',
            icon: path.join(__dirname, 'icon.png'),
            urgency: 'critical'
          });
          authNotif.on('click', () => {
            if (mainWindow && !mainWindow.isDestroyed()) {
              mainWindow.show();
              mainWindow.focus();
            }
          });
          authNotif.show();
        }
      }
    }
  } catch (e) {
    // Server waking up or network unavailable
  }
}

// ----------------- Desktop Device ID & Command Trace Buffer (Step C2.9 Items 1 & 2) -----------------
const commandTraceBuffer = [];

function getOrCreateDesktopDeviceId() {
  try {
    const configPath = path.join(app.getPath('userData'), 'sinbha_device_id.txt');
    if (fs.existsSync(configPath)) {
      const existing = fs.readFileSync(configPath, 'utf8').trim();
      if (existing) return existing;
    }
    const cleanHost = os.hostname().toLowerCase().replace(/[^a-z0-9]/g, '').slice(0, 8);
    const newId = `win_${cleanHost}_${Date.now().toString(36)}`;
    fs.writeFileSync(configPath, newId, 'utf8');
    return newId;
  } catch (e) {
    return 'windows_desktop';
  }
}

function recordCommandTrace(cmdId, type, handler, resultOrError, timeReceived, timeSent) {
  const trace = {
    command_id: cmdId || 'unknown',
    type: type || 'unknown',
    time_received: timeReceived || new Date().toISOString(),
    handler: handler || 'electron:unknown',
    result: typeof resultOrError === 'object' ? JSON.stringify(resultOrError) : String(resultOrError || 'completed'),
    time_sent: timeSent || new Date().toISOString()
  };
  commandTraceBuffer.unshift(trace);
  if (commandTraceBuffer.length > 50) commandTraceBuffer.pop();
  return trace;
}

let lastDesktopHeartbeatTime = 0;
let desktopWs = null;
let desktopWsPingTimer = null;
let desktopWsReconnectTimer = null;
const processedCommandIds = new Set();

function markCommandProcessed(cmdId) {
  if (!cmdId) return false;
  if (processedCommandIds.has(cmdId)) return true;
  processedCommandIds.add(cmdId);
  if (processedCommandIds.size > 200) {
    const first = processedCommandIds.values().next().value;
    processedCommandIds.delete(first);
  }
  return false;
}

let desktopDeviceRegistered = false;

async function ensureDesktopRegistered(cookieHeader) {
  if (desktopDeviceRegistered || !cookieHeader) return;
  try {
    const devId = getOrCreateDesktopDeviceId();
    const res = await fetch(`${config.BACKEND_URL}/api/devices/register`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        'Cookie': cookieHeader,
        'X-Requested-With': 'XMLHttpRequest',
        'X-Client-Version': app.getVersion()
      },
      body: JSON.stringify({
        device_id: devId,
        name: os.hostname() || 'Windows Laptop',
        platform: 'windows',
        client_version: app.getVersion(),
        version: app.getVersion()
      })
    });
    if (res.ok) desktopDeviceRegistered = true;
  } catch (_) {}
}

let lastDesktopPendingPollTime = 0;
let lastSentAppsSignature = '';
let lastSentAppsTime = 0;

async function sendDesktopHeartbeat(cookieHeader) {
  try {
    await ensureDesktopRegistered(cookieHeader);
    const devId = getOrCreateDesktopDeviceId();
    const battery = await safeGetDesktopBattery();
    const bodyObj = {
      device_id: devId,
      platform: 'windows',
      version: app.getVersion(),
      client_version: app.getVersion(),
      battery: battery ? battery.percentage : 100,
      is_charging: battery ? battery.isPlugged : true,
      supported_tools: [
        'open_app', 'open_url', 'open_settings', 'find_installed_app',
        'type_text', 'type_input', 'press_keys', 'desktop_screen_action', 'screen_task',
        'lock_workstation', 'send_note', 'ring_phone', 'emergency_stop', 'get_device_status'
      ]
    };
    const now = Date.now();
    const installed = getInstalledApps();
    const appsSig = `${installed.length}:${installed[0]?.name || ''}:${installed[installed.length - 1]?.name || ''}`;
    if (appsSig !== lastSentAppsSignature || (now - lastSentAppsTime) > 1800000) {
      bodyObj.installed_apps = installed;
      lastSentAppsSignature = appsSig;
      lastSentAppsTime = now;
    }
    await fetch(`${config.BACKEND_URL}/api/devices/heartbeat`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        'Cookie': cookieHeader,
        'X-Requested-With': 'XMLHttpRequest',
        'X-Client-Version': app.getVersion()
      },
      body: JSON.stringify(bodyObj)
    }).catch(() => {});
  } catch (e) {}
}

async function executeDesktopCommandPacket(cmd, devId, cookieHeader) {
  if (!cmd || typeof cmd !== 'object') return;
  const type = cmd.command_type || cmd.type;
  const payload = cmd.payload || {};
  const cmdId = cmd.id || cmd.command_id;
  if (cmdId && markCommandProcessed(cmdId)) return;

  const timeReceived = new Date().toISOString();
  let handlerName = 'electron:unknown';

  if (cmdId) {
    if (desktopWs && desktopWs.readyState === 1) {
      try {
        desktopWs.send(JSON.stringify({ type: 'command_status', command_id: cmdId, status: 'started', timestamp: timeReceived }));
      } catch (_) {}
    } else if (cookieHeader) {
      fetch(`${config.BACKEND_URL}/api/devices/command-status`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'Cookie': cookieHeader, 'X-Requested-With': 'XMLHttpRequest' },
        body: JSON.stringify({ command_id: cmdId, device_id: devId, status: 'started', client_timestamp: timeReceived })
      }).catch(() => {});
    }
  }

  const rawScreenAct = String(payload.action || '').trim().toLowerCase();
  const isMutatingCommand = (
    type === 'open_app' ||
    type === 'open_url' ||
    type === 'open_settings' ||
    type === 'type_input' ||
    type === 'type_text' ||
    type === 'press_keys' ||
    (type === 'desktop_screen_action' && !['dump_tree', 'dump_screen', 'capture_screen'].includes(rawScreenAct))
  );
  if (isMutatingCommand && overlayWindow && !overlayWindow.isDestroyed()) {
    try {
      overlayWindow.setIgnoreMouseEvents(true, { forward: true });
      overlayWindow.setFocusable(false);
      overlayWindow.webContents.send('close-quick-chat');
    } catch (_) {}
  }

  let outcome = { success: false };
  if (type === 'open_app') {
    handlerName = 'electron:safeLaunchDesktopApp';
    outcome = await safeLaunchDesktopApp(payload);
  } else if (type === 'open_settings') {
    handlerName = 'electron:safeOpenSettings';
    outcome = await safeOpenSettings(payload.page || payload.target || payload.app || 'settings');
  } else if (type === 'open_url') {
    handlerName = 'electron:openUrlWithBrowser';
    outcome = await openUrlWithBrowser(payload.url || '', payload.browser || 'default');
  } else if (type === 'type_input' || type === 'type_text') {
    handlerName = 'electron:safeTypeInput';
    outcome = await safeTypeInput(payload);
  } else if (type === 'press_keys') {
    handlerName = 'electron:safePressKeys';
    outcome = await safePressKeys(payload.keys || payload);
  } else if (type === 'desktop_screen_action') {
    handlerName = 'electron:safeDesktopScreenAction';
    outcome = await safeDesktopScreenAction(payload);
  } else if (type === 'find_installed_app') {
    handlerName = 'electron:findInstalledApp';
    const q = payload.query || payload.app || payload.name || '';
    const matches = findInstalledApp(q);
    outcome = { success: true, status: 'succeeded', query: q, matches };
  } else if (type === 'send_note') {
    handlerName = 'electron:sendNote';
    const title = payload.title || 'Note from Paired Device';
    const body = payload.text || payload.message || '';
    if (Notification.isSupported()) {
      new Notification({ title, body, icon: path.join(__dirname, 'icon.png') }).show();
      outcome = { success: true, status: 'succeeded', delivered: true, method: 'windows_notification' };
    } else {
      outcome = { success: false, status: 'failed', error: 'notifications_unsupported' };
    }
  } else if (type === 'ring_phone') {
    handlerName = 'electron:ringDesktopAlert';
    if (Notification.isSupported()) {
      const ringNotif = new Notification({
        title: '🔔 Ringing Desktop Alert',
        body: `Remote ring triggered by ${payload.sender_name || cmd.sender_name || 'Paired Companion'}.`,
        icon: path.join(__dirname, 'icon.png'),
        urgency: 'critical'
      });
      ringNotif.on('click', () => showMainWindow());
      ringNotif.show();
      outcome = { success: true, status: 'succeeded', status_detail: 'ringing', method: 'windows_notification' };
    } else {
      outcome = { success: false, status: 'failed', error: 'notifications_unsupported' };
    }
  } else if (type === 'emergency_stop') {
    handlerName = 'electron:emergencyStop';
    remindersPaused = true;
    isBirdShowingOnOverlay = false;
    if (overlayWindow && !overlayWindow.isDestroyed()) {
      overlayWindow.webContents.send('hide-bird');
    }
    updateTrayMenu();
    outcome = { success: true, status: 'succeeded', emergency_stopped: true };
  } else if (type === 'get_device_status') {
    handlerName = 'electron:getDeviceStatus';
    const bat = await safeGetDesktopBattery();
    const installed = getInstalledApps();
    outcome = {
      success: true,
      status: 'succeeded',
      platform: 'windows',
      hostname: os.hostname(),
      app_version: app.getVersion(),
      battery: bat ? bat.percentage : 100,
      is_charging: bat ? bat.isPlugged : true,
      installed_apps_count: Array.isArray(installed) ? installed.length : 0,
      reminders_paused: remindersPaused,
      dnd: doNotDisturb
    };
  } else if (type === 'lock_workstation') {
    handlerName = 'electron:safeLockWorkstation';
    outcome = await safeLockWorkstation();
  } else {
    handlerName = 'electron:unsupported';
    outcome = { success: false, status: 'failed', error: `Unsupported command type: ${type}` };
  }

  const timeSent = new Date().toISOString();
  const isNotInstalled = outcome && (outcome.status === 'not_installed' || outcome.app_not_found || outcome.error === 'not_installed');
  const isSentNotVerified = outcome && outcome.status === 'sent_not_verified';
  const st = outcome && outcome.success ? (outcome.status || 'succeeded') : (isNotInstalled ? 'not_installed' : (isSentNotVerified ? 'sent_not_verified' : 'failed'));
  recordCommandTrace(cmdId, type, handlerName, outcome, timeReceived, timeSent);

  if (cmdId) {
    let ackedViaWs = false;
    if (desktopWs && desktopWs.readyState === 1) {
      try {
        desktopWs.send(JSON.stringify({
          type: 'command_status',
          command_id: cmdId,
          status: st,
          result: outcome,
          error: outcome && outcome.error ? outcome.error : undefined,
          timestamp: timeSent
        }));
        ackedViaWs = true;
      } catch (_) {}
    }
    if (!ackedViaWs && cookieHeader) {
      await fetch(`${config.BACKEND_URL}/api/devices/command-status`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'Cookie': cookieHeader, 'X-Requested-With': 'XMLHttpRequest' },
        body: JSON.stringify({
          command_id: cmdId,
          device_id: devId,
          status: st,
          result: outcome,
          error: outcome && outcome.error ? outcome.error : undefined,
          client_timestamp: timeSent
        })
      }).catch(() => {});

      await fetch(`${config.BACKEND_URL}/api/devices/commands/${encodeURIComponent(cmdId)}/ack`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'Cookie': cookieHeader, 'X-Requested-With': 'XMLHttpRequest' },
        body: JSON.stringify({ status: st, command_id: cmdId, device_id: devId, result: outcome, client_timestamp: timeSent })
      }).catch(() => {});
    }
  }
}

async function connectDesktopWebSocket() {
  if (typeof WebSocket !== 'function') return;
  if (desktopWs && (desktopWs.readyState === 0 || desktopWs.readyState === 1)) return;
  const tokenVal = await getSessionTokenValue();
  if (!tokenVal) return;

  const devId = getOrCreateDesktopDeviceId();
  const wsBase = config.BACKEND_URL.replace(/^http/i, 'ws');
  const wsUrl = `${wsBase}/api/ws/devices?device_id=${encodeURIComponent(devId)}&version=${encodeURIComponent(app.getVersion())}`;

  try {
    const ws = new WebSocket(wsUrl);
    desktopWs = ws;

    ws.onopen = async () => {
      try {
        ws.send(JSON.stringify({
          type: 'auth',
          token: tokenVal,
          device_id: devId,
          version: app.getVersion()
        }));
        const bat = await safeGetDesktopBattery();
        ws.send(JSON.stringify({
          type: 'device_status',
          platform: 'windows',
          version: app.getVersion(),
          battery: bat ? bat.percentage : 100,
          is_charging: bat ? bat.isPlugged : true,
          supported_tools: [
            'open_app', 'open_url', 'open_settings', 'find_installed_app',
            'type_text', 'type_input', 'press_keys', 'desktop_screen_action', 'screen_task',
            'lock_workstation', 'send_note', 'ring_phone', 'emergency_stop', 'get_device_status'
          ]
        }));
      } catch (_) {}

      if (desktopWsPingTimer) clearInterval(desktopWsPingTimer);
      desktopWsPingTimer = setInterval(() => {
        if (desktopWs && desktopWs.readyState === 1) {
          try { desktopWs.send(JSON.stringify({ type: 'ping', time: Date.now() })); } catch (_) {}
        }
      }, 20000);
    };

    ws.onmessage = async (event) => {
      try {
        const msg = JSON.parse(typeof event.data === 'string' ? event.data : event.data.toString());
        if (!msg || typeof msg !== 'object') return;
        const mType = msg.type;
        if (mType === 'pong' || mType === 'ready' || mType === 'command_result') return;
        if (mType === 'emergency_stop') {
          remindersPaused = true;
          isBirdShowingOnOverlay = false;
          if (overlayWindow && !overlayWindow.isDestroyed()) overlayWindow.webContents.send('hide-bird');
          updateTrayMenu();
          return;
        }
        if (mType === 'screen_agent_state' && overlayWindow && !overlayWindow.isDestroyed()) {
          overlayWindow.webContents.send('screen-agent-state', msg);
          return;
        }
        if (msg.id || msg.command_id || msg.command_type) {
          const cookieHeader = await getSessionCookieHeader();
          await executeDesktopCommandPacket(msg, devId, cookieHeader);
        }
      } catch (_) {}
    };

    ws.onclose = () => {
      if (desktopWsPingTimer) { clearInterval(desktopWsPingTimer); desktopWsPingTimer = null; }
      if (desktopWs === ws) desktopWs = null;
      if (!isQuitting && !desktopWsReconnectTimer) {
        desktopWsReconnectTimer = setTimeout(() => {
          desktopWsReconnectTimer = null;
          connectDesktopWebSocket();
        }, 4000);
      }
    };

    ws.onerror = () => {
      try { ws.close(); } catch (_) {}
    };
  } catch (_) {}
}

// ----------------- Desktop Remote Command Poller Loop -----------------
async function checkPendingDesktopCommandsLoop() {
  try {
    const cookieHeader = await getSessionCookieHeader();
    if (!cookieHeader) return;

    if (!desktopWs || desktopWs.readyState !== 1) {
      connectDesktopWebSocket();
    }

    await ensureDesktopRegistered(cookieHeader);

    // Periodically report heartbeat and presence (every 60s)
    const now = Date.now();
    if (now - lastDesktopHeartbeatTime > 60000) {
      lastDesktopHeartbeatTime = now;
      sendDesktopHeartbeat(cookieHeader);
    }

    // When WebSocket is connected, only run safety HTTP /pending sweep every 12s (instead of 1s flood)
    const wsOpen = Boolean(desktopWs && desktopWs.readyState === 1);
    const minPollInterval = wsOpen ? 12000 : 1200;
    if (now - lastDesktopPendingPollTime < minPollInterval) {
      return;
    }
    lastDesktopPendingPollTime = now;

    // Get stable unified device ID (Step C2.9 Item 2)
    const devId = getOrCreateDesktopDeviceId();

    const url = `${config.BACKEND_URL}/api/devices/commands/pending?device_id=${encodeURIComponent(devId)}`;
    const res = await fetch(url, {
      headers: {
        'Cookie': cookieHeader,
        'X-Requested-With': 'XMLHttpRequest',
        'X-Client-Version': app.getVersion()
      }
    });

    if (res.ok) {
      const data = await res.json();
      if (data && Array.isArray(data.commands) && data.commands.length > 0) {
        for (const cmd of data.commands) {
          await executeDesktopCommandPacket(cmd, devId, cookieHeader);
        }
      }
    }
  } catch (e) {}
}

// ----------------- What's New Window (Requirement 6) -----------------
function checkWhatsNew() {
  try {
    const configPath = path.join(app.getPath('userData'), 'sinbha_state.json');
    let state = {};
    if (fs.existsSync(configPath)) {
      try {
        state = JSON.parse(fs.readFileSync(configPath, 'utf8'));
      } catch (err) {}
    }

    const currentVersion = app.getVersion();
    if (state.lastSeenVersion !== currentVersion) {
      state.lastSeenVersion = currentVersion;
      fs.writeFileSync(configPath, JSON.stringify(state, null, 2));

      // Show What's New card after a short delay
      setTimeout(() => {
        showWhatsNewWindow(currentVersion);
      }, 1800);
    }
  } catch (e) {
    console.error('Error in checkWhatsNew:', e);
  }
}

function showWhatsNewWindow(version) {
  const whatsNewWin = new BrowserWindow({
    width: 460,
    height: 520,
    resizable: false,
    minimizable: false,
    maximizable: false,
    title: `What's New in SINBHA v${version}`,
    icon: path.join(__dirname, 'icon.png'),
    autoHideMenuBar: true,
    webPreferences: {
      preload: path.join(__dirname, 'preload.js'),
      nodeIntegration: false,
      contextIsolation: true
    }
  });

  whatsNewWin.loadFile(path.join(__dirname, 'whats_new.html'));
  whatsNewWin.webContents.on('did-finish-load', () => {
    const features = config.WHATS_NEW[version] || [
      '🐘 Improvements to habit memory & task intelligence',
      '⚡ Faster cloud synchronization & automated reminders'
    ];
    whatsNewWin.webContents.send('whats-new-data', { version, features });
  });
}

// ----------------- Auto-Updater (Requirement 5) -----------------
function setupAutoUpdater() {
  if (!autoUpdater) return;

  autoUpdater.autoDownload = true;
  autoUpdater.autoInstallOnAppQuit = true;

  autoUpdater.on('update-available', (info) => {
    console.log('Update available:', info.version);
  });

  autoUpdater.on('update-downloaded', (info) => {
    dialog.showMessageBox({
      type: 'info',
      title: 'Update Ready 🐘',
      message: `SINBHA v${info.version} is downloaded and ready!`,
      detail: 'Restart the app now to apply the update and see what\'s new.',
      buttons: ['Restart Now', 'Later'],
      defaultId: 0,
      cancelId: 1
    }).then((res) => {
      if (res.response === 0) {
        autoUpdater.quitAndInstall();
      }
    });
  });

  // Check on startup after 5 seconds
  setTimeout(() => {
    autoUpdater.checkForUpdatesAndNotify().catch(() => {});
  }, 5000);

  // Check periodically (every 4 hours)
  setInterval(() => {
    autoUpdater.checkForUpdatesAndNotify().catch(() => {});
  }, config.UPDATE_CHECK_INTERVAL_MS);
}

// ----------------- Minimum Version Gate (Requirement 5) -----------------
function isOlderVersion(current, minimum) {
  if (!current || !minimum) return false;
  const cParts = current.split('.').map(n => parseInt(n, 10) || 0);
  const mParts = minimum.split('.').map(n => parseInt(n, 10) || 0);
  for (let i = 0; i < Math.max(cParts.length, mParts.length); i++) {
    const c = cParts[i] || 0;
    const m = mParts[i] || 0;
    if (c < m) return true;
    if (c > m) return false;
  }
  return false;
}

async function checkMinimumSupportedVersion(isManual = false) {
  try {
    const res = await fetch(`${config.BACKEND_URL}/api/app/version-check?t=${Date.now()}`, { cache: 'no-store' });
    if (!res.ok) {
      if (isManual) {
        dialog.showMessageBox({
          type: 'warning',
          title: 'Update Check Failed',
          message: 'Could not connect to update server.',
          detail: 'Please check your internet connection and try again.'
        });
      }
      return;
    }
    const data = await res.json();

    // Requirement 4: Safety guard against accidental lockout
    if (data.min_version_desktop && data.latest_version_desktop) {
      if (isOlderVersion(data.latest_version_desktop, data.min_version_desktop)) {
        console.warn(`⚠️ [SAFETY LOCKOUT PREVENTED] min_version_desktop (${data.min_version_desktop}) exceeds latest_version_desktop (${data.latest_version_desktop}). Ignoring to prevent accidental user lockout.`);
        return;
      }
    }

    const currentVersion = app.getVersion();
    const minRequired = data.min_version_desktop || '1.0.0';
    const latestAvail = data.latest_version_desktop || minRequired;
    const isMandatory = isOlderVersion(currentVersion, minRequired);
    const isUpdateAvailable = isOlderVersion(currentVersion, latestAvail);

    if (isMandatory || isUpdateAvailable) {
      const downloadLink = data.download_url_desktop || 'https://sinbha.vercel.app/download/windows';
      const choice = await dialog.showMessageBox({
        type: isMandatory ? 'warning' : 'info',
        title: isMandatory ? 'Update Required 🐘' : 'New Version Available! 🐘',
        message: isMandatory ? 'Please update SINBHA to continue.' : `A newer version of SINBHA (v${latestAvail}) is available!`,
        detail: isMandatory
          ? `Your version (${currentVersion}) is no longer supported. Minimum required version is ${minRequired}.`
          : `You are currently using v${currentVersion}. Click "Download Update" to install the newest update.`,
        buttons: isMandatory ? ['Download Update ⚡', 'Close SINBHA'] : ['Download Update ⚡', 'Maybe Later'],
        defaultId: 0,
        cancelId: 1
      });
      if (choice.response === 0) {
        shell.openExternal(downloadLink);
      }
      if (isMandatory) {
        app.exit(0);
      }
    } else if (isManual) {
      dialog.showMessageBox({
        type: 'info',
        title: 'SINBHA is Up to Date 🐘',
        message: `You're on the latest version of SINBHA (v${currentVersion})! ✨`,
        detail: 'Everything is up to date with your companion.',
        buttons: ['OK']
      });
    }
  } catch (e) {
    if (isManual) {
      dialog.showMessageBox({
        type: 'warning',
        title: 'Update Check Failed',
        message: 'Could not connect to update server.',
        detail: 'Please check your internet connection and try again.'
      });
    }
  }
}

// ----------------- IPC Handlers -----------------
function setupIpcHandlers() {
  // Click-through toggler
  ipcMain.on('set-ignore-mouse-events', (event, ignore, options) => {
    const win = BrowserWindow.fromWebContents(event.sender);
    if (win && !win.isDestroyed()) {
      win.setIgnoreMouseEvents(ignore, options);
    }
  });

  // Toggle overlay focusable so Quick-Chat input can receive keyboard typing cleanly
  ipcMain.handle('set-overlay-focusable', (_event, focusable) => {
    isOverlayQuickChatOpen = Boolean(focusable);
    if (overlayWindow && !overlayWindow.isDestroyed()) {
      overlayWindow.setAlwaysOnTop(true, 'screen-saver');
      overlayWindow.setFocusable(Boolean(focusable));
      if (focusable) {
        overlayWindow.show();
        overlayWindow.moveTop();
        overlayWindow.focus();
      }
    }
    return true;
  });

  ipcMain.on('report-bird-hitbox', (_event, rect) => {
    if (rect && typeof rect === 'object') {
      birdHitbox = {
        x: Math.round(Number(rect.x) || 0),
        y: Math.round(Number(rect.y) || 0),
        width: Math.max(40, Math.round(Number(rect.width) || 110)),
        height: Math.max(40, Math.round(Number(rect.height) || 196)),
      };
    }
  });

  // Send a quick chat message directly from the left-edge perched bird overlay
  ipcMain.handle('send-quick-chat', async (_event, messageText) => {
    const msg = String(messageText || '').trim();
    if (!msg) return { ok: false, error: 'Empty message' };
    const cookieHeader = await getSessionCookieHeader();
    if (!cookieHeader) {
      return { ok: false, authRequired: true, error: 'Please sign in inside SINBHA first.' };
    }
    try {
      const devId = getOrCreateDesktopDeviceId();
      const res = await fetch(`${config.BACKEND_URL}/api/chat`, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          'Cookie': cookieHeader,
          'X-Requested-With': 'XMLHttpRequest'
        },
        body: JSON.stringify({
          message: msg,
          tz_offset_minutes: new Date().getTimezoneOffset(),
          timezone: Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC',
          source_device: 'laptop',
          device_id: devId
        })
      });
      if (res.status === 401) {
        return { ok: false, authRequired: true, error: 'Session expired. Please open SINBHA to log in.' };
      }
      const data = await res.json().catch(() => ({}));
      if (res.ok && data && (data.task_confirmed || data.task_action_performed)) {
        setTimeout(checkDueRemindersLoop, 600);
      }
      return { ok: res.ok, data };
    } catch (e) {
      return { ok: false, error: e.message || 'Network error' };
    }
  });

  ipcMain.handle('trigger-emergency-stop', async () => {
    const cookieHeader = await getSessionCookieHeader();
    if (overlayWindow && !overlayWindow.isDestroyed()) {
      overlayWindow.webContents.send('screen-agent-state', { active: false, goal: '' });
    }
    if (!cookieHeader) return { ok: false };
    try {
      const res = await fetch(`${config.BACKEND_URL}/api/stop`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'Cookie': cookieHeader, 'X-Requested-With': 'XMLHttpRequest' },
        body: JSON.stringify({})
      });
      return { ok: res.ok };
    } catch (_) {
      return { ok: false };
    }
  });

  ipcMain.handle('confirm-task-proposal', async (_event, payload) => {
    const cookieHeader = await getSessionCookieHeader();
    if (!cookieHeader) {
      return { ok: false, authRequired: true, error: 'Please sign in inside SINBHA first.' };
    }
    try {
      const res = await fetch(`${config.BACKEND_URL}/api/tasks/confirm`, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          'Cookie': cookieHeader,
          'X-Requested-With': 'XMLHttpRequest'
        },
        body: JSON.stringify(payload || {})
      });
      if (res.status === 401) {
        return { ok: false, authRequired: true, error: 'Session expired. Please open SINBHA to log in.' };
      }
      const data = await res.json().catch(() => ({}));
      if (res.ok && data && data.success) {
        setTimeout(checkDueRemindersLoop, 600);
      }
      return { ok: res.ok, data };
    } catch (e) {
      return { ok: false, error: e.message || 'Network error' };
    }
  });

  ipcMain.handle('cancel-task-proposal', async () => {
    const cookieHeader = await getSessionCookieHeader();
    if (!cookieHeader) {
      return { ok: false, authRequired: true, error: 'Please sign in inside SINBHA first.' };
    }
    try {
      const res = await fetch(`${config.BACKEND_URL}/api/tasks/cancel`, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          'Cookie': cookieHeader,
          'X-Requested-With': 'XMLHttpRequest'
        },
        body: JSON.stringify({})
      });
      const data = await res.json().catch(() => ({}));
      return { ok: res.ok, data };
    } catch (e) {
      return { ok: false, error: e.message || 'Network error' };
    }
  });

  ipcMain.handle('confirm-action', async (_event, action) => {
    const cookieHeader = await getSessionCookieHeader();
    if (!cookieHeader) {
      return { ok: false, authRequired: true, error: 'Please sign in inside SINBHA first.' };
    }
    try {
      const res = await fetch(`${config.BACKEND_URL}/api/confirm-action`, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          'Cookie': cookieHeader,
          'X-Requested-With': 'XMLHttpRequest'
        },
        body: JSON.stringify({ action: String(action || 'confirm') })
      });
      const data = await res.json().catch(() => ({}));
      return { ok: res.ok, data };
    } catch (e) {
      return { ok: false, error: e.message || 'Network error' };
    }
  });

  ipcMain.handle('sync-desktop-reminders', async () => {
    setTimeout(checkDueRemindersLoop, 300);
    return true;
  });

  // Open Chat from Overlay Bird
  ipcMain.on('open-chat-window', () => {
    showMainWindow();
  });

  // Dismiss bird
  ipcMain.on('dismiss-bird', () => {
    isBirdShowingOnOverlay = false;
    if (overlayWindow && !overlayWindow.isDestroyed()) {
      overlayWindow.webContents.send('hide-bird');
    }
  });

  // Bird departed off-screen: check for next task in line!
  ipcMain.on('bird-departed', () => {
    isBirdShowingOnOverlay = false;
    setTimeout(checkDueRemindersLoop, 2000);
  });

  // Mark task done from bird popup
  ipcMain.handle('mark-task-done', async (_event, taskId) => {
    const cookieHeader = await getSessionCookieHeader();
    try {
      const res = await fetch(`${config.BACKEND_URL}/api/tasks/${taskId}`, {
        method: 'PATCH',
        headers: {
          'Content-Type': 'application/json',
          'Cookie': cookieHeader || '',
          'X-Requested-With': 'XMLHttpRequest'
        },
        body: JSON.stringify({ status: 'completed' })
      });
      return { success: res.ok };
    } catch (e) {
      return { success: false };
    }
  });

  // Snooze reminder from bird popup or client (with local timer for offline reliability)
  ipcMain.handle('snooze-reminder', async (_event, taskId, minutes, taskTitle) => {
    const mins = Math.max(1, parseInt(minutes, 10) || 2);
    const ms = mins * 60 * 1000;

    // 1. Local offline timer on Windows
    if (localSnoozeTimers.has(taskId)) {
      clearTimeout(localSnoozeTimers.get(taskId));
    }
    const timer = setTimeout(() => {
      localSnoozeTimers.delete(taskId);
      if (remindersPaused || doNotDisturb) return;
      isBirdShowingOnOverlay = true;
      if (!overlayWindow || overlayWindow.isDestroyed()) createOverlayWindow();
      if (overlayWindow && !overlayWindow.isDestroyed()) {
        overlayWindow.webContents.send('show-bird', {
          task: { id: taskId, title: taskTitle || 'Snoozed Task' },
          reminder_id: `snooze_${taskId}`,
          is_explicit: true
        });
      }
    }, ms);
    localSnoozeTimers.set(taskId, timer);

    // 2. Sync to cloud backend
    const cookieHeader = await getSessionCookieHeader();
    try {
      const res = await fetch(`${config.BACKEND_URL}/api/reminders/snooze`, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          'Cookie': cookieHeader || '',
          'X-Requested-With': 'XMLHttpRequest'
        },
        body: JSON.stringify({ task_id: taskId, minutes: mins })
      });
      return { success: res.ok };
    } catch (e) {
      return { success: true, offline: true };
    }
  });

  // Status & Settings for UI
  ipcMain.handle('get-computer-name', () => {
    return os.hostname() || 'Windows PC';
  });

  ipcMain.handle('get-app-status', () => {
    return {
      version: app.getVersion(),
      backendUrl: config.BACKEND_URL,
      dnd: doNotDisturb,
      paused: remindersPaused,
      startWithWindows: app.getLoginItemSettings().openAtLogin
    };
  });

  ipcMain.handle('switch-backend-url', async (_event, newUrl) => {
    if (mainWindow && !mainWindow.isDestroyed() && newUrl) {
      config.BACKEND_URL = newUrl;
      console.log(`[Backend Switch] Switching backend URL to: ${newUrl}`);
      mainWindow.loadURL(newUrl);
      return true;
    }
    return false;
  });

  ipcMain.handle('set-dnd', (_event, enabled) => {
    doNotDisturb = enabled;
    updateTrayMenu();
    return { dnd: doNotDisturb };
  });

  ipcMain.handle('set-start-with-windows', (_event, enabled) => {
    app.setLoginItemSettings({
      openAtLogin: enabled,
      path: process.execPath
    });
    updateAutoStartState(Boolean(enabled));
    updateTrayMenu();
    return { startWithWindows: enabled };
  });

  // Step 16b: Native Device Commands
  ipcMain.on('show-device-notification', (_event, data) => {
    if (Notification.isSupported()) {
      new Notification({
        title: data.title || 'SINBHA Note',
        body: data.body || '',
        icon: path.join(__dirname, 'icon.png')
      }).show();
    }
  });

  ipcMain.handle('show-confirm-dialog', async (_event, options) => {
    const parent = mainWindow && !mainWindow.isDestroyed() ? mainWindow : null;
    const res = await dialog.showMessageBox(parent, {
      type: 'question',
      buttons: ['Allow', 'Deny'],
      defaultId: 0,
      cancelId: 1,
      title: options.title || 'Incoming Remote Action',
      message: options.message || 'A paired device requested an action:',
      detail: options.detail || ''
    });
    return res.response === 0;
  });

  let activeDesktopRingNotification = null;
  ipcMain.on('start-alarm-ring', (_event, sender) => {
    if (Notification.isSupported()) {
      activeDesktopRingNotification = new Notification({
        title: '🔔 Ringing Desktop Alert',
        body: `Remote ring triggered by ${sender || 'Paired Companion'}. Open SINBHA to stop.`,
        icon: path.join(__dirname, 'icon.png'),
        urgency: 'critical'
      });
      activeDesktopRingNotification.on('click', () => {
        if (mainWindow && !mainWindow.isDestroyed()) {
          mainWindow.show();
          mainWindow.focus();
        }
      });
      activeDesktopRingNotification.show();
    }
  });

  ipcMain.on('stop-alarm-ring', () => {
    if (activeDesktopRingNotification) {
      try { activeDesktopRingNotification.close(); } catch (e) {}
      activeDesktopRingNotification = null;
    }
  });

  // Step 16c & C2.9: Cross-Device App Launcher, Trace & Hardware Control
  ipcMain.handle('get-device-id', () => {
    return getOrCreateDesktopDeviceId();
  });

  ipcMain.handle('get-command-trace', () => {
    return commandTraceBuffer;
  });

  ipcMain.handle('launch-desktop-app', async (_event, appNameOrTarget) => {
    const t0 = new Date().toISOString();
    const outcome = await safeLaunchDesktopApp(appNameOrTarget);
    const t1 = new Date().toISOString();
    const cmdId = 'local_' + Date.now();
    recordCommandTrace(cmdId, 'open_app', 'electron:safeLaunchDesktopApp', outcome, t0, t1);
    return outcome;
  });

  ipcMain.handle('type-input', async (_event, payload) => {
    const t0 = new Date().toISOString();
    const outcome = await safeTypeInput(payload);
    const t1 = new Date().toISOString();
    recordCommandTrace('local_' + Date.now(), 'type_input', 'electron:safeTypeInput', outcome, t0, t1);
    return outcome;
  });

  ipcMain.handle('lock-workstation', async () => {
    return safeLockWorkstation();
  });

  ipcMain.handle('get-desktop-battery', async () => {
    return safeGetDesktopBattery();
  });

  ipcMain.handle('get-installed-apps', async () => {
    return getInstalledApps();
  });

  // Step C2: Laptop Tools IPC Handlers
  ipcMain.handle('find-installed-app', async (_event, query) => {
    return findInstalledApp(query);
  });

  ipcMain.handle('press-keys', async (_event, keys) => {
    return safePressKeys(keys);
  });

  ipcMain.handle('open-url-with-browser', async (_event, payload) => {
    const url = typeof payload === 'string' ? payload : (payload && payload.url);
    const browser = typeof payload === 'object' && payload !== null ? payload.browser : 'default';
    return openUrlWithBrowser(url, browser);
  });

  ipcMain.handle('open-app-with-fallback', async (_event, payload) => {
    const appName = typeof payload === 'string' ? payload : (payload && payload.app);
    const preferredBrowser = typeof payload === 'object' && payload !== null ? (payload.preferredBrowser || 'chrome') : 'chrome';
    return openAppWithFallback(appName, preferredBrowser);
  });
}

function updateAutoStartState(enabled) {
  try {
    const configPath = path.join(app.getPath('userData'), 'sinbha_state.json');
    let state = {};
    if (fs.existsSync(configPath)) {
      try { state = JSON.parse(fs.readFileSync(configPath, 'utf8')); } catch (_) {}
    }
    state.userSetAutoStart = true;
    state.autoStartEnabled = Boolean(enabled);
    fs.writeFileSync(configPath, JSON.stringify(state, null, 2));
  } catch (_) {}
}

function ensureAutoStartInitialized() {
  if (!app.isPackaged) return;
  try {
    const configPath = path.join(app.getPath('userData'), 'sinbha_state.json');
    let state = {};
    if (fs.existsSync(configPath)) {
      try { state = JSON.parse(fs.readFileSync(configPath, 'utf8')); } catch (_) {}
    }
    if (!state.userSetAutoStart) {
      app.setLoginItemSettings({ openAtLogin: true, path: process.execPath });
      state.userSetAutoStart = true;
      state.autoStartEnabled = true;
      fs.writeFileSync(configPath, JSON.stringify(state, null, 2));
    }
  } catch (_) {}
}

// ----------------- App Lifecycle -----------------
const gotTheLock = app.requestSingleInstanceLock();

if (!gotTheLock) {
  app.quit();
} else {
  app.on('second-instance', () => {
    showMainWindow();
  });

  app.whenReady().then(() => {
    setupIpcHandlers();
    createMainWindow();
    createOverlayWindow();
    createTray();
    ensureAutoStartInitialized();

    try {
      globalShortcut.register('CommandOrControl+Alt+B', () => {
        if (!overlayWindow || overlayWindow.isDestroyed()) createOverlayWindow();
        if (overlayWindow && !overlayWindow.isDestroyed()) {
          overlayWindow.showInactive();
          overlayWindow.setAlwaysOnTop(true, 'screen-saver');
          overlayWindow.webContents.send('open-quick-chat');
        }
      });
    } catch (_) {}

    // Zero-shell native cursor hit-test helper (60ms, <0.05ms CPU): ensures clicking the edge bird
    // never misses due to asynchronous Chromium mouseenter/click-through transitions.
    setInterval(() => {
      if (!overlayWindow || overlayWindow.isDestroyed() || isOverlayQuickChatOpen || isBirdShowingOnOverlay) return;
      try {
        const pt = screen.getCursorScreenPoint();
        const bounds = overlayWindow.getBounds();
        const rx = pt.x - bounds.x;
        const ry = pt.y - bounds.y;
        const inBird = (
          rx >= Math.max(0, birdHitbox.x) &&
          rx <= (birdHitbox.x + birdHitbox.width) &&
          ry >= Math.max(0, birdHitbox.y) &&
          ry <= (birdHitbox.y + birdHitbox.height)
        );
        if (inBird !== overlayHoverHitActive) {
          overlayHoverHitActive = inBird;
          if (inBird) {
            overlayWindow.setIgnoreMouseEvents(false);
          } else {
            overlayWindow.setIgnoreMouseEvents(true, { forward: true });
          }
        }
      } catch (_) {}
    }, 60);

    // Catch-up check on startup & responsive 15s polling so 1-minute reminders fire right on time
    setTimeout(checkDueRemindersLoop, 3000);
    setInterval(checkDueRemindersLoop, Math.min(15, config.REMINDER_POLL_INTERVAL_SECONDS) * 1000);

    // Real-time WebSocket + 1.0s fallback poller for instant desktop delivery
    setTimeout(connectDesktopWebSocket, 1200);
    setTimeout(checkPendingDesktopCommandsLoop, 1000);
    setInterval(checkPendingDesktopCommandsLoop, 1000);

    // 24/7 overlay health + Z-order keepalive + fullscreen/video edge watcher (no focus steal)
    setInterval(async () => {
      if (!overlayWindow || overlayWindow.isDestroyed()) {
        createOverlayWindow();
      }
      if (!overlayWindow || overlayWindow.isDestroyed()) return;
      try {
        overlayWindow.setAlwaysOnTop(true, 'screen-saver');
        const fsInfo = await checkForegroundFullscreenVideo();
        if (fsInfo && typeof fsInfo.active === 'boolean') {
          overlayWindow.webContents.send('video-playback-mode', {
            active: fsInfo.active,
            title: fsInfo.title || '',
            edgeOffsetPx: 62
          });
        }
      } catch (_) {}
    }, 3000);

    // Auto-update & What's New checks
    setupAutoUpdater();
    checkWhatsNew();
    checkMinimumSupportedVersion();

    app.on('activate', () => {
      if (BrowserWindow.getAllWindows().length === 0) {
        createMainWindow();
        createOverlayWindow();
      }
    });
  });

  app.on('will-quit', () => {
    try { globalShortcut.unregisterAll(); } catch (_) {}
  });

  app.on('before-quit', () => {
    isQuitting = true;
  });
}
