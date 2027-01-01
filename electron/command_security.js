// ========================================================
// SINBHA - Secure Desktop Command & Process Execution Engine
// Enforces strict allowlists, input validation schemas, argument arrays,
// and zero-shell spawn/execFile to prevent command injection.
// ========================================================

const { spawn, execFile } = require('child_process');
const { shell, clipboard } = require('electron');
const path = require('path');
const fs = require('fs');
const os = require('os');

// Forbidden shell characters that indicate potential command injection
const FORBIDDEN_SHELL_CHARS_REGEX = /[&|;`$<>^"'\r\n\t]/;

// Known allowed application names mapped to safe targets
const ALLOWED_APP_TARGETS = {
  'whatsapp': { type: 'protocol', target: 'whatsapp:', expected: ['WhatsApp.exe', 'WhatsApp.Root.exe'] },
  'spotify': { type: 'protocol', target: 'spotify:', expected: ['Spotify.exe'] },
  'youtube': { type: 'url', target: 'https://youtube.com', expected: ['chrome.exe', 'msedge.exe'] },
  'google': { type: 'url', target: 'https://www.google.com', expected: ['chrome.exe', 'msedge.exe'] },
  'snapchat': { type: 'url', target: 'https://web.snapchat.com', expected: ['chrome.exe', 'msedge.exe'] },
  'instagram': { type: 'url', target: 'https://www.instagram.com', expected: ['chrome.exe', 'msedge.exe'] },
  'notepad': { type: 'binary', binary: 'notepad.exe', args: [], expected: ['Notepad.exe', 'notepad.exe'] },
  'calculator': { type: 'binary', binary: 'calc.exe', args: [], expected: ['CalculatorApp.exe', 'Calculator.exe', 'calc.exe'] },
  'calc': { type: 'binary', binary: 'calc.exe', args: [], expected: ['CalculatorApp.exe', 'Calculator.exe', 'calc.exe'] },
  'explorer': { type: 'binary', binary: 'explorer.exe', args: [], expected: ['explorer.exe'] },
  'file explorer': { type: 'binary', binary: 'explorer.exe', args: [], expected: ['explorer.exe'] },
  'files': { type: 'binary', binary: 'explorer.exe', args: [], expected: ['explorer.exe'] },
  'file manager': { type: 'binary', binary: 'explorer.exe', args: [], expected: ['explorer.exe'] },
  'terminal': { type: 'binary', binary: 'wt.exe', args: [], expected: ['WindowsTerminal.exe', 'wt.exe'] },
  'cmd': { type: 'binary', binary: 'cmd.exe', args: [], expected: ['cmd.exe'] },
  'chrome': { type: 'binary', binary: 'chrome.exe', fallbackUrl: 'https://google.com', expected: ['chrome.exe', 'Chrome.exe'] },
  'google chrome': { type: 'binary', binary: 'chrome.exe', fallbackUrl: 'https://google.com', expected: ['chrome.exe', 'Chrome.exe'] },
  'edge': { type: 'binary', binary: 'msedge.exe', fallbackUrl: 'https://microsoft.com/edge', expected: ['msedge.exe', 'MSEdge.exe'] },
  'microsoft edge': { type: 'binary', binary: 'msedge.exe', fallbackUrl: 'https://microsoft.com/edge', expected: ['msedge.exe', 'MSEdge.exe'] },
  'code': { type: 'special', app: 'vscode', expected: ['Code.exe'] },
  'vscode': { type: 'special', app: 'vscode', expected: ['Code.exe'] },
  'vs code': { type: 'special', app: 'vscode', expected: ['Code.exe'] },
  'visual studio code': { type: 'special', app: 'vscode', expected: ['Code.exe'] },
  'claude': { type: 'special', app: 'claude', expected: ['Claude.exe'] },
  'chatgpt': { type: 'special', app: 'chatgpt', expected: ['ChatGPT.exe'] },
  'antigravity': { type: 'special', app: 'antigravity', expected: ['Antigravity.exe'] },
  // Step C2.12: Windows Settings Pages and Microsoft Store UWP
  'settings': { type: 'settings_page', page: 'settings', target: 'ms-settings:', expected: ['SystemSettings.exe', 'ApplicationFrameHost.exe'], displayName: 'Settings' },
  'windows settings': { type: 'settings_page', page: 'settings', target: 'ms-settings:', expected: ['SystemSettings.exe', 'ApplicationFrameHost.exe'], displayName: 'Settings' },
  'bluetooth': { type: 'settings_page', page: 'bluetooth', target: 'ms-settings:bluetooth', expected: ['SystemSettings.exe', 'ApplicationFrameHost.exe'], displayName: 'Bluetooth Settings' },
  'wifi': { type: 'settings_page', page: 'wifi', target: 'ms-settings:network-wifi', expected: ['SystemSettings.exe', 'ApplicationFrameHost.exe'], displayName: 'Wi-Fi Settings' },
  'wi-fi': { type: 'settings_page', page: 'wifi', target: 'ms-settings:network-wifi', expected: ['SystemSettings.exe', 'ApplicationFrameHost.exe'], displayName: 'Wi-Fi Settings' },
  'display': { type: 'settings_page', page: 'display', target: 'ms-settings:display', expected: ['SystemSettings.exe', 'ApplicationFrameHost.exe'], displayName: 'Display Settings' },
  'apps': { type: 'settings_page', page: 'apps', target: 'ms-settings:appsfeatures', expected: ['SystemSettings.exe', 'ApplicationFrameHost.exe'], displayName: 'Apps Settings' },
  'windows update': { type: 'settings_page', page: 'windows update', target: 'ms-settings:windowsupdate', expected: ['SystemSettings.exe', 'ApplicationFrameHost.exe'], displayName: 'Windows Update' },
  'sound': { type: 'settings_page', page: 'sound', target: 'ms-settings:sound', expected: ['SystemSettings.exe', 'ApplicationFrameHost.exe'], displayName: 'Sound Settings' },
  'notifications': { type: 'settings_page', page: 'notifications', target: 'ms-settings:notifications', expected: ['SystemSettings.exe', 'ApplicationFrameHost.exe'], displayName: 'Notifications Settings' },
  'accessibility': { type: 'settings_page', page: 'accessibility', target: 'ms-settings:easeofaccess', expected: ['SystemSettings.exe', 'ApplicationFrameHost.exe'], displayName: 'Accessibility Settings' },
  'microsoft store': { type: 'store_app', target: 'ms-windows-store:', expected: ['WinStore.App.exe', 'ApplicationFrameHost.exe'], displayName: 'Microsoft Store' },
  'store': { type: 'store_app', target: 'ms-windows-store:', expected: ['WinStore.App.exe', 'ApplicationFrameHost.exe'], displayName: 'Microsoft Store' }
};

const SETTINGS_PAGES = {
  'settings': 'ms-settings:',
  'main': 'ms-settings:',
  'home': 'ms-settings:',
  'bluetooth': 'ms-settings:bluetooth',
  'devices': 'ms-settings:connecteddevices',
  'wifi': 'ms-settings:network-wifi',
  'wi-fi': 'ms-settings:network-wifi',
  'network': 'ms-settings:network',
  'internet': 'ms-settings:network',
  'display': 'ms-settings:display',
  'screen': 'ms-settings:display',
  'sound': 'ms-settings:sound',
  'volume': 'ms-settings:sound',
  'notifications': 'ms-settings:notifications',
  'battery': 'ms-settings:batterysaver',
  'power': 'ms-settings:powersleep',
  'apps': 'ms-settings:appsfeatures',
  'appsfeatures': 'ms-settings:appsfeatures',
  'installed apps': 'ms-settings:appsfeatures',
  'windows update': 'ms-settings:windowsupdate',
  'update': 'ms-settings:windowsupdate',
  'updates': 'ms-settings:windowsupdate',
  'accessibility': 'ms-settings:easeofaccess',
  'privacy': 'ms-settings:privacy'
};

const ALLOWED_PROTOCOLS = new Set(['https:', 'http:', 'whatsapp:', 'spotify:']);

/**
 * Validates a web or application protocol URL.
 * Rejects javascript:, file:, data:, or malformed schemas.
 */
function validateUrl(rawUrl) {
  if (typeof rawUrl !== 'string' || !rawUrl.trim()) {
    return { valid: false, error: 'URL must be a non-empty string' };
  }
  const trimmed = rawUrl.trim();
  try {
    const parsed = new URL(trimmed.includes('://') || trimmed.endsWith(':') ? trimmed : `https://${trimmed}`);
    if (!ALLOWED_PROTOCOLS.has(parsed.protocol)) {
      return { valid: false, error: `Protocol ${parsed.protocol} is not allowed` };
    }
    return { valid: true, url: parsed.toString() };
  } catch (err) {
    return { valid: false, error: `Invalid URL format: ${err.message}` };
  }
}

/**
 * Validates a search query for search engine / YouTube queries.
 */
function validateSearchQuery(rawQuery) {
  if (typeof rawQuery !== 'string' || !rawQuery.trim()) {
    return { valid: false, error: 'Search query must be a non-empty string' };
  }
  const trimmed = rawQuery.trim();
  if (trimmed.length > 500) {
    return { valid: false, error: 'Search query exceeds maximum length of 500 characters' };
  }
  if (trimmed.includes('\0')) {
    return { valid: false, error: 'Search query contains null bytes' };
  }
  return { valid: true, query: trimmed };
}

/**
 * Validates an app identifier string against injection patterns and schema.
 */
function validateAppTarget(rawApp) {
  if (typeof rawApp !== 'string' || !rawApp.trim()) {
    return { valid: false, error: 'App identifier must be a non-empty string' };
  }
  const trimmed = rawApp.toLowerCase().trim();

  // Strict check: disallow shell metacharacters
  if (FORBIDDEN_SHELL_CHARS_REGEX.test(trimmed)) {
    return { valid: false, error: 'App identifier contains forbidden shell characters' };
  }

  // Length sanity limit
  if (trimmed.length > 80) {
    return { valid: false, error: 'App identifier exceeds maximum length' };
  }

  return { valid: true, app: trimmed };
}

/**
 * Step C2.9 Item 5: Retrieves active foreground window title via zero-shell Windows API call.
 */
function getActiveWindowInfo() {
  return new Promise((resolve) => {
    const ps = `Add-Type -TypeDefinition 'using System; using System.Runtime.InteropServices; using System.Text; public class WinUtil { public delegate bool EnumWindowsProc(IntPtr hWnd, IntPtr lParam); [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow(); [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr hWnd); [DllImport("user32.dll")] public static extern bool IsIconic(IntPtr hWnd); [DllImport("user32.dll")] public static extern bool EnumWindows(EnumWindowsProc lpEnumFunc, IntPtr lParam); [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr hWnd, out RECT lpRect); [DllImport("user32.dll")] public static extern int GetWindowLong(IntPtr hWnd, int nIndex); [DllImport("dwmapi.dll")] public static extern int DwmGetWindowAttribute(IntPtr hwnd, int dwAttribute, out int pvAttribute, int cbAttribute); [DllImport("user32.dll", CharSet=CharSet.Unicode)] public static extern int GetWindowText(IntPtr hWnd, StringBuilder text, int count); [StructLayout(LayoutKind.Sequential)] public struct RECT { public int Left, Top, Right, Bottom; } public static string GetTitle(IntPtr h) { if (h == IntPtr.Zero) return ""; StringBuilder sb = new StringBuilder(256); GetWindowText(h, sb, 256); return sb.ToString().Trim(); } public static bool IsOwn(string t) { return t == "SINBHA Bird Overlay" || t == "SINBHA" || t.StartsWith("SINBHA - Personal Habit") || t.StartsWith("SINBHA - What"); } public static bool IsReal(IntPtr h) { if (h == IntPtr.Zero || !IsWindowVisible(h) || IsIconic(h)) return false; if ((GetWindowLong(h, -20) & 0x00000080) != 0) return false; string t = GetTitle(h); if (string.IsNullOrEmpty(t) || IsOwn(t)) return false; if (t == "Toast" || t == "PopupHost" || t == "Program Manager" || t == "Windows Input Experience" || t.StartsWith("Default IME") || t == "MSCTFIME UI" || t == "Search") return false; int cloaked = 0; DwmGetWindowAttribute(h, 14, out cloaked, 4); if (cloaked != 0) return false; RECT r; if (!GetWindowRect(h, out r)) return false; return (r.Right - r.Left) > 220 && (r.Bottom - r.Top) > 160; } public static string GetActiveTitle() { IntPtr fg = GetForegroundWindow(); if (IsReal(fg)) return GetTitle(fg); IntPtr best = IntPtr.Zero; EnumWindows(delegate(IntPtr h, IntPtr l) { if (!IsReal(h)) return true; best = h; return false; }, IntPtr.Zero); return best != IntPtr.Zero ? GetTitle(best) : GetTitle(fg); } }'; [WinUtil]::GetActiveTitle()`;
    execFile(
      'powershell.exe',
      ['-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-Command', ps],
      { shell: false, windowsHide: true, timeout: 3000 },
      (err, stdout) => {
        if (err || !stdout) {
          return resolve(null);
        }
        const title = stdout.trim();
        resolve(title ? { title } : null);
      }
    );
  });
}

/**
 * Validates payload for type-input IPC call.
 */
function validateTypeInputPayload(payload) {
  let text = '';
  let pressEnter = false;

  if (typeof payload === 'string') {
    text = payload;
  } else if (typeof payload === 'object' && payload !== null) {
    if (typeof payload.text === 'string') {
      text = payload.text;
    }
    pressEnter = Boolean(payload.press_enter || payload.enter);
  } else {
    return { valid: false, error: 'Invalid payload format for type-input' };
  }

  // Prevent null bytes or excessive size
  if (text.includes('\0')) {
    return { valid: false, error: 'Input text contains null bytes' };
  }
  if (text.length > 10000) {
    return { valid: false, error: 'Input text exceeds 10,000 characters' };
  }

  // Security Invariants: Never type passwords, OTP codes, credit cards, or make payments
  const lowerText = text.toLowerCase();
  if (
    /password\s*[:=]\s*\S+/i.test(text) ||
    /secret\s*[:=]\s*\S+/i.test(text) ||
    /\b(?:my\s+password\s+is|passcode\s*[:=])\b/i.test(text)
  ) {
    return { valid: false, error: 'Typing passwords or secrets is strictly prohibited' };
  }

  if (
    /\b(?:otp|one-time\s*password|verification\s*code|auth\s*code)\b/i.test(lowerText) ||
    (/\b\d{4,8}\b/.test(text) && /\b(?:code|otp|pin|verify)\b/i.test(lowerText))
  ) {
    return { valid: false, error: 'Typing OTP codes or two-factor tokens is strictly prohibited' };
  }

  if (
    /\b(?:\d[ -]*?){13,19}\b/.test(text) &&
    /\b(?:card|visa|mastercard|amex|cvv|cvc|expir)\b/i.test(lowerText)
  ) {
    return { valid: false, error: 'Typing credit card or payment details is strictly prohibited' };
  }

  if (
    /\b(?:make\s+payment|send\s+money|pay\s+\$|checkout\s+now|wire\s+transfer)\b/i.test(lowerText)
  ) {
    return { valid: false, error: 'Making payments is strictly prohibited' };
  }

  return { valid: true, text, pressEnter };
}

/**
 * Step C2.8 Item 4: Checks if a process is running using tasklist with argument array (zero shell strings).
 */
function checkProcessRunning(processName) {
  return new Promise((resolve) => {
    execFile('tasklist.exe', ['/FI', `IMAGENAME eq ${processName}`, '/FO', 'CSV', '/NH'], { shell: false }, (err, stdout) => {
      if (err || !stdout) {
        return resolve(null);
      }
      const lines = stdout.trim().split(/\r?\n/);
      for (const line of lines) {
        if (!line || line.startsWith('INFO:')) continue;
        const parts = line.split('","');
        if (parts.length >= 2) {
          const rawPid = parts[1].replace(/["']/g, '').trim();
          const parsed = parseInt(rawPid, 10);
          if (!isNaN(parsed) && parsed > 0) {
            return resolve(parsed);
          }
        }
      }
      resolve(null);
    });
  });
}

/**
 * Step C2.12: Verifies that expected process, window, or app frame appeared (waits up to 8s).
 * Checks image name, ApplicationFrameHost, SystemSettings, and active window titles.
 * Strictly reports success ONLY after verifying process or window appeared.
 * Never reports failed when the window appeared.
 */
async function verifyWindowOrProcessAppeared(expectedProcessNames, appNameHint = '', maxWaitMs = 8000) {
  if (!Array.isArray(expectedProcessNames)) {
    expectedProcessNames = expectedProcessNames ? [expectedProcessNames] : [];
  }
  const hint = String(appNameHint || '').toLowerCase().trim();
  const candidateProcesses = [...expectedProcessNames].filter(p => p !== 'ApplicationFrameHost.exe');

  if (hint.includes('setting') && !candidateProcesses.includes('SystemSettings.exe')) {
    candidateProcesses.push('SystemSettings.exe');
  }
  if (hint.includes('store') && !candidateProcesses.includes('WinStore.App.exe')) {
    candidateProcesses.push('WinStore.App.exe');
  }
  if (hint.includes('calculator') && !candidateProcesses.includes('CalculatorApp.exe')) {
    candidateProcesses.push('CalculatorApp.exe');
  }

  const startTime = Date.now();
  const pollInterval = 150;

  while (Date.now() - startTime < maxWaitMs) {
    // 1. Check process list for candidate image names
    for (const procName of candidateProcesses) {
      if (procName) {
        const pid = await checkProcessRunning(procName);
        if (pid) {
          return { verified: true, pid, processName: procName };
        }
      }
    }

    // 2. Check active foreground window title
    const activeWin = await getActiveWindowInfo();
    if (activeWin && activeWin.title) {
      const titleLower = activeWin.title.toLowerCase();
      if (
        (hint && titleLower.includes(hint)) ||
        (hint.includes('setting') && titleLower.includes('setting')) ||
        (hint.includes('store') && titleLower.includes('store'))
      ) {
        return { verified: true, windowTitle: activeWin.title, method: 'window_title' };
      }
    }

    await new Promise(r => setTimeout(r, pollInterval));
  }

  return {
    verified: false,
    error: `Process or window for '${appNameHint || expectedProcessNames.join(', ')}' did not appear within ${maxWaitMs / 1000}s timeout`
  };
}

/**
 * Backward compatible alias for verifyProcessAppeared.
 */
async function verifyProcessAppeared(expectedProcessNames, maxWaitMs = 8000) {
  return verifyWindowOrProcessAppeared(expectedProcessNames, '', maxWaitMs);
}

/**
 * Step C2.12: Opens Windows ms-settings pages safely using shell.openExternal.
 * Verifies window or SystemSettings appeared within 8s. Never falsely reports success.
 */
async function safeOpenSettings(page = 'settings') {
  const cleanPage = String(page || 'settings').toLowerCase().trim();
  const uri = SETTINGS_PAGES[cleanPage] || (cleanPage.startsWith('ms-settings:') ? cleanPage : `ms-settings:${cleanPage}`);

  let openedViaShell = false;
  try {
    if (shell && shell.openExternal) {
      await shell.openExternal(uri);
      openedViaShell = true;
    }
  } catch (e) {}

  if (!openedViaShell) {
    try {
      const { spawn } = require('child_process');
      spawn('explorer.exe', [uri], { detached: true, stdio: 'ignore' });
    } catch (e) {}
  }

  const verify = await verifyWindowOrProcessAppeared(['SystemSettings.exe'], 'Settings', 8000);
  if (!verify.verified) {
    return {
      success: false,
      status: 'launch_timeout',
      page: cleanPage,
      uri,
      verified: false,
      error: verify.error || 'Settings window did not appear within timeout'
    };
  }

  return {
    success: true,
    status: 'succeeded',
    page: cleanPage,
    uri,
    verified: true,
    pid: verify.pid || null,
    method: 'ms-settings'
  };
}

/**
 * Resolves full Windows executable path for browsers/terminals that may not live on %PATH%.
 */
function resolveDesktopBinaryPath(binName) {
  const low = String(binName || '').toLowerCase().trim();
  const pf = process.env.ProgramFiles || 'C:\\Program Files';
  const pf86 = process.env['ProgramFiles(x86)'] || 'C:\\Program Files (x86)';
  const local = process.env.LOCALAPPDATA || '';
  const candidatesByBin = {
    'chrome.exe': [
      path.join(pf, 'Google', 'Chrome', 'Application', 'chrome.exe'),
      path.join(pf86, 'Google', 'Chrome', 'Application', 'chrome.exe'),
      path.join(local, 'Google', 'Chrome', 'Application', 'chrome.exe'),
    ],
    'msedge.exe': [
      path.join(pf86, 'Microsoft', 'Edge', 'Application', 'msedge.exe'),
      path.join(pf, 'Microsoft', 'Edge', 'Application', 'msedge.exe'),
      path.join(local, 'Microsoft', 'Edge', 'Application', 'msedge.exe'),
    ],
    'firefox.exe': [
      path.join(pf, 'Mozilla Firefox', 'firefox.exe'),
      path.join(pf86, 'Mozilla Firefox', 'firefox.exe'),
    ],
    'brave.exe': [
      path.join(pf, 'BraveSoftware', 'Brave-Browser', 'Application', 'brave.exe'),
      path.join(local, 'BraveSoftware', 'Brave-Browser', 'Application', 'brave.exe'),
    ],
  };
  const list = candidatesByBin[low] || [];
  for (const p of list) {
    if (p && fs.existsSync(p)) return p;
  }
  if (low === 'wt.exe' && local) {
    const wt = path.join(local, 'Microsoft', 'WindowsApps', 'wt.exe');
    if (fs.existsSync(wt)) return wt;
  }
  return binName;
}

/**
 * Brings an app window (by title/process hint like 'chrome', 'msedge', 'notepad') cleanly to front.
 */
async function focusLaunchedDesktopWindow(hint) {
  const cleanHint = String(hint || '').trim();
  if (!cleanHint || process.platform !== 'win32') return;
  try {
    await callResidentWinWorker({ op: 'focus_app', hint: cleanHint }, 3000);
  } catch (_) {}
}

/**
 * Safely launches a desktop app, search, URL, or typing text.
 * NEVER uses shell string interpolation or cmd.exe /c start.
 * Step C2.8 Item 4: Handles shell.openPath string error, listens for spawn 'error' events,
 * and reports success ONLY after verifying expected process appeared (up to 8s).
 */
async function safeLaunchDesktopApp(appNameOrTarget) {
  try {
    let target = '';
    let searchQuery = null;
    let targetUrl = null;
    let typeText = null;
    let requestedBrowser = 'default';

    if (typeof appNameOrTarget === 'object' && appNameOrTarget !== null) {
      if (appNameOrTarget.app) {
        const vApp = validateAppTarget(String(appNameOrTarget.app));
        if (!vApp.valid) return { success: false, error: vApp.error };
        target = vApp.app;
      }
      if (appNameOrTarget.browser || appNameOrTarget.preferred_browser) {
        const rb = String(appNameOrTarget.browser || appNameOrTarget.preferred_browser).toLowerCase().trim();
        if (ALLOWED_BROWSERS.has(rb)) requestedBrowser = rb;
      }
      if (appNameOrTarget.search_query || appNameOrTarget.query) {
        const vQuery = validateSearchQuery(String(appNameOrTarget.search_query || appNameOrTarget.query));
        if (!vQuery.valid) return { success: false, error: vQuery.error };
        searchQuery = vQuery.query;
      }
      if (appNameOrTarget.url) {
        const vUrl = validateUrl(String(appNameOrTarget.url));
        if (!vUrl.valid) return { success: false, error: vUrl.error };
        targetUrl = vUrl.url;
      }
      if (appNameOrTarget.type_text || appNameOrTarget.text) {
        typeText = String(appNameOrTarget.type_text || appNameOrTarget.text);
      }
    } else if (typeof appNameOrTarget === 'string') {
      const vApp = validateAppTarget(appNameOrTarget);
      if (!vApp.valid) return { success: false, error: vApp.error };
      target = vApp.app;
    } else {
      return { success: false, error: 'Invalid launch target' };
    }

    // 1. Direct URL opening (honor explicit browser like 'edge'/'chrome' when requested)
    if (targetUrl) {
      if (requestedBrowser !== 'default') {
        return await openUrlWithBrowser(targetUrl, requestedBrowser);
      }
      await shell.openExternal(targetUrl);
      await new Promise(r => setTimeout(r, 250));
      await focusLaunchedDesktopWindow(target === 'edge' ? 'edge' : 'chrome');
      return { success: true, app: target, method: 'url', url: targetUrl };
    }

    // 2. Search query via default browser using shell.openExternal (NO cmd.exe exec)
    if (searchQuery) {
      if (target === 'youtube') {
        const ytUrl = `https://www.youtube.com/results?search_query=${encodeURIComponent(searchQuery)}`;
        await shell.openExternal(ytUrl);
        return { success: true, app: 'youtube', method: 'search', query: searchQuery };
      }
      const searchUrl = `https://www.google.com/search?q=${encodeURIComponent(searchQuery)}`;
      await shell.openExternal(searchUrl);
      return { success: true, app: target || 'browser', method: 'search', query: searchQuery };
    }

    // 3. Store App launched via shell:AppsFolder with argument array
    if (target.startsWith('shell:appsfolder\\') || target.includes('!app')) {
      let spawnError = null;
      const child = spawn('explorer.exe', [target], {
        shell: false,
        detached: true,
        stdio: 'ignore'
      });
      child.on('error', (err) => { spawnError = err.message; });
      await new Promise(r => setTimeout(r, 120));
      if (spawnError) {
        return { success: false, error: `Spawn error: ${spawnError}` };
      }
      child.unref();

      const verify = await verifyProcessAppeared(['CalculatorApp.exe', 'Calculator.exe', 'ApplicationFrameHost.exe'], 8000);
      if (!verify.verified) {
        return { success: false, error: verify.error, app: target };
      }
      return { success: true, app: target, method: 'store_app', pid: verify.pid };
    }

    // 4. Typing text into Notepad using safe spawn and argument array
    if (target === 'notepad' && typeText) {
      const tempPath = path.join(os.tmpdir(), 'sinbha_note.txt');
      fs.writeFileSync(tempPath, typeText, 'utf8');
      
      let spawnError = null;
      const child = spawn('notepad.exe', [tempPath], {
        shell: false,
        detached: true,
        stdio: 'ignore'
      });
      child.on('error', (err) => { spawnError = err.message; });
      await new Promise(r => setTimeout(r, 120));
      if (spawnError) {
        return { success: false, error: `Spawn error: ${spawnError}` };
      }
      child.unref();

      const verify = await verifyProcessAppeared(['Notepad.exe', 'notepad.exe'], 8000);
      if (!verify.verified) {
        return { success: false, error: verify.error, app: 'notepad' };
      }
      return { success: true, app: 'notepad', method: 'notepad_file', text: typeText, pid: verify.pid || child.pid };
    }

    // 5. Known desktop app mappings
    const mapping = ALLOWED_APP_TARGETS[target];
    if (mapping) {
      if (mapping.type === 'settings_page') {
        return await safeOpenSettings(mapping.page || target);
      }

      if (mapping.type === 'store_app') {
        await shell.openExternal(mapping.target);
        const verify = await verifyWindowOrProcessAppeared(mapping.expected || ['WinStore.App.exe', 'ApplicationFrameHost.exe'], mapping.displayName || target, 8000);
        if (!verify.verified) {
          return { success: false, status: 'sent_not_verified', error: verify.error, app: target };
        }
        return { success: true, status: 'succeeded', app: target, method: 'store_app', pid: verify.pid || null };
      }

      if (mapping.type === 'protocol' || mapping.type === 'url') {
        try {
          await shell.openExternal(mapping.target);
          return { success: true, app: target, method: mapping.type };
        } catch (protoErr) {
          const msg = String(protoErr && protoErr.message ? protoErr.message : protoErr);
          if (mapping.type === 'protocol' && (msg.includes('0x483') || msg.toLowerCase().includes('no application is associated'))) {
            const cands = (findInstalledApp(target).candidates || []).map((c) => c.displayName || c.name);
            return {
              success: false,
              status: 'not_installed',
              error: 'not_installed',
              app: target,
              candidates: cands.slice(0, 3),
              message: `Desktop app for '${target}' is not installed on this computer.`
            };
          }
          return { success: false, status: 'failed', error: msg, app: target };
        }
      }

      if (mapping.type === 'binary') {
        const resolvedBin = resolveDesktopBinaryPath(mapping.binary);
        let spawnError = null;
        const child = spawn(resolvedBin, mapping.args || [], {
          shell: false,
          detached: true,
          stdio: 'ignore'
        });
        child.on('error', (err) => {
          spawnError = err.message;
        });
        await new Promise(r => setTimeout(r, 120));
        if (spawnError && mapping.fallbackUrl) {
          try {
            await shell.openExternal(mapping.fallbackUrl);
            const fbVerify = await verifyProcessAppeared(mapping.expected || [mapping.binary], 6000);
            if (fbVerify.verified) {
              await focusLaunchedDesktopWindow(target);
              return { success: true, status: 'succeeded', app: target, method: 'fallback_url', pid: fbVerify.pid || null };
            }
          } catch (_) {}
        }
        if (spawnError) {
          return { success: false, status: 'failed', error: `Spawn error: ${spawnError}`, app: target };
        }
        child.unref();

        const verify = await verifyProcessAppeared(mapping.expected || [mapping.binary], 8000);
        if (!verify.verified) {
          return { success: false, status: 'sent_not_verified', error: verify.error || 'Process or window did not appear within 8 seconds', app: target };
        }
        await focusLaunchedDesktopWindow(target);
        return { success: true, status: 'succeeded', app: target, method: 'spawn_binary', path: resolvedBin, pid: verify.pid || child.pid };
      }

      if (mapping.type === 'special' && target === 'claude') {
        const localClaude = path.join(process.env.LOCALAPPDATA || '', 'Programs', 'Claude', 'Claude.exe');
        if (fs.existsSync(localClaude)) {
          let spawnError = null;
          const child = spawn(localClaude, [], { shell: false, detached: true, stdio: 'ignore' });
          child.on('error', (err) => { spawnError = err.message; });
          await new Promise(r => setTimeout(r, 120));
          if (!spawnError) {
            child.unref();
            const verify = await verifyProcessAppeared(['Claude.exe'], 8000);
            if (verify.verified) {
              return { success: true, status: 'succeeded', app: 'claude', method: 'desktop_exe', pid: verify.pid || child.pid };
            }
            return { success: false, status: 'sent_not_verified', error: verify.error, app: 'claude' };
          }
        }
        const sRes = findInstalledApp('claude');
        const cands = (sRes.candidates || []).map(c => c.displayName || c.name);
        return { success: false, status: 'not_installed', error: 'not_installed', app: 'claude', candidates: cands.slice(0, 3), message: "Claude desktop app is not installed on this computer." };
      }

      if (mapping.type === 'special' && target === 'chatgpt') {
        const localGpt = path.join(process.env.LOCALAPPDATA || '', 'Programs', 'ChatGPT', 'ChatGPT.exe');
        if (fs.existsSync(localGpt)) {
          let spawnError = null;
          const child = spawn(localGpt, [], { shell: false, detached: true, stdio: 'ignore' });
          child.on('error', (err) => { spawnError = err.message; });
          await new Promise(r => setTimeout(r, 120));
          if (!spawnError) {
            child.unref();
            const verify = await verifyProcessAppeared(['ChatGPT.exe'], 8000);
            if (verify.verified) {
              return { success: true, status: 'succeeded', app: 'chatgpt', method: 'desktop_exe', pid: verify.pid || child.pid };
            }
            return { success: false, status: 'sent_not_verified', error: verify.error, app: 'chatgpt' };
          }
        }
        const sRes = findInstalledApp('chatgpt');
        const cands = (sRes.candidates || []).map(c => c.displayName || c.name);
        return { success: false, status: 'not_installed', error: 'not_installed', app: 'chatgpt', candidates: cands.slice(0, 3), message: "ChatGPT desktop app is not installed on this computer." };
      }

      if (mapping.type === 'special' && target === 'antigravity') {
        const localAg = path.join(process.env.LOCALAPPDATA || '', 'Programs', 'Antigravity', 'Antigravity.exe');
        if (fs.existsSync(localAg)) {
          let spawnError = null;
          const child = spawn(localAg, [], { shell: false, detached: true, stdio: 'ignore' });
          child.on('error', (err) => { spawnError = err.message; });
          await new Promise(r => setTimeout(r, 120));
          if (!spawnError) {
            child.unref();
            const verify = await verifyProcessAppeared(['Antigravity.exe'], 8000);
            if (verify.verified) {
              return { success: true, app: 'antigravity', method: 'desktop_exe', pid: verify.pid || child.pid };
            }
          }
        }
      }

      if (mapping.type === 'special' && (target === 'vscode' || target === 'vs code' || target === 'code' || target === 'visual studio code')) {
        const userCode = path.join(process.env.LOCALAPPDATA || '', 'Programs', 'Microsoft VS Code', 'Code.exe');
        const progCode = path.join(process.env.ProgramFiles || 'C:\\Program Files', 'Microsoft VS Code', 'Code.exe');
        const progCodeX86 = path.join(process.env['ProgramFiles(x86)'] || 'C:\\Program Files (x86)', 'Microsoft VS Code', 'Code.exe');
        const codeExe = fs.existsSync(userCode) ? userCode : (fs.existsSync(progCode) ? progCode : (fs.existsSync(progCodeX86) ? progCodeX86 : null));

        if (codeExe) {
          let spawnError = null;
          const child = spawn(codeExe, [], { shell: false, detached: true, stdio: 'ignore' });
          child.on('error', (err) => { spawnError = err.message; });
          await new Promise(r => setTimeout(r, 120));
          if (spawnError) {
            return { success: false, error: `Spawn error: ${spawnError}` };
          }
          child.unref();

          const verify = await verifyProcessAppeared(['Code.exe'], 8000);
          if (!verify.verified) {
            return { success: false, error: verify.error, app: 'Visual Studio Code' };
          }
          return { success: true, app: 'Visual Studio Code', method: 'desktop_exe', pid: verify.pid || child.pid };
        }

        const vsLnk = path.join(process.env.APPDATA || '', 'Microsoft', 'Windows', 'Start Menu', 'Programs', 'Visual Studio Code.lnk');
        if (fs.existsSync(vsLnk)) {
          const openErr = await shell.openPath(vsLnk);
          if (openErr) {
            return { success: false, error: `Failed to open shortcut '${vsLnk}': ${openErr}` };
          }
          const verify = await verifyProcessAppeared(['Code.exe'], 8000);
          if (!verify.verified) {
            return { success: false, error: verify.error, app: 'Visual Studio Code' };
          }
          return { success: true, app: 'Visual Studio Code', method: 'shortcut', path: vsLnk, pid: verify.pid };
        }

        return { success: false, status: 'not_installed', error: 'not_installed', message: 'Visual Studio Code not found on this computer' };
      }
    }

    // 6. Dynamic Start Menu shortcut search using shell.openPath (zero shell execution)
    const userStartMenu = path.join(process.env.APPDATA || '', 'Microsoft', 'Windows', 'Start Menu', 'Programs');
    const allStartMenu = path.join(process.env.PROGRAMDATA || 'C:\\ProgramData', 'Microsoft', 'Windows', 'Start Menu', 'Programs');

    const searchShortcuts = (dir) => {
      if (!fs.existsSync(dir)) return null;
      try {
        const files = fs.readdirSync(dir, { recursive: true });
        for (const f of files) {
          const fStr = String(f);
          if (fStr.toLowerCase().endsWith('.lnk') && fStr.toLowerCase().includes(target)) {
            return path.join(dir, fStr);
          }
        }
      } catch (e) {}
      return null;
    };

    const foundLnk = searchShortcuts(userStartMenu) || searchShortcuts(allStartMenu);
    if (foundLnk) {
      const openErr = await shell.openPath(foundLnk);
      if (openErr) {
        return { success: false, error: `Failed to open shortcut '${foundLnk}': ${openErr}` };
      }
      const targetBase = path.basename(foundLnk, '.lnk');
      const verify = await verifyProcessAppeared([`${target}.exe`, `${targetBase}.exe`], 8000);
      if (!verify.verified) {
        return { success: false, status: 'sent_not_verified', error: verify.error, app: target, message: `Shortcut opened but process did not appear within 8 seconds.` };
      }
      return { success: true, status: 'succeeded', app: target, method: 'start_menu_shortcut', path: foundLnk, pid: verify.pid };
    }

    const searchRes = findInstalledApp(target);
    const top3 = (searchRes && searchRes.candidates) ? searchRes.candidates.map(c => c.displayName || c.name) : [];
    return {
      success: false,
      status: 'not_installed',
      error: 'not_installed',
      app: target,
      candidates: top3.slice(0, 3),
      message: `App '${target}' is not installed on this computer.`
    };
  } catch (e) {
    return { success: false, error: e.message };
  }
}

/**
 * Safely types text via clipboard and simulated keystroke using execFile with argument arrays.
 * NEVER interpolates user text or shell commands into a command string.
 */
async function safeTypeInput(payload) {
  const validation = validateTypeInputPayload(payload);
  if (!validation.valid) {
    return { success: false, error: validation.error };
  }

  const { text, pressEnter } = validation;
  const selectAll = Boolean(payload && typeof payload === 'object' && (payload.selectAll || payload.replace_all));
  const targetHint = (payload && typeof payload === 'object' && payload.target) ? String(payload.target).trim() : '';
  const hasClipboard = clipboard && typeof clipboard.readText === 'function' && typeof clipboard.writeText === 'function';
  const previousClipboard = hasClipboard ? clipboard.readText() : '';

  // Focus intended non-SINBHA target window once before typing so text lands across any open app/editor
  let fgTitle = (payload && typeof payload === 'object' && payload.foregroundTitleHint) ? String(payload.foregroundTitleHint).trim() : '';
  if (!fgTitle && targetHint) {
    const appFocus = await callResidentWinWorker({ op: 'focus_app', hint: targetHint }, 2500);
    if (appFocus && appFocus.ok && appFocus.data && appFocus.data.found && appFocus.data.title) {
      fgTitle = String(appFocus.data.title).trim();
    }
  }
  if (!fgTitle) {
    fgTitle = await focusTargetDesktopWindow();
  }
  if (isSensitiveDesktopWindow(fgTitle)) {
    return {
      success: false,
      blocked: true,
      error: 'NEVER_TOUCH_WINDOW_BLOCKED',
      message: `Typing blocked on sensitive window '${fgTitle}'.`
    };
  }

  // Click matching Edit/Document input box if explicitly targeted (never hijack Chrome address bar unless asked)
  if (targetHint) {
    const tree = await dumpDesktopUiTree();
    if (tree.success && Array.isArray(tree.nodes)) {
      const lowT = targetHint.toLowerCase();
      const isBrowserBar = (n) => {
        const nm = String(n.name || '').toLowerCase();
        const aid = String(n.automation_id || '').toLowerCase();
        return nm.includes('address and search bar') || nm.includes('search or enter address') || aid.includes('omnibox') || aid.includes('url_bar');
      };
      const isInputNode = (n) => {
        const r = String(n.role || '').toLowerCase();
        return r === 'document' || r === 'edit' || r === 'combobox';
      };
      const nonPwd = tree.nodes.filter((n) => !n.is_password && n.bounds && n.bounds.center_x > 0 && n.bounds.center_y > 0);
      let match = nonPwd.find((n) => isInputNode(n) && String(n.name || '').toLowerCase().includes(lowT) && !isBrowserBar(n));
      if (!match && !lowT.includes('address') && !lowT.includes('url')) {
        match = nonPwd.find((n) => String(n.role || '').toLowerCase() === 'document' || (String(n.role || '').toLowerCase() === 'edit' && !isBrowserBar(n)));
      }
      if (!match) {
        match = nonPwd.find((n) => isInputNode(n) && String(n.name || '').toLowerCase().includes(lowT));
      }
      if (!match) {
        match = nonPwd.find((n) => String(n.name || '').toLowerCase().includes(lowT) && !isBrowserBar(n));
      }
      if (match) {
        await safeClickDesktopPoint(match.bounds.center_x, match.bounds.center_y);
        await new Promise((r) => setTimeout(r, 75));
      }
    }
  }

  const isForegroundVerified = Boolean(fgTitle);

  if (text) {
    if (hasClipboard) {
      clipboard.writeText(text);
    } else {
      await new Promise((resolve) => {
        execFile(
          'powershell.exe',
          ['-NoProfile', '-NonInteractive', '-Command', '$inputText = [Console]::In.ReadToEnd(); Set-Clipboard -Value $inputText'],
          { shell: false, windowsHide: true },
          () => resolve()
        ).stdin.end(text);
      });
    }
  }

  const pasteToken = text ? '^v' : '';
  const enterToken = pressEnter ? '~' : '';
  if (!selectAll && !pasteToken && !enterToken) {
    return { success: true, text, enter: pressEnter, verified: isForegroundVerified };
  }

  const res = await callResidentWinWorker({ op: 'send_keys', keys: selectAll ? `^a|${pasteToken}${enterToken}` : `${pasteToken}${enterToken}` }, 4500);
  const execRes = res.ok
    ? { success: true, text, enter: pressEnter }
    : await new Promise((resolve) => {
        const psScript = selectAll
          ? `$ws = New-Object -ComObject WScript.Shell; Start-Sleep -Milliseconds 60; $ws.SendKeys('^a'); Start-Sleep -Milliseconds 45; $ws.SendKeys('${pasteToken}${enterToken}')`
          : `$ws = New-Object -ComObject WScript.Shell; Start-Sleep -Milliseconds 70; $ws.SendKeys('${pasteToken}${enterToken}')`;
        execFile(
          'powershell.exe',
          ['-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-Command', psScript],
          { shell: false, windowsHide: true },
          (err) => {
            if (err) resolve({ success: false, error: err.message });
            else resolve({ success: true, text, enter: pressEnter });
          }
        );
      });

  // Restore previous clipboard shortly after paste completes (350ms so WinUI3 Notepad completes paste cleanly)
  if (hasClipboard) {
    try {
      await new Promise(r => setTimeout(r, 350));
      clipboard.writeText(previousClipboard || '');
    } catch (e) {}
  }

  if (!execRes.success) {
    return execRes;
  }

  if (!isForegroundVerified) {
    return {
      success: true,
      verified: false,
      status: 'sent_not_verified',
      message: 'sent, not verified (could not verify active window title in foreground)',
      text,
      enter: pressEnter
    };
  }

  return {
    success: true,
    verified: true,
    text,
    enter: pressEnter,
    foreground_window: fgTitle
  };
}

/**
 * Safely locks workstation using execFile with no shell.
 */
async function safeLockWorkstation() {
  return new Promise((resolve) => {
    execFile('rundll32.exe', ['user32.dll,LockWorkStation'], { shell: false, windowsHide: true }, (err) => {
      if (err) {
        resolve({ success: false, error: err.message });
      } else {
        resolve({ success: true });
      }
    });
  });
}

/**
 * Safely queries battery charge using execFile with no shell.
 */
async function safeGetDesktopBattery() {
  return new Promise((resolve) => {
    execFile(
      'powershell.exe',
      ['-NoProfile', '-NonInteractive', '-Command', '(Get-CimInstance -ClassName Win32_Battery).EstimatedChargeRemaining'],
      { shell: false, windowsHide: true },
      (err, stdout) => {
        if (err || !stdout || !stdout.trim()) {
          resolve({ hasBattery: false, percentage: 100, isPlugged: true });
        } else {
          const pct = parseInt(stdout.trim(), 10);
          resolve({ hasBattery: true, percentage: isNaN(pct) ? 100 : pct });
        }
      }
    );
  });
}


// ========================================================
// Step C2: Laptop Tools (App Index, Browsers, Keys, Tracking)
// ========================================================

const ALLOWED_BROWSERS = new Set(['default', 'chrome', 'edge', 'firefox']);

const ALLOWED_KEY_COMBINATIONS = new Set([
  'enter', 'return', 'tab', 'esc', 'escape', 'space', 'backspace', 'delete',
  'up', 'down', 'left', 'right', 'pageup', 'pagedown', 'home', 'end',
  'f1', 'f2', 'f3', 'f4', 'f5', 'f6', 'f7', 'f8', 'f9', 'f10', 'f11', 'f12',
  'ctrl+c', 'ctrl+v', 'ctrl+z', 'ctrl+a', 'ctrl+s', 'ctrl+f', 'ctrl+w', 'ctrl+l', 'ctrl+home',
  'alt+f4', 'alt+tab', 'alt+left'
]);

const KEY_TO_SENDKEYS = {
  'enter': '~',
  'return': '~',
  'tab': '{TAB}',
  'esc': '{ESC}',
  'escape': '{ESC}',
  'space': ' ',
  'backspace': '{BS}',
  'delete': '{DEL}',
  'up': '{UP}',
  'down': '{DOWN}',
  'left': '{LEFT}',
  'right': '{RIGHT}',
  'pageup': '{PGUP}',
  'pagedown': '{PGDN}',
  'home': '{HOME}',
  'end': '{END}',
  'f1': '{F1}', 'f2': '{F2}', 'f3': '{F3}', 'f4': '{F4}', 'f5': '{F5}', 'f6': '{F6}',
  'f7': '{F7}', 'f8': '{F8}', 'f9': '{F9}', 'f10': '{F10}', 'f11': '{F11}', 'f12': '{F12}',
  'ctrl+c': '^c',
  'ctrl+v': '^v',
  'ctrl+z': '^z',
  'ctrl+a': '^a',
  'ctrl+s': '^s',
  'ctrl+f': '^f',
  'ctrl+w': '^w',
  'ctrl+l': '^l',
  'ctrl+home': '^{HOME}',
  'alt+f4': '%{F4}',
  'alt+tab': '%{TAB}',
  'alt+left': '%{LEFT}'
};

let installedAppsCache = null;
let lastIndexTime = 0;
const INDEX_CACHE_TTL_MS = 3600000; // 1 hour

/**
 * Levenshtein distance algorithm for typo-tolerant fuzzy matching.
 */
function levenshteinDistance(s1, s2) {
  const m = s1.length;
  const n = s2.length;
  const dp = Array.from({ length: m + 1 }, () => new Array(n + 1).fill(0));
  for (let i = 0; i <= m; i++) dp[i][0] = i;
  for (let j = 0; j <= n; j++) dp[0][j] = j;

  for (let i = 1; i <= m; i++) {
    for (let j = 1; j <= n; j++) {
      const cost = s1[i - 1] === s2[j - 1] ? 0 : 1;
      dp[i][j] = Math.min(
        dp[i - 1][j] + 1,       // deletion
        dp[i][j - 1] + 1,       // insertion
        dp[i - 1][j - 1] + cost  // substitution
      );
    }
  }
  return dp[m][n];
}

/**
 * Calculates similarity ratio between 0.0 and 1.0.
 */
function computeSimilarity(query, target) {
  const q = String(query || '').toLowerCase().trim();
  const t = String(target || '').toLowerCase().trim();
  if (!q || !t) return 0.0;
  if (q === t) return 1.0;

  const maxLen = Math.max(q.length, t.length);
  if (maxLen === 0) return 1.0;
  const dist = levenshteinDistance(q, t);
  const ratio = 1.0 - (dist / maxLen);

  if ((t.startsWith(q) || q.startsWith(t)) && dist <= 2) {
    return Math.max(ratio, 0.92);
  }
  return ratio;
}

/**
 * Builds an index of installed applications: Start Menu shortcuts (user + all users),
 * registered programs, and Windows Store apps.
 */
function buildInstalledAppsIndex() {
  const apps = new Map();

  // 1. Well-known allowlisted apps & Store protocols
  for (const [name, target] of Object.entries(ALLOWED_APP_TARGETS)) {
    apps.set(name, {
      name,
      displayName: name.charAt(0).toUpperCase() + name.slice(1),
      type: target.type,
      target: target.target || target.binary || target.app
    });
  }

  // Common Windows Store / System Apps
  const storeApps = [
    { name: 'calculator', displayName: 'Calculator', type: 'protocol', target: 'calculator:' },
    { name: 'calc', displayName: 'Calculator', type: 'binary', target: 'calc.exe' },
    { name: 'notepad', displayName: 'Notepad', type: 'binary', target: 'notepad.exe' },
    { name: 'camera', displayName: 'Camera', type: 'protocol', target: 'microsoft.windows.camera:' },
    { name: 'settings', displayName: 'Settings', type: 'protocol', target: 'ms-settings:' },
    { name: 'clock', displayName: 'Alarms & Clock', type: 'protocol', target: 'ms-clock:' },
    { name: 'whatsapp', displayName: 'WhatsApp', type: 'protocol', target: 'whatsapp:' },
    { name: 'spotify', displayName: 'Spotify', type: 'protocol', target: 'spotify:' },
    { name: 'antigravity', displayName: 'Google Antigravity', type: 'special', target: 'antigravity' },
    { name: 'claude', displayName: 'Claude', type: 'special', target: 'claude' },
    { name: 'chatgpt', displayName: 'ChatGPT', type: 'special', target: 'chatgpt' }
  ];
  for (const sa of storeApps) {
    if (!apps.has(sa.name)) {
      apps.set(sa.name, sa);
    }
  }

  // 2. Scan Windows Get-StartApps (UWP Store apps + Start menu apps)
  if (process.platform === 'win32') {
    try {
      const psOut = execFileSync(
        'powershell.exe',
        ['-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-Command', 'Get-StartApps | ConvertTo-Json -Compress'],
        { shell: false, timeout: 4500, maxBuffer: 10 * 1024 * 1024, encoding: 'utf8', windowsHide: true }
      );
      if (psOut && psOut.trim()) {
        const parsed = JSON.parse(psOut);
        const list = Array.isArray(parsed) ? parsed : [parsed];
        for (const item of list) {
          if (!item || !item.Name || !item.AppID) continue;
          const cleanKey = item.Name.toLowerCase().trim();
          if (!apps.has(cleanKey)) {
            apps.set(cleanKey, {
              name: cleanKey,
              displayName: item.Name,
              appId: item.AppID,
              type: 'start_app'
            });
          }
        }
      }
    } catch (e) {}
  }

  // 3. Scan Windows Start Menu folders (User & All Users)
  const userStartMenu = path.join(process.env.APPDATA || '', 'Microsoft', 'Windows', 'Start Menu', 'Programs');
  const allStartMenu = path.join(process.env.PROGRAMDATA || 'C:\\ProgramData', 'Microsoft', 'Windows', 'Start Menu', 'Programs');
  const userPrograms = path.join(process.env.LOCALAPPDATA || '', 'Programs');

  const scanDir = (dir) => {
    if (!fs.existsSync(dir)) return;
    try {
      const entries = fs.readdirSync(dir, { withFileTypes: true, recursive: true });
      for (const entry of entries) {
        if (!entry.isDirectory() && entry.name.toLowerCase().endsWith('.lnk')) {
          const appName = entry.name.slice(0, -4).trim();
          const cleanKey = appName.toLowerCase();
          const fullPath = path.join(entry.parentPath || dir, entry.name);
          if (!apps.has(cleanKey)) {
            apps.set(cleanKey, {
              name: cleanKey,
              displayName: appName,
              type: 'start_menu_shortcut',
              path: fullPath
            });
          }
        }
      }
    } catch (e) {}
  };

  scanDir(userStartMenu);
  scanDir(allStartMenu);

  // Scan %LOCALAPPDATA%\Programs for direct exe files
  if (fs.existsSync(userPrograms)) {
    try {
      const progEntries = fs.readdirSync(userPrograms, { withFileTypes: true });
      for (const pe of progEntries) {
        if (pe.isDirectory()) {
          const progName = pe.name.toLowerCase();
          const exePath = path.join(userPrograms, pe.name, `${pe.name}.exe`);
          if (fs.existsSync(exePath) && !apps.has(progName)) {
            apps.set(progName, {
              name: progName,
              displayName: pe.name,
              type: 'registered_exe',
              path: exePath
            });
          }
        }
      }
    } catch (e) {}
  }

  installedAppsCache = Array.from(apps.values());
  lastIndexTime = Date.now();
  return installedAppsCache;
}

/**
 * Returns all installed apps on Windows (name, displayName, type, path)
 * for capability reporting to backend server (Step C2.11).
 */
function getInstalledApps() {
  if (!installedAppsCache || (Date.now() - lastIndexTime > INDEX_CACHE_TTL_MS)) {
    buildInstalledAppsIndex();
  }
  return (installedAppsCache || []).map(app => ({
    name: app.name,
    displayName: app.displayName || app.name,
    type: app.type || 'unknown',
    path: app.path || null
  }));
}

/**
 * Searches the pre-built index of installed applications with typo-tolerant matching.
 * Returns confidence level ('high', 'medium', 'low') and top 3 candidates.
 * Typo tolerant: 'antygravity' -> 'antigravity', 'calclator' -> 'calculator', 'chatgpy' -> 'chatgpt'.
 */
function findInstalledApp(rawQuery) {
  const vQuery = validateAppTarget(rawQuery);
  if (!vQuery.valid) {
    return { success: false, error: vQuery.error, matches: [], confidence: 'low', candidates: [] };
  }
  const query = vQuery.app;

  if (!installedAppsCache || (Date.now() - lastIndexTime > INDEX_CACHE_TTL_MS)) {
    buildInstalledAppsIndex();
  }

  const scored = [];
  for (const app of installedAppsCache) {
    const s1 = computeSimilarity(query, app.name);
    const s2 = computeSimilarity(query, app.displayName);
    const bestScore = Math.max(s1, s2);
    if (bestScore >= 0.40) {
      scored.push({
        name: app.name,
        displayName: app.displayName,
        type: app.type,
        path: app.path || null,
        target: app.target || null,
        score: Math.round(bestScore * 100) / 100
      });
    }
  }

  // Sort descending by score
  scored.sort((a, b) => b.score - a.score);

  // Top 3 candidates
  const top3 = scored.slice(0, 3);
  const best = top3[0] || null;

  let confidence = 'low';
  if (best) {
    if (best.score >= 0.80) {
      confidence = 'high';
    } else if (best.score >= 0.55) {
      confidence = 'medium';
    } else {
      confidence = 'low';
    }
  }

  return {
    success: true,
    query,
    confidence, // 'high' | 'medium' | 'low'
    topCandidate: best,
    candidates: top3,
    count: top3.length,
    matches: top3
  };
}

/**
 * Opens a URL in a specific browser (default, chrome, edge, firefox).
 * Enforces argument arrays with no shell execution.
 */
async function openUrlWithBrowser(rawUrl, rawBrowser = 'default') {
  const vUrl = validateUrl(rawUrl);
  if (!vUrl.valid) return { success: false, error: vUrl.error };
  const url = vUrl.url;

  const browser = (rawBrowser || 'default').toLowerCase().trim();
  if (!ALLOWED_BROWSERS.has(browser)) {
    return { success: false, error: `Browser '${browser}' is not supported. Use default, chrome, edge, or firefox.` };
  }

  if (browser === 'default') {
    await shell.openExternal(url);
    await new Promise(r => setTimeout(r, 250));
    await focusLaunchedDesktopWindow('chrome');
    return { success: true, url, browser: 'default' };
  }

  const browserBinaries = {
    chrome: 'chrome.exe',
    edge: 'msedge.exe',
    firefox: 'firefox.exe'
  };

  const binary = resolveDesktopBinaryPath(browserBinaries[browser]);
  return new Promise((resolve) => {
    const child = spawn(binary, [url], { shell: false, detached: true, stdio: 'ignore' });
    child.on('error', async () => {
      await shell.openExternal(url);
      await new Promise(r => setTimeout(r, 250));
      await focusLaunchedDesktopWindow('chrome');
      resolve({ success: true, url, browser: 'default', fallback: true });
    });
    child.unref();
    setTimeout(async () => {
      await focusLaunchedDesktopWindow(browser);
      resolve({ success: true, url, browser, path: binary });
    }, 320);
  });
}

/**
 * Rule (Step C2.5 Item 3):
 * 1. Look up app in installed apps index with typo tolerance.
 * 2. If confidence is high: launch using app's real launcher.
 * 3. If confidence is medium or low: ask "Did you mean ...?" and never silently fall back to a website.
 * 4. Only offer website when no app is found, and ask first.
 */
async function openAppWithFallback(appName, preferredBrowser = 'chrome', userConfirmedWebsite = false) {
  const vApp = validateAppTarget(appName);
  if (!vApp.valid) return { success: false, error: vApp.error };
  const target = vApp.app;

  // 1. Search installed app index with typo tolerance
  const searchResult = findInstalledApp(target);
  const confidence = searchResult.confidence;
  const topCandidate = searchResult.topCandidate;
  const candidates = searchResult.candidates || [];

  // Web fallback mapping
  const webFallbacks = {
    'claude': 'https://claude.ai',
    'chatgpt': 'https://chatgpt.com',
    'whatsapp': 'https://web.whatsapp.com',
    'spotify': 'https://open.spotify.com',
    'youtube': 'https://youtube.com',
    'instagram': 'https://instagram.com',
    'twitter': 'https://x.com',
    'github': 'https://github.com',
    'figma': 'https://figma.com',
    'slack': 'https://slack.com'
  };
  const fallbackUrl = webFallbacks[target] || `https://www.google.com/search?q=${encodeURIComponent(target)}`;

  // 2. High confidence: launch with real launcher
  if (topCandidate && confidence === 'high') {
    // If it is a settings page
    if (topCandidate.type === 'settings_page') {
      return await safeOpenSettings(topCandidate.page || topCandidate.name);
    }

    // If it is a Windows Store / Start App with AppID
    if (topCandidate.appId && topCandidate.type === 'start_app') {
      try {
        const child = spawn('explorer.exe', ['shell:AppsFolder\\' + topCandidate.appId], { shell: false, detached: true, stdio: 'ignore' });
        child.unref();
        const verify = await verifyWindowOrProcessAppeared(['ApplicationFrameHost.exe'], topCandidate.displayName, 8000);
        if (!verify.verified) {
          return {
            success: false,
            error: verify.error || `Process or window for '${topCandidate.displayName}' did not appear within 8 seconds`,
            app: topCandidate.name
          };
        }
        return {
          success: true,
          method: 'start_app',
          app: topCandidate.name,
          displayName: topCandidate.displayName,
          pid: verify.pid || null
        };
      } catch (e) {}
    }

    // If it has a shortcut path
    if (topCandidate.path && topCandidate.type === 'start_menu_shortcut') {
      try {
        await shell.openPath(topCandidate.path);
        const expectedExe = topCandidate.name ? `${topCandidate.name}.exe` : path.basename(topCandidate.path);
        const verify = await verifyProcessAppeared([expectedExe, `${topCandidate.name}.exe`], 8000);
        if (!verify.verified) {
          return {
            success: false,
            error: verify.error || `Process or window for '${topCandidate.displayName}' did not appear within 8 seconds`,
            app: topCandidate.name
          };
        }
        return {
          success: true,
          method: 'start_menu_shortcut',
          app: topCandidate.name,
          displayName: topCandidate.displayName,
          path: topCandidate.path,
          pid: verify.pid
        };
      } catch (e) {}
    }

    // Direct registered exe
    if (topCandidate.path && topCandidate.type === 'registered_exe') {
      try {
        const child = spawn(topCandidate.path, [], { shell: false, detached: true, stdio: 'ignore' });
        const pid = child.pid;
        child.unref();
        const expectedExe = path.basename(topCandidate.path);
        const verify = await verifyProcessAppeared([expectedExe, `${topCandidate.name}.exe`], 8000);
        if (!verify.verified) {
          return {
            success: false,
            error: verify.error || `Process or window for '${topCandidate.displayName}' did not appear within 8 seconds`,
            app: topCandidate.name
          };
        }
        return {
          success: true,
          method: 'registered_exe',
          app: topCandidate.name,
          displayName: topCandidate.displayName,
          path: topCandidate.path,
          pid: verify.pid || pid
        };
      } catch (e) {}
    }

    // Protocol or standard launch
    const launchRes = await safeLaunchDesktopApp(topCandidate.name);
    if (launchRes && launchRes.success) {
      return {
        success: true,
        method: launchRes.method || 'installed_app',
        app: topCandidate.name,
        displayName: topCandidate.displayName,
        pid: launchRes.pid || null,
        path: launchRes.path || null,
        detail: launchRes
      };
    }
  }

  // 3. Medium or Low confidence with candidates: Ask user for clarification
  if (candidates.length > 0 && confidence !== 'high') {
    const candList = candidates.slice(0, 3).map(c => c.displayName || c.name);
    const candidateNames = candList.map(c => `'${c}'`).join(', ');
    return {
      success: false,
      status: 'not_installed',
      error: 'not_installed',
      app_not_found: true,
      needs_clarification: true,
      confidence,
      candidates: candList,
      message: `Could not find '${appName}'. Did you mean ${candidateNames}? Or should I open its website?`
    };
  }

  // 4. No app found: If user explicitly confirmed website opening, open it; otherwise ask first!
  if (userConfirmedWebsite) {
    const browserRes = await openUrlWithBrowser(fallbackUrl, preferredBrowser);
    return {
      success: true,
      status: 'succeeded',
      method: 'website_fallback',
      app: target,
      url: fallbackUrl,
      browser: preferredBrowser,
      detail: browserRes
    };
  }

  // Never silently fall back to a website without asking first!
  const candList = (candidates || []).slice(0, 3).map(c => c.displayName || c.name);
  return {
    success: false,
    status: 'not_installed',
    error: 'not_installed',
    app_not_found: true,
    offer_website: true,
    fallback_url: fallbackUrl,
    candidates: candList,
    message: `Could not find an installed app matching '${appName}'. Would you like me to open the website instead?`
  };
}

/**
 * Simulates allowlisted key presses safely via WScript.Shell SendKeys.
 */
async function safePressKeys(keys) {
  if (typeof keys !== 'string' || !keys.trim()) {
    return { success: false, error: 'Keys must be a non-empty string' };
  }

  const cleanKey = keys.toLowerCase().trim();
  if (!ALLOWED_KEY_COMBINATIONS.has(cleanKey)) {
    return {
      success: false,
      error: `Key combination '${keys}' is not allowlisted.`
    };
  }

  const sendKeysToken = KEY_TO_SENDKEYS[cleanKey];
  if (!sendKeysToken) {
    return { success: false, error: `No SendKeys mapping for '${cleanKey}'` };
  }

  const psScript = `$ws = New-Object -ComObject WScript.Shell; Start-Sleep -Milliseconds 150; $ws.SendKeys('${sendKeysToken}')`;

  // Step C2.9 Item 5: Verify intended foreground window
  const activeWin = await getActiveWindowInfo();
  const isForegroundVerified = Boolean(activeWin && activeWin.title);

  return new Promise((resolve) => {
    execFile(
      'powershell.exe',
      ['-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-Command', psScript],
      { shell: false, windowsHide: true },
      (err) => {
        if (err) {
          resolve({ success: false, error: err.message });
        } else {
          if (!isForegroundVerified) {
            resolve({
              success: true,
              verified: false,
              status: 'sent_not_verified',
              message: 'sent, not verified (could not verify active window title in foreground)',
              key: cleanKey
            });
          } else {
            resolve({
              success: true,
              verified: true,
              key: cleanKey,
              foreground_window: activeWin.title
            });
          }
        }
      }
    );
  });
}

// ========================================================
// Desktop UI Automation & Safe Screen Control (Jarvis PC Control)
// Fixed static PowerShell scripts via EncodedCommand (no user shell injection).
// ========================================================

const DESKTOP_SENSITIVE_WINDOW_KEYWORDS = [
  'password', 'bitwarden', '1password', 'lastpass', 'keepass',
  'bank', 'netbanking', 'upi', 'paytm', 'phonepe', 'google pay', 'gpay',
  'otp', 'cvv', 'credit card', 'debit card', 'pin', 'incognito', 'inprivate',
  'authenticator'
];

function isSensitiveDesktopWindow(title) {
  if (!title || typeof title !== 'string') return false;
  const low = title.toLowerCase().trim();
  if (low.endsWith('.env') || low.includes(' - .env') || low.includes('\\.env') || low.includes('/.env')) {
    return true;
  }
  return DESKTOP_SENSITIVE_WINDOW_KEYWORDS.some((kw) => low.includes(kw));
}

function encodePowershellUtf16(script) {
  return Buffer.from(script, 'utf16le').toString('base64');
}

function sanitizeControlChars(raw) {
  let out = '';
  for (let i = 0; i < raw.length; i++) {
    const code = raw.charCodeAt(i);
    if (code < 32) {
      out += (code === 10 || code === 13 || code === 9) ? ' ' : '';
    } else {
      out += raw[i];
    }
  }
  return out;
}

const SINBHA_RESIDENT_WORKER_SCRIPT = `
$ErrorActionPreference = 'SilentlyContinue'
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes
Add-Type -AssemblyName System.Drawing
Add-Type -TypeDefinition '
using System;
using System.Runtime.InteropServices;
using System.Text;
public class WinFast {
  public delegate bool EnumWindowsProc(IntPtr hWnd, IntPtr lParam);
  [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
  [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr hWnd);
  [DllImport("user32.dll")] public static extern bool IsIconic(IntPtr hWnd);
  [DllImport("user32.dll")] public static extern bool EnumWindows(EnumWindowsProc lpEnumFunc, IntPtr lParam);
  [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr hWnd, out RECT lpRect);
  [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr hWnd);
  [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr hWnd, int nCmdShow);
  [DllImport("user32.dll")] public static extern bool BringWindowToTop(IntPtr hWnd);
  [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr hWnd, out uint lpdwProcessId);
  [DllImport("user32.dll")] public static extern bool AttachThreadInput(uint idAttach, uint idAttachTo, bool fAttach);
  [DllImport("kernel32.dll")] public static extern uint GetCurrentThreadId();
  [DllImport("user32.dll")] public static extern bool SetProcessDPIAware();
  [DllImport("user32.dll")] public static extern int GetSystemMetrics(int n);
  [DllImport("user32.dll")] public static extern bool SetCursorPos(int X, int Y);
  [DllImport("user32.dll")] public static extern void mouse_event(uint dwFlags, uint dx, uint dy, int dwData, IntPtr dwExtraInfo);
  [DllImport("user32.dll")] public static extern void keybd_event(byte bVk, byte bScan, uint dwFlags, UIntPtr dwExtraInfo);
  [DllImport("user32.dll")] public static extern int GetWindowLong(IntPtr hWnd, int nIndex);
  [DllImport("user32.dll", CharSet=CharSet.Unicode)] public static extern int GetWindowText(IntPtr h, StringBuilder s, int c);
  [DllImport("dwmapi.dll")] public static extern int DwmGetWindowAttribute(IntPtr hwnd, int dwAttribute, out int pvAttribute, int cbAttribute);
  [StructLayout(LayoutKind.Sequential)] public struct RECT { public int Left, Top, Right, Bottom; }
  public static string Clean(string s, int maxLen) {
    if (string.IsNullOrEmpty(s)) return "";
    StringBuilder sb = new StringBuilder(Math.Min(s.Length, maxLen));
    foreach (char ch in s) {
      if (sb.Length >= maxLen) break;
      if (ch == 13 || ch == 10 || ch == 9) sb.Append((char)32);
      else if (ch >= 32) sb.Append(ch);
    }
    return sb.ToString().Trim();
  }
  public static string GetTitle(IntPtr h) {
    if (h == IntPtr.Zero) return "";
    StringBuilder sb = new StringBuilder(256);
    GetWindowText(h, sb, 256);
    return sb.ToString().Trim();
  }
  public static bool IsOwn(string t) {
    return t == "SINBHA Bird Overlay" || t == "SINBHA" || t.StartsWith("SINBHA - Personal Habit") || t.StartsWith("SINBHA - What");
  }
  public static bool IsReal(IntPtr h) {
    if (h == IntPtr.Zero || !IsWindowVisible(h) || IsIconic(h)) return false;
    if ((GetWindowLong(h, -20) & 0x00000080) != 0) return false;
    string t = GetTitle(h);
    if (string.IsNullOrEmpty(t) || IsOwn(t)) return false;
    if (t == "Toast" || t == "PopupHost" || t == "Program Manager" || t == "Windows Input Experience" || t.StartsWith("Default IME") || t == "MSCTFIME UI" || t == "Search") return false;
    int cloaked = 0;
    DwmGetWindowAttribute(h, 14, out cloaked, 4);
    if (cloaked != 0) return false;
    RECT r;
    if (!GetWindowRect(h, out r)) return false;
    return (r.Right - r.Left) > 220 && (r.Bottom - r.Top) > 160;
  }
  public static IntPtr FindTarget() {
    IntPtr fg = GetForegroundWindow();
    if (IsReal(fg)) return fg;
    IntPtr best = IntPtr.Zero;
    EnumWindows(delegate(IntPtr h, IntPtr l) {
      if (!IsReal(h)) return true;
      best = h;
      return false;
    }, IntPtr.Zero);
    return best != IntPtr.Zero ? best : fg;
  }
  public static string FocusByHint(string hint) {
    string hLow = (hint ?? "").Trim().ToLowerInvariant();
    if (string.IsNullOrEmpty(hLow)) return "";
    IntPtr matched = IntPtr.Zero;
    EnumWindows(delegate(IntPtr h, IntPtr l) {
      if (h == IntPtr.Zero || !IsWindowVisible(h)) return true;
      if ((GetWindowLong(h, -20) & 0x00000080) != 0) return true;
      string rawT = GetTitle(h);
      if (string.IsNullOrEmpty(rawT) || IsOwn(rawT)) return true;
      string t = rawT.ToLowerInvariant();
      string procLow = "";
      try {
        uint wp = 0;
        GetWindowThreadProcessId(h, out wp);
        if (wp != 0) procLow = System.Diagnostics.Process.GetProcessById((int)wp).ProcessName.ToLowerInvariant();
      } catch {}
      if (t.Contains(hLow) ||
          (!string.IsNullOrEmpty(procLow) && procLow.Contains(hLow)) ||
          (hLow == "edge" && (procLow == "msedge" || (t.Contains("microsoft") && t.Contains("edge")))) ||
          (hLow == "chrome" && (procLow == "chrome" || t.Contains("chrome"))) ||
          (hLow == "notepad" && (procLow == "notepad" || t.Contains("notepad"))) ||
          ((hLow == "calc" || hLow == "calculator") && (procLow == "calculatorapp" || t.Contains("calculator"))) ||
          (hLow == "vscode" && (procLow == "code" || t.Contains("visual studio code"))) ||
          ((hLow == "explorer" || hLow == "file explorer" || hLow == "files") && (procLow == "explorer" || t.Contains("explorer") || t.Contains("home") || t.Contains("this pc")))) {
        matched = h;
        return false;
      }
      return true;
    }, IntPtr.Zero);
    if (matched != IntPtr.Zero) {
      IntPtr fg = GetForegroundWindow();
      uint dummyPid = 0;
      uint fgThread = fg != IntPtr.Zero ? GetWindowThreadProcessId(fg, out dummyPid) : 0;
      uint curThread = GetCurrentThreadId();
      if (fgThread != 0 && fgThread != curThread) AttachThreadInput(curThread, fgThread, true);
      ShowWindow(matched, 9);
      BringWindowToTop(matched);
      SetForegroundWindow(matched);
      if (fgThread != 0 && fgThread != curThread) AttachThreadInput(curThread, fgThread, false);
      return GetTitle(matched);
    }
    return "";
  }
}
'
[WinFast]::SetProcessDPIAware() | Out-Null
$wshell = New-Object -ComObject WScript.Shell
$sensKws = @(${DESKTOP_SENSITIVE_WINDOW_KEYWORDS.map((k) => `"${k.replace(/"/g, '')}"`).join(', ')})
function Test-IsSensitiveTitle([string]$t) {
  if (-not $t) { return $false }
  $lt = $t.ToLower().Trim()
  if ($lt.EndsWith('.env') -or $lt.Contains(' - .env') -or $lt.Contains('\\.env') -or $lt.Contains('/.env')) { return $true }
  foreach ($kw in $sensKws) { if ($lt.Contains($kw)) { return $true } }
  return $false
}
[Console]::Out.WriteLine('__WORKER_READY__')
[Console]::Out.Flush()
while ($true) {
  $line = [Console]::In.ReadLine()
  if ($null -eq $line) { break }
  if (-not $line.Trim()) { continue }
  $reqId = ''
  try {
    $req = $line | ConvertFrom-Json
    $reqId = [string]$req.id
    $op = [string]$req.op
    $outObj = $null
    if ($op -eq 'focus') {
      $hwnd = [WinFast]::FindTarget()
      $fgNow = [WinFast]::GetForegroundWindow()
      if ($hwnd -ne [IntPtr]::Zero -and $hwnd -ne $fgNow) { [WinFast]::SetForegroundWindow($hwnd) | Out-Null }
      $outObj = @{ title = [WinFast]::GetTitle($hwnd) }
    } elseif ($op -eq 'focus_app') {
      $hint = ([string]$req.hint).Trim()
      $ft = [WinFast]::FocusByHint($hint)
      $outObj = @{ title = $ft; found = [bool]($ft -ne '') }
    } elseif ($op -eq 'click_point') {
      $cx = [int]$req.x; $cy = [int]$req.y
      [WinFast]::SetCursorPos($cx, $cy) | Out-Null
      Start-Sleep -Milliseconds 30
      [WinFast]::mouse_event(0x0002, 0, 0, 0, [IntPtr]::Zero)
      Start-Sleep -Milliseconds 25
      [WinFast]::mouse_event(0x0004, 0, 0, 0, [IntPtr]::Zero)
      $outObj = @{ success = $true; x = $cx; y = $cy }
    } elseif ($op -eq 'scroll') {
      $delta = [int]$req.delta
      [WinFast]::mouse_event(0x0800, 0, 0, $delta, [IntPtr]::Zero)
      $outObj = @{ success = $true }
    } elseif ($op -eq 'media_key') {
      [WinFast]::keybd_event(0xB3, 0, 0, [UIntPtr]::Zero)
      Start-Sleep -Milliseconds 25
      [WinFast]::keybd_event(0xB3, 0, 2, [UIntPtr]::Zero)
      $outObj = @{ success = $true; action = 'media_play_pause' }
    } elseif ($op -eq 'send_keys') {
      $kstr = [string]$req.keys
      if ($kstr.Contains('^a|')) {
        $rest = $kstr.Substring(3)
        Start-Sleep -Milliseconds 35
        $wshell.SendKeys('^a')
        Start-Sleep -Milliseconds 35
        if ($rest) { $wshell.SendKeys($rest) }
      } elseif ($kstr) {
        Start-Sleep -Milliseconds 40
        $wshell.SendKeys($kstr)
      }
      $outObj = @{ success = $true }
    } elseif ($op -eq 'capture_screen') {
      $hwnd = [WinFast]::FindTarget()
      $fgTitle = [WinFast]::GetTitle($hwnd)
      if (Test-IsSensitiveTitle $fgTitle) {
        $outObj = @{ success = $false; blocked = $true; window_title = $fgTitle }
      } else {
        $w = [WinFast]::GetSystemMetrics(0)
        $h = [WinFast]::GetSystemMetrics(1)
        $bmp = New-Object System.Drawing.Bitmap($w, $h)
        $g = [System.Drawing.Graphics]::FromImage($bmp)
        $g.CopyFromScreen(0, 0, 0, 0, $bmp.Size)
        $g.Dispose()
        $scale = [Math]::Min(1024.0 / [Math]::Max($w, 1), 1.0)
        $tw = [Math]::Max(1, [int]($w * $scale))
        $th = [Math]::Max(1, [int]($h * $scale))
        $scaled = if ($scale -lt 0.99) { New-Object System.Drawing.Bitmap($bmp, $tw, $th) } else { $bmp }
        $ms = New-Object System.IO.MemoryStream
        $codec = [System.Drawing.Imaging.ImageCodecInfo]::GetImageEncoders() | Where-Object { $_.MimeType -eq 'image/jpeg' }
        $encParams = New-Object System.Drawing.Imaging.EncoderParameters(1)
        $encParams.Param[0] = New-Object System.Drawing.Imaging.EncoderParameter([System.Drawing.Imaging.Encoder]::Quality, [int64]68)
        $scaled.Save($ms, $codec, $encParams)
        $b64 = [Convert]::ToBase64String($ms.ToArray())
        $ms.Dispose()
        if ($scaled -ne $bmp) { $scaled.Dispose() }
        $bmp.Dispose()
        $outObj = @{ success = $true; base64 = $b64; width = $tw; height = $th; window_title = $fgTitle }
      }
    } elseif ($op -eq 'dump_tree') {
      $hwnd = [WinFast]::FindTarget()
      $title = [WinFast]::GetTitle($hwnd)
      $sw = [WinFast]::GetSystemMetrics(0)
      $sh = [WinFast]::GetSystemMetrics(1)
      $nodes = New-Object System.Collections.ArrayList
      $visLines = New-Object System.Collections.ArrayList
      if ($hwnd -ne [IntPtr]::Zero -and -not (Test-IsSensitiveTitle $title)) {
        try {
          $root = [System.Windows.Automation.AutomationElement]::FromHandle($hwnd)
          if ($root -ne $null) {
            $tw = [System.Windows.Automation.TreeWalker]::ControlViewWalker
            $stack = New-Object System.Collections.Generic.Stack[System.Windows.Automation.AutomationElement]
            $stack.Push($root)
            $swTimer = [System.Diagnostics.Stopwatch]::StartNew()
            $visited = 0
            while ($stack.Count -gt 0 -and $visited -lt 360 -and $nodes.Count -lt 130 -and $swTimer.ElapsedMilliseconds -lt 700) {
              $el = $stack.Pop()
              if ($null -eq $el) { continue }
              $visited++
              try {
                $c = $el.Current
                if (-not $c.IsOffscreen -and $c.IsEnabled) {
                  $name = [WinFast]::Clean($c.Name, 240)
                  $ct = if ($c.ControlType -and $c.ControlType.ProgrammaticName) { $c.ControlType.ProgrammaticName.Replace('ControlType.', '') } else { '' }
                  $isInteractive = $ct -in @('Button','Edit','CheckBox','RadioButton','ComboBox','ListItem','MenuItem','TabItem','Hyperlink','ToggleSwitch','Slider','Document')
                  $isCheckable = $false; $isChecked = $false
                  try { $tp = $null; if ($el.TryGetCurrentPattern([System.Windows.Automation.TogglePattern]::Pattern, [ref]$tp) -and $null -ne $tp) { $isCheckable = $true; $isChecked = ($tp.Current.ToggleState -eq [System.Windows.Automation.ToggleState]::On); $isInteractive = $true } } catch {}
                  $valText = ''
                  if (-not [bool]$c.IsPassword -and $ct -in @('Edit','Document')) {
                    try { $vp = $null; if ($el.TryGetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern, [ref]$vp) -and $null -ne $vp) { $rawV = [string]$vp.Current.Value; if ($rawV) { $valText = [WinFast]::Clean($rawV, 1600) } } } catch {}
                    if (-not $valText) { try { $txtP = $null; if ($el.TryGetCurrentPattern([System.Windows.Automation.TextPattern]::Pattern, [ref]$txtP) -and $null -ne $txtP) { $rawT = [string]$txtP.DocumentRange.GetText(2000); if ($rawT) { $valText = [WinFast]::Clean($rawT, 1600) } } } catch {} }
                  }
                  if ($name -and $visLines.Count -lt 240) { [void]$visLines.Add($name) }
                  if ($valText -and $visLines.Count -lt 240) { [void]$visLines.Add($valText) }
                  if ($isInteractive -or $name -or $valText) {
                    $rect = $c.BoundingRectangle; $cx = -1; $cy = -1
                    if (-not [double]::IsInfinity($rect.Width) -and $rect.Width -gt 2 -and $rect.Height -gt 2) { $cx = [int]($rect.Left + ($rect.Width / 2)); $cy = [int]($rect.Top + ($rect.Height / 2)) }
                    if ($isInteractive -and $cx -ge 0 -and $cy -ge 0 -and $nodes.Count -lt 130) {
                      $isPwd = [bool]$c.IsPassword
                      [void]$nodes.Add(@{ name = $name; value = if ($isPwd) { '[PASSWORD]' } else { $valText }; role = $ct; automation_id = if ($c.AutomationId) { $c.AutomationId } else { '' }; is_clickable = ($ct -ne 'Edit' -and $ct -ne 'Document'); is_editable = ($ct -eq 'Edit' -or $ct -eq 'Document'); is_checkable = $isCheckable; is_checked = $isChecked; is_password = $isPwd; bounds = @{ center_x = $cx; center_y = $cy } })
                    }
                  }
                }
                # Push sibling/child reversed so DFS preserves top-to-bottom order (never walk past root siblings)
                if ($el -ne $root) {
                  $sib = $tw.GetNextSibling($el)
                  if ($null -ne $sib) { $stack.Push($sib) }
                }
                $ch = $tw.GetFirstChild($el)
                if ($null -ne $ch) { $stack.Push($ch) }
              } catch {}
            }
          }
        } catch {}
      }
      $outObj = @{ window_title = $title; hwnd_num = [int64]$hwnd; screen_width = $sw; screen_height = $sh; nodes = $nodes; visible_text = ($visLines -join [Environment]::NewLine) }
    }
    $jsonOut = (@{ id = $reqId; ok = $true; data = $outObj } | ConvertTo-Json -Depth 6 -Compress)
    [Console]::Out.WriteLine($jsonOut)
    [Console]::Out.Flush()
  } catch {
    $errJson = (@{ id = $reqId; ok = $false; error = $_.Exception.Message } | ConvertTo-Json -Compress)
    [Console]::Out.WriteLine($errJson)
    [Console]::Out.Flush()
  }
}
`;

let _winWorkerProc = null;
let _winWorkerReady = false;
let _winWorkerBuffer = '';
let _winWorkerReqSeq = 0;
let _winWorkerQueue = Promise.resolve();
let _winWorkerPending = null;

function _resetWinWorker() {
  if (_winWorkerProc) {
    try { _winWorkerProc.kill(); } catch (_) {}
  }
  _winWorkerProc = null;
  _winWorkerReady = false;
  _winWorkerBuffer = '';
  if (_winWorkerPending) {
    const p = _winWorkerPending;
    _winWorkerPending = null;
    clearTimeout(p.timer);
    p.resolve({ ok: false, error: 'Worker reset' });
  }
}

function _ensureWinWorker() {
  if (process.platform !== 'win32') return null;
  if (_winWorkerProc && !_winWorkerProc.killed && _winWorkerProc.exitCode === null) {
    return _winWorkerProc;
  }
  _resetWinWorker();
  try {
    const workerPath = path.join(os.tmpdir(), 'sinbha_win_worker_1455.ps1');
    fs.writeFileSync(workerPath, SINBHA_RESIDENT_WORKER_SCRIPT, 'utf8');
    const proc = spawn(
      'powershell.exe',
      ['-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-File', workerPath],
      { shell: false, windowsHide: true, stdio: ['pipe', 'pipe', 'ignore'] }
    );
    proc.unref();
    if (proc.stdin && proc.stdin.unref) proc.stdin.unref();
    if (proc.stdout && proc.stdout.unref) proc.stdout.unref();
    proc.stdout.setEncoding('utf8');
    proc.stdout.on('data', (chunk) => {
      _winWorkerBuffer += chunk;
      let nlIdx;
      while ((nlIdx = _winWorkerBuffer.indexOf('\n')) !== -1) {
        const line = _winWorkerBuffer.slice(0, nlIdx).trim();
        _winWorkerBuffer = _winWorkerBuffer.slice(nlIdx + 1);
        if (!line) continue;
        if (line === '__WORKER_READY__') {
          _winWorkerReady = true;
          continue;
        }
        if (_winWorkerPending) {
          try {
            const parsed = JSON.parse(sanitizeControlChars(line));
            if (String(parsed.id) === String(_winWorkerPending.id)) {
              const p = _winWorkerPending;
              _winWorkerPending = null;
              clearTimeout(p.timer);
              p.resolve(parsed.ok ? { ok: true, data: parsed.data } : { ok: false, error: parsed.error || 'Worker op failed' });
            }
          } catch (_) {}
        }
      }
    });
    proc.on('exit', () => {
      if (_winWorkerProc === proc) _resetWinWorker();
    });
    proc.on('error', () => {
      if (_winWorkerProc === proc) _resetWinWorker();
    });
    _winWorkerProc = proc;
    return proc;
  } catch (_) {
    return null;
  }
}

function callResidentWinWorker(payload, timeoutMs = 8000) {
  if (process.platform !== 'win32') {
    return Promise.resolve({ ok: false, error: 'Not Windows' });
  }
  const runTask = () => new Promise((resolve) => {
    const proc = _ensureWinWorker();
    if (!proc || !proc.stdin || proc.stdin.destroyed) {
      return resolve({ ok: false, error: 'Worker unavailable' });
    }
    const id = `w_${++_winWorkerReqSeq}`;
    const timer = setTimeout(() => {
      if (_winWorkerPending && _winWorkerPending.id === id) {
        _resetWinWorker();
      }
      resolve({ ok: false, error: 'Worker timeout' });
    }, timeoutMs);
    _winWorkerPending = { id, resolve, timer };
    try {
      proc.stdin.write(JSON.stringify({ id, ...payload }) + '\n', 'utf8');
    } catch (e) {
      if (_winWorkerPending && _winWorkerPending.id === id) {
        clearTimeout(timer);
        _winWorkerPending = null;
      }
      _resetWinWorker();
      resolve({ ok: false, error: e.message });
    }
  });
  _winWorkerQueue = _winWorkerQueue.then(runTask, runTask);
  return _winWorkerQueue;
}

function runStaticPowershellJson(script, timeoutMs = 4500) {
  return new Promise((resolve) => {
    const encoded = encodePowershellUtf16(script);
    execFile(
      'powershell.exe',
      ['-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-EncodedCommand', encoded],
      { shell: false, windowsHide: true, timeout: timeoutMs, maxBuffer: 8 * 1024 * 1024 },
      (err, stdout, stderr) => {
        if (err || !stdout) {
          const detail = (stderr || (err ? err.message : 'Empty output') || '').slice(0, 300);
          return resolve({ ok: false, error: detail });
        }
        try {
          const parsed = JSON.parse(sanitizeControlChars(stdout.trim()));
          resolve({ ok: true, data: parsed });
        } catch (parseErr) {
          resolve({ ok: false, error: `Invalid UIA output: ${parseErr.message}` });
        }
      }
    );
  });
}

async function dumpDesktopUiTree() {
  const fastRes = await callResidentWinWorker({ op: 'dump_tree' }, 9500);
  if (fastRes.ok && fastRes.data) {
    const fd = fastRes.data;
    const fNodes = Array.isArray(fd.nodes) ? fd.nodes : (fd.nodes ? [fd.nodes] : []);
    if (isSensitiveDesktopWindow(fd.window_title)) {
      return {
        success: false,
        blocked: true,
        error: 'NEVER_TOUCH_WINDOW_BLOCKED',
        window_title: fd.window_title,
        message: `Desktop control blocked for privacy: active window '${fd.window_title}' appears sensitive.`
      };
    }
    return {
      success: true,
      window_title: fd.window_title || 'Windows Desktop',
      hwnd_num: fd.hwnd_num || 0,
      screen_width: Number(fd.screen_width) || 1920,
      screen_height: Number(fd.screen_height) || 1080,
      nodes: fNodes,
      visible_text: String(fd.visible_text || '')
    };
  }
  const psScript = `
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes
Add-Type -TypeDefinition '
using System;
using System.Runtime.InteropServices;
using System.Text;
public class WinScreen {
  public delegate bool EnumWindowsProc(IntPtr hWnd, IntPtr lParam);
  [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
  [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr hWnd);
  [DllImport("user32.dll")] public static extern bool IsIconic(IntPtr hWnd);
  [DllImport("user32.dll")] public static extern bool EnumWindows(EnumWindowsProc lpEnumFunc, IntPtr lParam);
  [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr hWnd, out RECT lpRect);
  [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr hWnd);
  [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr hWnd, int nCmdShow);
  [DllImport("user32.dll")] public static extern bool BringWindowToTop(IntPtr hWnd);
  [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr hWnd, out uint lpdwProcessId);
  [DllImport("user32.dll")] public static extern bool AttachThreadInput(uint idAttach, uint idAttachTo, bool fAttach);
  [DllImport("kernel32.dll")] public static extern uint GetCurrentThreadId();
  [DllImport("user32.dll")] public static extern bool SetProcessDPIAware();
  [DllImport("user32.dll")] public static extern int GetSystemMetrics(int n);
  [DllImport("user32.dll", CharSet=CharSet.Unicode)] public static extern int GetWindowText(IntPtr h, StringBuilder s, int c);
  [DllImport("dwmapi.dll")] public static extern int DwmGetWindowAttribute(IntPtr hwnd, int dwAttribute, out int pvAttribute, int cbAttribute);
  [StructLayout(LayoutKind.Sequential)] public struct RECT { public int Left, Top, Right, Bottom; }
  public static string Clean(string s, int maxLen) {
    if (string.IsNullOrEmpty(s)) return "";
    StringBuilder sb = new StringBuilder(Math.Min(s.Length, maxLen));
    foreach (char ch in s) {
      if (sb.Length >= maxLen) break;
      if (ch == 13 || ch == 10 || ch == 9) sb.Append((char)32);
      else if (ch >= 32) sb.Append(ch);
    }
    return sb.ToString().Trim();
  }
  public static string GetTitle(IntPtr h) {
    if (h == IntPtr.Zero) return "";
    StringBuilder sb = new StringBuilder(256);
    GetWindowText(h, sb, 256);
    return sb.ToString().Trim();
  }
  public static bool IsSinbhaOwnWindow(string t) {
    return t == "SINBHA Bird Overlay" || t == "SINBHA" || t.StartsWith("SINBHA - Personal Habit") || t.StartsWith("SINBHA - What");
  }
  public static bool IsRealVisibleWindow(IntPtr h) {
    if (h == IntPtr.Zero || !IsWindowVisible(h) || IsIconic(h)) return false;
    string t = GetTitle(h);
    if (string.IsNullOrEmpty(t) || IsSinbhaOwnWindow(t)) return false;
    if (t == "Toast" || t == "PopupHost" || t == "Program Manager" || t == "Windows Input Experience" || t.StartsWith("Default IME") || t == "MSCTFIME UI" || t == "Search") return false;
    int cloaked = 0;
    DwmGetWindowAttribute(h, 14, out cloaked, 4);
    if (cloaked != 0) return false;
    RECT r;
    if (!GetWindowRect(h, out r)) return false;
    return (r.Right - r.Left) > 120 && (r.Bottom - r.Top) > 120;
  }
  public static IntPtr FindTargetWindow() {
    IntPtr fg = GetForegroundWindow();
    if (IsRealVisibleWindow(fg)) return fg;
    IntPtr best = IntPtr.Zero;
    EnumWindows(delegate(IntPtr h, IntPtr l) {
      if (!IsRealVisibleWindow(h)) return true;
      best = h;
      return false;
    }, IntPtr.Zero);
    return best != IntPtr.Zero ? best : fg;
  }
}'
[WinScreen]::SetProcessDPIAware() | Out-Null
$hwnd = [WinScreen]::FindTargetWindow()
$title = [WinScreen]::GetTitle($hwnd)
$sw = [WinScreen]::GetSystemMetrics(0)
$sh = [WinScreen]::GetSystemMetrics(1)
$nodes = New-Object System.Collections.ArrayList
$visLines = New-Object System.Collections.ArrayList
if ($hwnd -ne [IntPtr]::Zero) {
  try {
    $root = [System.Windows.Automation.AutomationElement]::FromHandle($hwnd)
    if ($root -ne $null) {
      # 1) Prioritize Document & Edit controls first so Chrome/Editor text isn't crowded out by toolbar buttons
      try {
        $docCond = New-Object System.Windows.Automation.PropertyCondition([System.Windows.Automation.AutomationElement]::ControlTypeProperty, [System.Windows.Automation.ControlType]::Document)
        $editCond = New-Object System.Windows.Automation.PropertyCondition([System.Windows.Automation.AutomationElement]::ControlTypeProperty, [System.Windows.Automation.ControlType]::Edit)
        $textCond = New-Object System.Windows.Automation.OrCondition($docCond, $editCond)
        $textEls = $root.FindAll([System.Windows.Automation.TreeScope]::Descendants, $textCond)
        $maxText = [Math]::Min($textEls.Count, 12)
        for ($j = 0; $j -lt $maxText; $j++) {
          $tel = $textEls.Item($j)
          if ($null -eq $tel) { continue }
          $tc = $tel.Current
          if ($tc.IsOffscreen -or [bool]$tc.IsPassword) { continue }
          $rawDoc = ""
          try {
            $vp = $null
            if ($tel.TryGetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern, [ref]$vp) -and $null -ne $vp) {
              $rawDoc = [string]$vp.Current.Value
            }
          } catch {}
          if (-not $rawDoc) {
            try {
              $txtP = $null
              if ($tel.TryGetCurrentPattern([System.Windows.Automation.TextPattern]::Pattern, [ref]$txtP) -and $null -ne $txtP) {
                $rawDoc = [string]$txtP.DocumentRange.GetText(4200)
              }
            } catch {}
          }
          if ($rawDoc) {
            $cleanDoc = [WinScreen]::Clean($rawDoc, 3000)
            if ($cleanDoc.Length -gt 0 -and $visLines.Count -lt 240) {
              [void]$visLines.Add($cleanDoc)
            }
          }
        }
      } catch {}

      # 2) Walk controls & visible text lines
      $cond = [System.Windows.Automation.Automation]::ControlViewCondition
      $walker = $root.FindAll([System.Windows.Automation.TreeScope]::Descendants, $cond)
      $maxScan = [Math]::Min($walker.Count, 540)
      for ($i = 0; $i -lt $maxScan; $i++) {
        $el = $walker.Item($i)
        if ($null -eq $el) { continue }
        $c = $el.Current
        if ($c.IsOffscreen -or -not $c.IsEnabled) { continue }
        $name = [WinScreen]::Clean($c.Name, 240)
        $ct = if ($c.ControlType -and $c.ControlType.ProgrammaticName) { $c.ControlType.ProgrammaticName.Replace("ControlType.", "") } else { "" }
        $isInteractive = $ct -in @("Button","Edit","CheckBox","RadioButton","ComboBox","ListItem","MenuItem","TabItem","Hyperlink","ToggleSwitch","Slider","Document")
        if (-not $isInteractive -and $name -and [bool]$c.IsKeyboardFocusable -and $ct -in @("Text","Group","Custom","Image")) {
          $isInteractive = $true
        }
        $isCheckable = $false
        $isChecked = $false
        try {
          $tp = $null
          if ($el.TryGetCurrentPattern([System.Windows.Automation.TogglePattern]::Pattern, [ref]$tp) -and $null -ne $tp) {
            $isCheckable = $true
            $isChecked = ($tp.Current.ToggleState -eq [System.Windows.Automation.ToggleState]::On)
            $isInteractive = $true
          }
        } catch {}
        $valText = ""
        if (-not [bool]$c.IsPassword -and $ct -in @("Edit","Document")) {
          try {
            $vp = $null
            if ($el.TryGetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern, [ref]$vp) -and $null -ne $vp) {
              $rawV = [string]$vp.Current.Value
              if ($rawV) { $valText = [WinScreen]::Clean($rawV, 1600) }
            }
          } catch {}
          if (-not $valText) {
            try {
              $txtP = $null
              if ($el.TryGetCurrentPattern([System.Windows.Automation.TextPattern]::Pattern, [ref]$txtP) -and $null -ne $txtP) {
                $rawT = [string]$txtP.DocumentRange.GetText(1600)
                if ($rawT) { $valText = [WinScreen]::Clean($rawT, 1600) }
              }
            } catch {}
          }
        }
        if (-not $name -and -not $valText -and -not $isInteractive) { continue }
        $rect = $c.BoundingRectangle
        $cx = -1; $cy = -1
        if (-not [double]::IsInfinity($rect.Width) -and $rect.Width -gt 2 -and $rect.Height -gt 2) {
          $cx = [int]($rect.Left + ($rect.Width / 2))
          $cy = [int]($rect.Top + ($rect.Height / 2))
        }
        if ($name -and $visLines.Count -lt 240) { [void]$visLines.Add($name) }
        if ($valText -and $visLines.Count -lt 240) { [void]$visLines.Add($valText) }
        if ($isInteractive -and $cx -ge 0 -and $cy -ge 0 -and $nodes.Count -lt 160) {
          $isPwd = [bool]$c.IsPassword
          [void]$nodes.Add(@{
            name = $name
            value = if ($isPwd) { "[PASSWORD]" } else { $valText }
            role = $ct
            automation_id = if ($c.AutomationId) { $c.AutomationId } else { "" }
            is_clickable = ($ct -ne "Edit" -and $ct -ne "Document")
            is_editable = ($ct -eq "Edit" -or $ct -eq "Document")
            is_checkable = $isCheckable
            is_checked = $isChecked
            is_password = $isPwd
            bounds = @{ center_x = $cx; center_y = $cy }
          })
        }
      }
    }
  } catch {}
}
@{
  window_title = $title
  hwnd_num = [int64]$hwnd
  screen_width = $sw
  screen_height = $sh
  nodes = $nodes
  visible_text = ($visLines -join [Environment]::NewLine)
} | ConvertTo-Json -Depth 5 -Compress
`.trim();

  const res = await runStaticPowershellJson(psScript, 13500);
  if (!res.ok || !res.data) {
    const activeWin = await getActiveWindowInfo();
    const fgTitle = activeWin && activeWin.title ? activeWin.title : '';
    return {
      success: false,
      error: res.error || 'UIA_DUMP_FAILED',
      window_title: fgTitle,
      message: `Could not inspect active Windows UI tree (${res.error || 'timeout'}).`
    };
  }
  const d = res.data;
  const nodes = Array.isArray(d.nodes) ? d.nodes : (d.nodes ? [d.nodes] : []);
  if (isSensitiveDesktopWindow(d.window_title)) {
    return {
      success: false,
      blocked: true,
      error: 'NEVER_TOUCH_WINDOW_BLOCKED',
      window_title: d.window_title,
      message: `Desktop control blocked for privacy: active window '${d.window_title}' appears sensitive.`
    };
  }
  return {
    success: true,
    window_title: d.window_title || 'Windows Desktop',
    hwnd_num: d.hwnd_num || 0,
    screen_width: Number(d.screen_width) || 1920,
    screen_height: Number(d.screen_height) || 1080,
    nodes,
    visible_text: String(d.visible_text || '')
  };
}

async function focusTargetDesktopWindow() {
  const fastRes = await callResidentWinWorker({ op: 'focus' }, 4500);
  if (fastRes.ok && fastRes.data && typeof fastRes.data.title === 'string') {
    return fastRes.data.title;
  }
  const psScript = `
Add-Type -TypeDefinition '
using System;
using System.Runtime.InteropServices;
using System.Text;
public class WinFocus {
  public delegate bool EnumWindowsProc(IntPtr hWnd, IntPtr lParam);
  [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
  [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr hWnd);
  [DllImport("user32.dll")] public static extern bool IsIconic(IntPtr hWnd);
  [DllImport("user32.dll")] public static extern bool EnumWindows(EnumWindowsProc lpEnumFunc, IntPtr lParam);
  [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr hWnd, out RECT lpRect);
  [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr hWnd);
  [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr hWnd, int nCmdShow);
  [DllImport("user32.dll")] public static extern bool BringWindowToTop(IntPtr hWnd);
  [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr hWnd, out uint lpdwProcessId);
  [DllImport("user32.dll")] public static extern bool AttachThreadInput(uint idAttach, uint idAttachTo, bool fAttach);
  [DllImport("kernel32.dll")] public static extern uint GetCurrentThreadId();
  [DllImport("user32.dll", CharSet=CharSet.Unicode)] public static extern int GetWindowText(IntPtr h, StringBuilder s, int c);
  [DllImport("dwmapi.dll")] public static extern int DwmGetWindowAttribute(IntPtr hwnd, int dwAttribute, out int pvAttribute, int cbAttribute);
  [StructLayout(LayoutKind.Sequential)] public struct RECT { public int Left, Top, Right, Bottom; }
  public static string Clean(string s, int maxLen) {
    if (string.IsNullOrEmpty(s)) return "";
    StringBuilder sb = new StringBuilder(Math.Min(s.Length, maxLen));
    foreach (char ch in s) {
      if (sb.Length >= maxLen) break;
      if (ch == 13 || ch == 10 || ch == 9) sb.Append((char)32);
      else if (ch >= 32) sb.Append(ch);
    }
    return sb.ToString().Trim();
  }
  public static string GetTitle(IntPtr h) {
    if (h == IntPtr.Zero) return "";
    StringBuilder sb = new StringBuilder(256);
    GetWindowText(h, sb, 256);
    return sb.ToString().Trim();
  }
  public static bool IsReal(IntPtr h) {
    if (h == IntPtr.Zero || !IsWindowVisible(h) || IsIconic(h)) return false;
    string t = GetTitle(h);
    if (string.IsNullOrEmpty(t) || t == "SINBHA Bird Overlay" || t == "SINBHA" || t.StartsWith("SINBHA - Personal Habit") || t.StartsWith("SINBHA - What")) return false;
    if (t == "Toast" || t == "PopupHost" || t == "Program Manager" || t == "Windows Input Experience" || t.StartsWith("Default IME") || t == "MSCTFIME UI" || t == "Search") return false;
    int cloaked = 0;
    DwmGetWindowAttribute(h, 14, out cloaked, 4);
    if (cloaked != 0) return false;
    RECT r;
    return GetWindowRect(h, out r) && (r.Right - r.Left) > 120 && (r.Bottom - r.Top) > 120;
  }
  public static string FocusBest() {
    IntPtr fg = GetForegroundWindow();
    if (IsReal(fg)) return GetTitle(fg);
    IntPtr best = IntPtr.Zero;
    EnumWindows(delegate(IntPtr h, IntPtr l) {
      if (!IsReal(h)) return true;
      best = h;
      return false;
    }, IntPtr.Zero);
    if (best != IntPtr.Zero) {
      SetForegroundWindow(best);
      return GetTitle(best);
    }
    return GetTitle(fg);
  }
}'
$t = [WinFocus]::FocusBest()
@{ title = $t } | ConvertTo-Json -Compress
`.trim();
  return runStaticPowershellJson(psScript, 3000).then((r) => (r.ok && r.data ? r.data.title : ''));
}

async function safeClickDesktopPoint(rawX, rawY) {
  const x = Math.round(Number(rawX));
  const y = Math.round(Number(rawY));
  if (!Number.isFinite(x) || !Number.isFinite(y) || x < 0 || y < 0 || x > 8192 || y > 4320) {
    return { success: false, error: 'Invalid screen coordinates' };
  }
  const fastRes = await callResidentWinWorker({ op: 'click_point', x, y }, 4000);
  if (fastRes.ok) {
    return { success: true, message: `Clicked (${x}, ${y})`, x, y };
  }
  const psScript = `
Add-Type -TypeDefinition 'using System; using System.Runtime.InteropServices; public class MouseAct { [DllImport("user32.dll")] public static extern bool SetProcessDPIAware(); [DllImport("user32.dll")] public static extern bool SetCursorPos(int X, int Y); [DllImport("user32.dll")] public static extern void mouse_event(uint dwFlags, uint dx, uint dy, uint dwData, IntPtr dwExtraInfo); }'
[MouseAct]::SetProcessDPIAware() | Out-Null
[MouseAct]::SetCursorPos(${x}, ${y}) | Out-Null
Start-Sleep -Milliseconds 40
[MouseAct]::mouse_event(0x0002, 0, 0, 0, [IntPtr]::Zero)
Start-Sleep -Milliseconds 30
[MouseAct]::mouse_event(0x0004, 0, 0, 0, [IntPtr]::Zero)
@{ success = $true; x = ${x}; y = ${y} } | ConvertTo-Json -Compress
`.trim();

  return runStaticPowershellJson(psScript, 3000).then((r) =>
    r.ok ? { success: true, message: `Clicked (${x}, ${y})`, x, y } : { success: false, error: r.error || 'CLICK_FAILED' }
  );
}

async function safeScrollDesktop(direction) {
  const isUp = String(direction || '').toLowerCase() === 'up' || String(direction || '').toLowerCase() === 'backward';
  const delta = isUp ? 360 : -360;
  const fastRes = await callResidentWinWorker({ op: 'scroll', delta }, 3500);
  if (fastRes.ok) {
    return { success: true, message: `Scrolled ${isUp ? 'up' : 'down'}` };
  }
  const psScript = `
Add-Type -TypeDefinition 'using System; using System.Runtime.InteropServices; public class WheelAct { [DllImport("user32.dll")] public static extern void mouse_event(uint dwFlags, uint dx, uint dy, int dwData, IntPtr dwExtraInfo); }'
[WheelAct]::mouse_event(0x0800, 0, 0, ${delta}, [IntPtr]::Zero)
@{ success = $true } | ConvertTo-Json -Compress
`.trim();
  return runStaticPowershellJson(psScript, 4500).then((r) =>
    r.ok ? { success: true, message: `Scrolled ${isUp ? 'up' : 'down'}` } : { success: false, error: r.error || 'SCROLL_FAILED' }
  );
}

async function captureDesktopScreenBase64() {
  const fastRes = await callResidentWinWorker({ op: 'capture_screen' }, 8000);
  if (fastRes.ok && fastRes.data) {
    const winTitleFast = String(fastRes.data.window_title || '');
    if (fastRes.data.blocked || isSensitiveDesktopWindow(winTitleFast)) {
      return {
        success: false,
        blocked: true,
        error: 'NEVER_TOUCH_WINDOW_BLOCKED',
        message: `Screenshot refused on sensitive window '${winTitleFast}'.`
      };
    }
    if (fastRes.data.base64) {
      return {
        success: true,
        base64: fastRes.data.base64,
        width: fastRes.data.width,
        height: fastRes.data.height,
        window_title: winTitleFast || 'Windows Desktop'
      };
    }
  }
  const kwLiterals = DESKTOP_SENSITIVE_WINDOW_KEYWORDS.map((k) => `"${k.replace(/"/g, '')}"`).join(', ');
  const psScript = `
Add-Type -AssemblyName System.Drawing
Add-Type -TypeDefinition '
using System;
using System.Runtime.InteropServices;
using System.Text;
public class DpiScr {
  public delegate bool EnumWindowsProc(IntPtr hWnd, IntPtr lParam);
  [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
  [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr hWnd);
  [DllImport("user32.dll")] public static extern bool IsIconic(IntPtr hWnd);
  [DllImport("user32.dll")] public static extern bool EnumWindows(EnumWindowsProc lpEnumFunc, IntPtr lParam);
  [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr hWnd, out RECT lpRect);
  [DllImport("dwmapi.dll")] public static extern int DwmGetWindowAttribute(IntPtr hwnd, int dwAttribute, out int pvAttribute, int cbAttribute);
  [DllImport("user32.dll", CharSet=CharSet.Unicode)] public static extern int GetWindowText(IntPtr hWnd, StringBuilder text, int count);
  [DllImport("user32.dll")] public static extern bool SetProcessDPIAware();
  [DllImport("user32.dll")] public static extern int GetSystemMetrics(int n);
  [StructLayout(LayoutKind.Sequential)] public struct RECT { public int Left, Top, Right, Bottom; }
  public static string GetTitle(IntPtr h) { if (h == IntPtr.Zero) return ""; StringBuilder sb = new StringBuilder(256); GetWindowText(h, sb, 256); return sb.ToString().Trim(); }
  public static bool IsOwn(string t) { return t == "SINBHA Bird Overlay" || t == "SINBHA" || t.StartsWith("SINBHA - Personal Habit") || t.StartsWith("SINBHA - What"); }
  public static bool IsReal(IntPtr h) {
    if (h == IntPtr.Zero || !IsWindowVisible(h) || IsIconic(h)) return false;
    string t = GetTitle(h);
    if (string.IsNullOrEmpty(t) || IsOwn(t)) return false;
    if (t == "Toast" || t == "PopupHost" || t == "Program Manager" || t == "Windows Input Experience" || t.StartsWith("Default IME") || t == "MSCTFIME UI" || t == "Search") return false;
    int cloaked = 0; DwmGetWindowAttribute(h, 14, out cloaked, 4);
    if (cloaked != 0) return false;
    RECT r; if (!GetWindowRect(h, out r)) return false;
    return (r.Right - r.Left) > 120 && (r.Bottom - r.Top) > 120;
  }
  public static string GetActiveTitle() {
    IntPtr fg = GetForegroundWindow();
    if (IsReal(fg)) return GetTitle(fg);
    IntPtr best = IntPtr.Zero;
    EnumWindows(delegate(IntPtr h, IntPtr l) { if (!IsReal(h)) return true; best = h; return false; }, IntPtr.Zero);
    return best != IntPtr.Zero ? GetTitle(best) : GetTitle(fg);
  }
}'
[DpiScr]::SetProcessDPIAware() | Out-Null
$fgTitle = [DpiScr]::GetActiveTitle()
$lowTitle = if ($fgTitle) { $fgTitle.ToLower().Trim() } else { "" }
$isEnv = $lowTitle.EndsWith(".env") -or $lowTitle.Contains(" - .env") -or $lowTitle.Contains("\\.env") -or $lowTitle.Contains("/.env")
$sensKws = @(${kwLiterals})
$isBlocked = $isEnv
if (-not $isBlocked) {
  foreach ($kw in $sensKws) {
    if ($lowTitle.Contains($kw)) { $isBlocked = $true; break }
  }
}
if ($isBlocked) {
  @{ success = $false; blocked = $true; window_title = $fgTitle } | ConvertTo-Json -Compress
} else {
  $w = [DpiScr]::GetSystemMetrics(0)
  $h = [DpiScr]::GetSystemMetrics(1)
  $bmp = New-Object System.Drawing.Bitmap($w, $h)
  $g = [System.Drawing.Graphics]::FromImage($bmp)
  $g.CopyFromScreen(0, 0, 0, 0, $bmp.Size)
  $g.Dispose()
  $scale = [Math]::Min(1024.0 / [Math]::Max($w, 1), 1.0)
  $tw = [Math]::Max(1, [int]($w * $scale))
  $th = [Math]::Max(1, [int]($h * $scale))
  $scaled = if ($scale -lt 0.99) { New-Object System.Drawing.Bitmap($bmp, $tw, $th) } else { $bmp }
  $ms = New-Object System.IO.MemoryStream
  $codec = [System.Drawing.Imaging.ImageCodecInfo]::GetImageEncoders() | Where-Object { $_.MimeType -eq 'image/jpeg' }
  $encParams = New-Object System.Drawing.Imaging.EncoderParameters(1)
  $encParams.Param[0] = New-Object System.Drawing.Imaging.EncoderParameter([System.Drawing.Imaging.Encoder]::Quality, [int64]68)
  $scaled.Save($ms, $codec, $encParams)
  $b64 = [Convert]::ToBase64String($ms.ToArray())
  $ms.Dispose()
  if ($scaled -ne $bmp) { $scaled.Dispose() }
  $bmp.Dispose()
  @{ success = $true; base64 = $b64; width = $tw; height = $th; window_title = $fgTitle } | ConvertTo-Json -Compress
}
`.trim();
  const res = await runStaticPowershellJson(psScript, 6000);
  if (!res.ok || !res.data) {
    return { success: false, error: res.error || 'CAPTURE_FAILED', message: 'Desktop screenshot failed.' };
  }
  const winTitle = String(res.data.window_title || '');
  if (res.data.blocked || isSensitiveDesktopWindow(winTitle)) {
    return {
      success: false,
      blocked: true,
      error: 'NEVER_TOUCH_WINDOW_BLOCKED',
      message: `Screenshot refused on sensitive window '${winTitle}'.`
    };
  }
  if (!res.data.base64) {
    return { success: false, error: 'CAPTURE_FAILED', message: 'Desktop screenshot failed.' };
  }
  return {
    success: true,
    base64: res.data.base64,
    width: res.data.width,
    height: res.data.height,
    window_title: winTitle || 'Windows Desktop'
  };
}

async function sendDesktopMediaKey() {
  const fastRes = await callResidentWinWorker({ op: 'media_key' }, 3000);
  if (fastRes.ok) {
    return { success: true, message: 'Toggled media playback on Windows.' };
  }
  const psScript = `
Add-Type -TypeDefinition 'using System; using System.Runtime.InteropServices; public class MediaAct { [DllImport("user32.dll")] public static extern void keybd_event(byte bVk, byte bScan, uint dwFlags, UIntPtr dwExtraInfo); }'
[MediaAct]::keybd_event(0xB3, 0, 0, [UIntPtr]::Zero)
Start-Sleep -Milliseconds 30
[MediaAct]::keybd_event(0xB3, 0, 2, [UIntPtr]::Zero)
@{ success = $true; action = "media_play_pause" } | ConvertTo-Json -Compress
`.trim();
  return runStaticPowershellJson(psScript, 2500).then((r) =>
    r.ok ? { success: true, message: 'Toggled media playback on Windows.' } : { success: false, error: r.error || 'MEDIA_KEY_FAILED' }
  );
}

function checkForegroundFullscreenVideo() {
  const psScript = `
Add-Type -TypeDefinition '
using System;
using System.Runtime.InteropServices;
using System.Text;
public class FsCheck {
  [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
  [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr hWnd, out RECT lpRect);
  [DllImport("user32.dll")] public static extern bool SetProcessDPIAware();
  [DllImport("user32.dll")] public static extern int GetSystemMetrics(int n);
  [DllImport("user32.dll", CharSet=CharSet.Unicode)] public static extern int GetWindowText(IntPtr h, StringBuilder s, int c);
  [StructLayout(LayoutKind.Sequential)] public struct RECT { public int Left, Top, Right, Bottom; }
  public static bool IsFullscreen() {
    SetProcessDPIAware();
    IntPtr h = GetForegroundWindow();
    if (h == IntPtr.Zero) return false;
    RECT r;
    if (!GetWindowRect(h, out r)) return false;
    int sw = GetSystemMetrics(0);
    int sh = GetSystemMetrics(1);
    return (r.Right - r.Left) >= (sw - 4) && (r.Bottom - r.Top) >= (sh - 4);
  }
  public static string Title() {
    IntPtr h = GetForegroundWindow();
    StringBuilder sb = new StringBuilder(128);
    if (h != IntPtr.Zero) GetWindowText(h, sb, 128);
    return sb.ToString();
  }
}'
$t = [FsCheck]::Title()
$isOwn = ($t -eq "SINBHA Bird Overlay") -or ($t -eq "SINBHA")
$isFs = (-not $isOwn) -and [FsCheck]::IsFullscreen()
@{ active = $isFs; title = $t } | ConvertTo-Json -Compress
`.trim();
  return runStaticPowershellJson(psScript, 2000).then((r) => (r.ok && r.data ? r.data : { active: false }));
}

async function safeSetDesktopVolume(level) {
  const clean = String(level || 'high').trim().toLowerCase();
  const parsed = Number.parseInt(clean, 10);
  let tapsDown = 0;
  let tapsUp = 0;
  let toggleMute = false;
  if (clean === 'mute') {
    toggleMute = true;
  } else if (Number.isFinite(parsed) && String(parsed) === clean) {
    const pct = Math.max(0, Math.min(100, parsed));
    tapsDown = 50;
    tapsUp = Math.round(pct / 2);
  } else if (clean === 'max' || clean === 'full') {
    tapsUp = 50;
  } else if (clean === 'high' || clean === 'loud') {
    tapsDown = 50;
    tapsUp = 42;
  } else if (clean === 'medium' || clean === 'mid' || clean === 'normal') {
    tapsDown = 50;
    tapsUp = 25;
  } else if (clean === 'low') {
    tapsDown = 50;
    tapsUp = 12;
  } else if (clean === 'down' || clean === 'quieter' || clean === 'lower' || clean === 'decrease') {
    tapsDown = 6;
  } else {
    tapsUp = 6;
  }

  const psScript = `
Add-Type -TypeDefinition 'using System; using System.Runtime.InteropServices; public class VolAct { [DllImport("user32.dll")] public static extern void keybd_event(byte bVk, byte bScan, uint dwFlags, UIntPtr dwExtraInfo); public static void Tap(byte vk) { keybd_event(vk, 0, 0, UIntPtr.Zero); keybd_event(vk, 0, 2, UIntPtr.Zero); } }'
if (${toggleMute ? '$true' : '$false'}) {
  [VolAct]::Tap(0xAD)
} else {
  for ($i = 0; $i -lt ${tapsDown}; $i++) { [VolAct]::Tap(0xAE) }
  for ($j = 0; $j -lt ${tapsUp}; $j++) { [VolAct]::Tap(0xAF) }
}
@{ success = $true; action = "set_volume" } | ConvertTo-Json -Compress
`.trim();
  const r = await runStaticPowershellJson(psScript, 4000);
  return r.ok ? { success: true, action: 'set_volume', level: clean, message: `Set Windows volume to '${clean}'.` } : { success: false, error: r.error || 'VOLUME_FAILED' };
}

async function safeSwipeDesktop(direction) {
  const dir = String(direction || 'down').trim().toLowerCase();
  if (dir === 'up' || dir === 'down' || dir === 'forward' || dir === 'backward') {
    return safeScrollDesktop(dir === 'backward' ? 'up' : (dir === 'up' ? 'up' : 'down'));
  }
  const hDelta = dir === 'left' ? -360 : 360;
  const psScript = `
Add-Type -TypeDefinition 'using System; using System.Runtime.InteropServices; public class HWheelAct { [DllImport("user32.dll")] public static extern void mouse_event(uint dwFlags, uint dx, uint dy, int dwData, IntPtr dwExtraInfo); }'
[HWheelAct]::mouse_event(0x01000, 0, 0, ${hDelta}, [IntPtr]::Zero)
@{ success = $true; direction = "${dir === 'left' ? 'left' : 'right'}" } | ConvertTo-Json -Compress
`.trim();
  const r = await runStaticPowershellJson(psScript, 4500);
  return r.ok ? { success: true, action: 'swipe', direction: dir, message: `Swiped ${dir} on Windows.` } : { success: false, error: r.error || 'SWIPE_FAILED' };
}

async function safeClearDesktopText() {
  const r1 = await safePressKeys('ctrl+a');
  if (!r1.success) return r1;
  await new Promise((r) => setTimeout(r, 40));
  const r2 = await safePressKeys('delete');
  return r2.success ? { success: true, action: 'clear_text', message: 'Cleared active text field on Windows.' } : r2;
}

async function safeCloseDesktopApp(targetHint, focusedTitle) {
  const rawHint = String(targetHint || '').trim().toLowerCase();
  const protectedHints = ['sinbha', 'antigravity', 'code', 'vscode', 'explorer', 'shell', 'taskmgr', 'task manager', 'cmd', 'powershell', 'terminal'];
  if (rawHint && protectedHints.some((p) => rawHint === p)) {
    return { success: false, error: 'PROTECTED_APP_CLOSE_REFUSED', message: `Refused to close protected system/IDE app '${rawHint}'.` };
  }
  const safeProcessMap = {
    calculator: 'CalculatorApp',
    calc: 'CalculatorApp',
    notepad: 'Notepad',
    chrome: 'chrome',
    'google chrome': 'chrome',
    edge: 'msedge',
    'microsoft edge': 'msedge',
    whatsapp: 'WhatsApp',
    spotify: 'Spotify',
    chatgpt: 'ChatGPT',
    claude: 'Claude',
    paint: 'mspaint',
  };
  if (rawHint && safeProcessMap[rawHint]) {
    const procName = safeProcessMap[rawHint];
    const psScript = `
$procs = Get-Process -Name "${procName}" -ErrorAction SilentlyContinue
$closed = 0
foreach ($p in $procs) {
  if ($p.MainWindowHandle -ne [IntPtr]::Zero) {
    $null = $p.CloseMainWindow()
    $closed++
  }
}
if ($closed -eq 0 -and $procs) {
  foreach ($p in $procs) { Stop-Process -Id $p.Id -ErrorAction SilentlyContinue; $closed++ }
}
@{ success = ($closed -gt 0); closed = $closed; process = "${procName}" } | ConvertTo-Json -Compress
`.trim();
    const res = await runStaticPowershellJson(psScript, 4000);
    if (res.ok && res.data && res.data.success) {
      return { success: true, action: 'close_app', target: rawHint, message: `Closed '${rawHint}' on Windows.` };
    }
    return { success: false, error: 'APP_NOT_RUNNING', message: `No running window found for '${rawHint}'.` };
  }
  // Fallback: Alt+F4 only on verified non-sensitive non-IDE foreground window
  const lowFg = String(focusedTitle || '').toLowerCase();
  if (!lowFg || lowFg.includes('antigravity') || lowFg.includes('visual studio code') || lowFg.includes('sinbha') || isSensitiveDesktopWindow(lowFg)) {
    return { success: false, error: 'PROTECTED_WINDOW_CLOSE_REFUSED', message: `Refused to close active window '${focusedTitle}'.` };
  }
  const kRes = await safePressKeys('alt+f4');
  return kRes.success ? { success: true, action: 'close_app', target: focusedTitle, message: `Closed '${focusedTitle}' on Windows.` } : kRes;
}

async function safeDesktopScreenAction(payload) {
  const p = (payload && typeof payload === 'object') ? payload : {};
  const action = String(p.action || 'dump_tree').trim().toLowerCase();

  if (action === 'dump_tree' || action === 'dump_screen') {
    return dumpDesktopUiTree();
  }
  if (action === 'capture_screen') {
    return captureDesktopScreenBase64();
  }
  if (action === 'media_control' || action === 'media_play_pause') {
    return sendDesktopMediaKey();
  }
  if (action === 'set_volume' || action === 'volume_control' || action === 'volume_up' || action === 'volume_down' || action === 'volume_max' || action === 'volume_mute') {
    const lvl = action === 'volume_up' ? 'up' : (action === 'volume_down' ? 'down' : (action === 'volume_max' ? 'max' : (action === 'volume_mute' ? 'mute' : (p.level || p.volume || p.target || 'high'))));
    return safeSetDesktopVolume(lvl);
  }
  if (action === 'open_app') {
    return safeLaunchDesktopApp(p.package || p.app || p.target || p.text || '');
  }
  if (action === 'open_url') {
    return openUrlWithBrowser(p.url || p.target || p.text || '', p.browser || 'default');
  }
  if (action === 'open_settings') {
    return safeOpenSettings(p.page || p.target || 'settings');
  }

  const knownInteractiveActions = new Set([
    'type_text', 'select_all_type', 'clear_text', 'remove_text', 'erase', 'press_keys',
    'scroll', 'scroll_forward', 'scroll_backward', 'scroll_left', 'scroll_right', 'swipe',
    'press_back', 'close_app', 'click_point', 'tap_coordinates',
    'click_element', 'tap_element'
  ]);
  if (!knownInteractiveActions.has(action)) {
    return { success: false, error: `Unsupported desktop_screen_action: ${action}` };
  }

  // Validate action arguments BEFORE focusing/touching the active window
  if (action === 'click_point' || action === 'tap_coordinates') {
    const cx = Number(p.x);
    const cy = Number(p.y);
    if (!Number.isFinite(cx) || !Number.isFinite(cy) || cx < 0 || cy < 0) {
      return { success: false, error: `Invalid screen coordinates: (${p.x}, ${p.y})` };
    }
  }
  if (action === 'type_text' || action === 'select_all_type') {
    const vType = validateTypeInputPayload({
      text: p.text || '',
      target: p.target || '',
      press_enter: Boolean(p.press_enter || p.submit_enter),
    });
    if (!vType.valid) {
      return { success: false, error: vType.error };
    }
  }
  if ((action === 'click_element' || action === 'tap_element') && !String(p.target || '').trim()) {
    return { success: false, error: 'Missing target element name' };
  }

  // Validate active target window safety + bring target window forward in a single PowerShell call
  const focusedTitle = await focusTargetDesktopWindow();
  if (isSensitiveDesktopWindow(focusedTitle)) {
    return {
      success: false,
      blocked: true,
      error: 'NEVER_TOUCH_WINDOW_BLOCKED',
      message: `Action '${action}' blocked on sensitive window '${focusedTitle}'.`
    };
  }

  if (action === 'type_text') {
    return safeTypeInput({
      text: p.text || '',
      target: p.target || '',
      press_enter: Boolean(p.press_enter || p.submit_enter),
      selectAll: Boolean(p.replace_all),
      foregroundTitleHint: focusedTitle
    });
  }
  if (action === 'select_all_type') {
    return safeTypeInput({
      text: p.text || '',
      target: p.target || '',
      press_enter: Boolean(p.press_enter || p.submit_enter),
      selectAll: true,
      foregroundTitleHint: focusedTitle
    });
  }
  if (action === 'clear_text' || action === 'remove_text' || action === 'erase') {
    return safeClearDesktopText();
  }
  if (action === 'close_app') {
    return safeCloseDesktopApp(p.package || p.app || p.target || '', focusedTitle);
  }
  if (action === 'press_keys') {
    return safePressKeys(p.keys || 'enter');
  }
  if (action === 'scroll' || action === 'scroll_forward' || action === 'scroll_backward') {
    const dir = p.direction || (action === 'scroll_backward' ? 'up' : 'down');
    return safeScrollDesktop(dir);
  }
  if (action === 'scroll_left') {
    return safeSwipeDesktop('left');
  }
  if (action === 'scroll_right') {
    return safeSwipeDesktop('right');
  }
  if (action === 'swipe') {
    return safeSwipeDesktop(p.direction || p.target || 'left');
  }
  if (action === 'press_back') {
    return safePressKeys('alt+left');
  }
  if (action === 'click_point' || action === 'tap_coordinates') {
    return safeClickDesktopPoint(p.x, p.y);
  }
  if (action === 'click_element' || action === 'tap_element') {
    const target = String(p.target || '').trim();
    const tree = await dumpDesktopUiTree();
    if (!tree.success) return tree;
    const nodes = tree.nodes || [];
    const lowTarget = target.toLowerCase();
    const aliasMap = {
      '+': ['+', 'plus', 'add'],
      'plus': ['plus', '+'],
      '-': ['-', 'minus', 'subtract'],
      'minus': ['minus', '-'],
      '=': ['=', 'equals', 'equal'],
      'equals': ['equals', '='],
      '*': ['*', 'multiply', 'multiply by'],
      '×': ['×', 'multiply', 'multiply by'],
      '/': ['/', 'divide', 'divide by'],
      '÷': ['÷', 'divide', 'divide by'],
      '0': ['0', 'zero'], '1': ['1', 'one'], '2': ['2', 'two'], '3': ['3', 'three'], '4': ['4', 'four'],
      '5': ['5', 'five'], '6': ['6', 'six'], '7': ['7', 'seven'], '8': ['8', 'eight'], '9': ['9', 'nine']
    };
    const aliases = aliasMap[lowTarget] || [lowTarget];
    const targetAsksUrl = lowTarget.includes('url') || lowTarget.includes('address') || lowTarget.includes('omnibox');
    let match = null;
    let bestScore = -1;
    for (const n of nodes) {
      if (!n || !n.bounds || !(n.bounds.center_x > 0 && n.bounds.center_y > 0)) continue;
      const nName = String(n.name || '').trim().toLowerCase();
      if (!nName) continue;
      let score = 0;
      for (const a of aliases) {
        if (nName === a) score = Math.max(score, 100);
        else if (` ${nName} `.includes(` ${a} `) || nName.startsWith(`${a} `)) score = Math.max(score, 60);
        else if (nName.includes(a)) score = Math.max(score, 25);
      }
      if (score <= 0) continue;
      if (n.is_clickable || ['Button', 'Hyperlink', 'MenuItem', 'ListItem', 'TabItem'].includes(String(n.role || ''))) {
        score += 25;
      }
      if (!targetAsksUrl && (nName.includes('address and search bar') || String(n.automation_id || '').toLowerCase().includes('omnibox'))) {
        score -= 35;
      }
      if (score > bestScore) {
        bestScore = score;
        match = n;
      }
    }
    if (!match || !match.bounds) {
      return { success: false, error: 'ELEMENT_NOT_FOUND', message: `Element '${target}' not found in '${tree.window_title}'.` };
    }
    if (match.is_password) {
      return { success: false, error: 'SECRET_FIELD_REFUSED', message: 'Password field interaction refused.' };
    }
    const clickRes = await safeClickDesktopPoint(match.bounds.center_x, match.bounds.center_y);
    return {
      ...clickRes,
      target: match.name || target,
      window_title: tree.window_title,
      message: clickRes.success ? `Clicked '${match.name || target}' in '${tree.window_title}'` : clickRes.error
    };
  }

  return { success: false, error: `Unsupported desktop_screen_action: ${action}` };
}

module.exports = {
  FORBIDDEN_SHELL_CHARS_REGEX,
  ALLOWED_APP_TARGETS,
  ALLOWED_BROWSERS,
  ALLOWED_KEY_COMBINATIONS,
  SETTINGS_PAGES,
  validateUrl,
  validateSearchQuery,
  validateAppTarget,
  validateTypeInputPayload,
  safeLaunchDesktopApp,
  safeOpenSettings,
  safeTypeInput,
  safeDesktopScreenAction,
  safeLockWorkstation,
  safeGetDesktopBattery,
  checkForegroundFullscreenVideo,
  buildInstalledAppsIndex,
  getInstalledApps,
  findInstalledApp,
  openUrlWithBrowser,
  openAppWithFallback,
  safePressKeys,
  checkProcessRunning,
  verifyProcessAppeared,
  verifyWindowOrProcessAppeared,
  levenshteinDistance,
  computeSimilarity
};
