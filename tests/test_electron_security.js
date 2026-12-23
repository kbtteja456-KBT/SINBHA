// ========================================================
// Unit tests for Electron Command & Process Execution Security
// Tests injection payloads: quotes, ampersands, pipes, semicolons,
// backticks, malicious protocols, path traversals.
// ========================================================

const test = require('node:test');
const assert = require('node:assert');
const {
  validateAppTarget,
  validateUrl,
  validateSearchQuery,
  validateTypeInputPayload,
  FORBIDDEN_SHELL_CHARS_REGEX,
  ALLOWED_APP_TARGETS,
  ALLOWED_BROWSERS,
  ALLOWED_KEY_COMBINATIONS,
  findInstalledApp,
  openUrlWithBrowser,
  safePressKeys
} = require('../electron/command_security');

test('Validation: Rejects shell injection patterns in app identifiers', () => {
  const maliciousInputs = [
    'x" & calc & "',
    'notepad & calc',
    'calc | dir',
    'notepad; whoami',
    'calc `calc`',
    '$(calc)',
    'notepad > test.txt',
    'notepad < test.txt',
    'notepad\ncalc',
    'notepad\r\ncalc',
    'app\' OR \'1\'=\'1',
    'notepad\tcalc',
    'calc^',
    'calc&'
  ];

  for (const input of maliciousInputs) {
    const res = validateAppTarget(input);
    assert.strictEqual(
      res.valid,
      false,
      `Input should have been rejected for shell injection: ${JSON.stringify(input)}`
    );
    assert.match(
      res.error,
      /forbidden shell characters/i,
      `Expected error about shell characters for ${JSON.stringify(input)}`
    );
  }
});

test('Validation: Accepts valid app targets and trims whitespace', () => {
  const validInputs = [
    'notepad',
    'calc',
    'CALCULATOR',
    ' chrome ',
    'whatsapp',
    'spotify',
    'vscode',
    'terminal'
  ];

  for (const input of validInputs) {
    const res = validateAppTarget(input);
    assert.strictEqual(res.valid, true, `Input should be valid: ${input}`);
    assert.strictEqual(res.app, input.toLowerCase().trim());
  }
});

test('Validation: Rejects non-string and empty app inputs', () => {
  assert.strictEqual(validateAppTarget('').valid, false);
  assert.strictEqual(validateAppTarget('   ').valid, false);
  assert.strictEqual(validateAppTarget(null).valid, false);
  assert.strictEqual(validateAppTarget(undefined).valid, false);
  assert.strictEqual(validateAppTarget(12345).valid, false);
  assert.strictEqual(validateAppTarget({}).valid, false);
});

test('Validation: Enforces maximum length for app identifiers', () => {
  const longInput = 'a'.repeat(81);
  const res = validateAppTarget(longInput);
  assert.strictEqual(res.valid, false);
  assert.match(res.error, /maximum length/i);
});

test('URL Validation: Only allows http, https, whatsapp, and spotify schemes', () => {
  // Allowed
  assert.strictEqual(validateUrl('https://example.com').valid, true);
  assert.strictEqual(validateUrl('http://example.com/test?q=1').valid, true);
  assert.strictEqual(validateUrl('whatsapp:').valid, true);
  assert.strictEqual(validateUrl('spotify:').valid, true);

  // Malicious / Disallowed
  const badUrls = [
    'javascript:alert(1)',
    'data:text/html,<script>alert(1)</script>',
    'file:///C:/Windows/System32/cmd.exe',
    'vbscript:msgbox',
    'powershell:Start-Process',
    'ms-settings:privacy'
  ];

  for (const bad of badUrls) {
    const res = validateUrl(bad);
    assert.strictEqual(res.valid, false, `Should reject disallowed protocol: ${bad}`);
  }
});

test('Search Query Validation: Rejects null bytes and excessive length', () => {
  assert.strictEqual(validateSearchQuery('Valid search query 123').valid, true);
  assert.strictEqual(validateSearchQuery('query with "quotes" and & ampersand').valid, true); // Search queries are URI encoded, but check length/nulls
  assert.strictEqual(validateSearchQuery('query\0with null').valid, false);
  assert.strictEqual(validateSearchQuery('a'.repeat(501)).valid, false);
  assert.strictEqual(validateSearchQuery('').valid, false);
  assert.strictEqual(validateSearchQuery('   ').valid, false);
});

test('Type Input Validation: Validates payload schema safely', () => {
  // String payload
  const resStr = validateTypeInputPayload('Hello World');
  assert.strictEqual(resStr.valid, true);
  assert.strictEqual(resStr.text, 'Hello World');
  assert.strictEqual(resStr.pressEnter, false);

  // Object payload with enter
  const resObj = validateTypeInputPayload({ text: 'Hello', press_enter: true });
  assert.strictEqual(resObj.valid, true);
  assert.strictEqual(resObj.text, 'Hello');
  assert.strictEqual(resObj.pressEnter, true);

  // Object with enter alternate key
  const resObj2 = validateTypeInputPayload({ text: 'Enter only', enter: true });
  assert.strictEqual(resObj2.valid, true);
  assert.strictEqual(resObj2.pressEnter, true);

  // Rejects null bytes
  assert.strictEqual(validateTypeInputPayload('malicious\0text').valid, false);

  // Rejects excessive text
  assert.strictEqual(validateTypeInputPayload('x'.repeat(10001)).valid, false);

  // Rejects invalid types
  assert.strictEqual(validateTypeInputPayload(12345).valid, false);
  assert.strictEqual(validateTypeInputPayload(null).valid, false);
});

test('Type Input Validation (C2): Strictly blocks passwords, secrets, OTP codes, and payments', () => {
  // Passwords
  assert.strictEqual(validateTypeInputPayload('password: SuperSecret123').valid, false);
  assert.strictEqual(validateTypeInputPayload('My password is Pass123').valid, false);
  assert.strictEqual(validateTypeInputPayload({ text: 'secret = abcdef' }).valid, false);

  // OTP codes
  assert.strictEqual(validateTypeInputPayload('Your verification OTP is 492819').valid, false);
  assert.strictEqual(validateTypeInputPayload('Here is the 6-digit code: 123456').valid, false);
  assert.strictEqual(validateTypeInputPayload({ text: 'Enter auth code 987654' }).valid, false);

  // Credit card & Payments
  assert.strictEqual(validateTypeInputPayload('Visa card 4532 0152 8392 1029 CVV 123').valid, false);
  assert.strictEqual(validateTypeInputPayload('make payment for $500').valid, false);
  assert.strictEqual(validateTypeInputPayload('checkout now and send money').valid, false);

  // Normal safe text passes
  assert.strictEqual(validateTypeInputPayload('Hello, how are you doing today?').valid, true);
  assert.strictEqual(validateTypeInputPayload('Can you open Google Docs for me?').valid, true);
});

test('App Index Search (C2): findInstalledApp returns matches without shell execution', () => {
  const res = findInstalledApp('calc');
  assert.strictEqual(res.success, true);
  assert.ok(res.matches.length > 0);
  assert.strictEqual(res.matches[0].name, 'calc');

  // Search chrome
  const chromeRes = findInstalledApp('chrome');
  assert.strictEqual(chromeRes.success, true);
  assert.ok(chromeRes.matches.some(m => m.name.includes('chrome')));

  // Search non-existent app
  const missingRes = findInstalledApp('non_existent_app_xyz_123');
  assert.strictEqual(missingRes.success, true);
  assert.strictEqual(missingRes.count, 0);

  // Rejects malicious query
  const badRes = findInstalledApp('calc & dir');
  assert.strictEqual(badRes.success, false);
  assert.match(badRes.error, /forbidden shell characters/i);
});

test('Browser Launch (C2): Rejects unsupported browsers', async () => {
  // Disallowed browser
  const badBrowser = await openUrlWithBrowser('https://example.com', 'safari');
  assert.strictEqual(badBrowser.success, false);
  assert.match(badBrowser.error, /not supported/i);

  // Allowed browsers set
  assert.ok(ALLOWED_BROWSERS.has('default'));
  assert.ok(ALLOWED_BROWSERS.has('chrome'));
  assert.ok(ALLOWED_BROWSERS.has('edge'));
  assert.ok(ALLOWED_BROWSERS.has('firefox'));
});

test('Key Press Validation (C2): Only allows safe allowlisted keys', async () => {
  // Allowed combinations
  const validKeys = ['enter', 'tab', 'esc', 'ctrl+c', 'ctrl+v', 'alt+tab', 'f5'];
  for (const k of validKeys) {
    assert.ok(ALLOWED_KEY_COMBINATIONS.has(k), `Expected ${k} in ALLOWED_KEY_COMBINATIONS`);
  }

  // Disallowed keys
  const badKeyRes = await safePressKeys('ctrl+alt+del');
  assert.strictEqual(badKeyRes.success, false);
  assert.match(badKeyRes.error, /not allowlisted/i);

  const emptyKeyRes = await safePressKeys('');
  assert.strictEqual(emptyKeyRes.success, false);
});

test('Windows App Index (C2.5 Item 3): Typo-tolerant matching for antygravity, calclator, and chatgpy', () => {
  // 1. "antygravity" -> matches "antigravity" with high confidence
  const agRes = findInstalledApp('antygravity');
  assert.strictEqual(agRes.success, true);
  assert.strictEqual(agRes.confidence, 'high');
  assert.ok(agRes.topCandidate);
  assert.strictEqual(agRes.topCandidate.name, 'antigravity');
  assert.ok(agRes.candidates.length <= 3);

  // 2. "calclator" -> matches "calculator" with high confidence
  const calcRes = findInstalledApp('calclator');
  assert.strictEqual(calcRes.success, true);
  assert.strictEqual(calcRes.confidence, 'high');
  assert.ok(calcRes.topCandidate);
  assert.strictEqual(calcRes.topCandidate.name, 'calculator');

  // 3. "chatgpy" -> matches "chatgpt" with high confidence
  const gptRes = findInstalledApp('chatgpy');
  assert.strictEqual(gptRes.success, true);
  assert.strictEqual(gptRes.confidence, 'high');
  assert.ok(gptRes.topCandidate);
  assert.strictEqual(gptRes.topCandidate.name, 'chatgpt');
});

test('Windows App Index (C2.5 Item 3): openAppWithFallback never silently opens website without asking', async () => {
  const { openAppWithFallback } = require('../electron/command_security');

  // Unknown app without user confirmation -> asks user first, does NOT open website!
  const res = await openAppWithFallback('non_existent_fake_app_999', 'chrome', false);
  assert.strictEqual(res.success, false);
  assert.strictEqual(res.app_not_found, true);
  assert.strictEqual(res.offer_website, true);
  assert.ok(res.message.includes('Would you like me to open the website instead?'));
});

test('Process Verification (C2.8 Item 4): checkProcessRunning and verifyProcessAppeared', async () => {
  const { checkProcessRunning, verifyProcessAppeared } = require('../electron/command_security');

  // 1. Check running system process (explorer.exe is always running on Windows)
  const explorerPid = await checkProcessRunning('explorer.exe');
  assert.ok(explorerPid !== null && typeof explorerPid === 'number' && explorerPid > 0);

  // 2. Check non-existent process returns null
  const fakePid = await checkProcessRunning('non_existent_process_12345.exe');
  assert.strictEqual(fakePid, null);

  // 3. verifyProcessAppeared returns verified: true with pid for running process
  const verifyRunning = await verifyProcessAppeared(['explorer.exe'], 1000);
  assert.strictEqual(verifyRunning.verified, true);
  assert.strictEqual(verifyRunning.pid, explorerPid);

  // 4. verifyProcessAppeared times out and reports failure for non-existent process
  const verifyFake = await verifyProcessAppeared(['non_existent_process_12345.exe'], 600);
  assert.strictEqual(verifyFake.verified, false);
  assert.ok(verifyFake.error.includes('did not appear within'));
});

test('Desktop Screen Action: Validates coordinates and refuses unsafe typing / unknown actions', async () => {
  const { safeDesktopScreenAction } = require('../electron/command_security');

  const badCoord = await safeDesktopScreenAction({ action: 'click_point', x: -50, y: 100 });
  assert.strictEqual(badCoord.success, false);
  assert.match(badCoord.error, /Invalid screen coordinates/i);

  const badSecret = await safeDesktopScreenAction({ action: 'type_text', text: 'password: MySecret123' });
  assert.strictEqual(badSecret.success, false);

  const unknownAct = await safeDesktopScreenAction({ action: 'rm_rf_root' });
  assert.strictEqual(unknownAct.success, false);
  assert.match(unknownAct.error, /Unsupported desktop_screen_action/i);
});

test('Electron Main & Renderer JS Syntax + No Duplicate Declarations', () => {
  const fs = require('fs');
  const path = require('path');
  const { execFileSync } = require('child_process');
  const electronDir = path.join(__dirname, '..', 'electron');
  const jsFiles = fs.readdirSync(electronDir).filter((f) => f.endsWith('.js'));
  assert.ok(jsFiles.includes('main.js'));
  for (const file of jsFiles) {
    execFileSync(process.execPath, ['--check', path.join(electronDir, file)], { stdio: 'pipe' });
  }
  const mainSrc = fs.readFileSync(path.join(electronDir, 'main.js'), 'utf8');
  const declCount = mainSrc.split('let lastDesktopHeartbeatTime').length - 1;
  assert.strictEqual(declCount, 1, 'Expected exactly one declaration of lastDesktopHeartbeatTime in electron/main.js');
});

test('WinScreen/WinFocus PowerShell blocks have zero inline single-quote breaks & WebView guards native commands', async () => {
  const fs = require('fs');
  const path = require('path');
  const { safeDesktopScreenAction } = require('../electron/command_security');
  const secSrc = fs.readFileSync(path.join(__dirname, '..', 'electron', 'command_security.js'), 'utf8');
  assert.strictEqual(secSrc.includes("sb.Append(' ')"), false, 'Inline single quotes inside Add-Type break PowerShell parsing');

  const dumpRes = await safeDesktopScreenAction({ action: 'dump_tree' });
  assert.strictEqual(dumpRes.success, true);
  assert.ok(dumpRes.screen_width > 0);

  for (const rel of ['static/script.js', 'www/script.js']) {
    const s = fs.readFileSync(path.join(__dirname, '..', rel), 'utf8');
    assert.ok(s.includes('function hasNativeCommandDaemon()'), `${rel} missing hasNativeCommandDaemon`);
    assert.ok(s.includes('desktop_screen_action') && s.includes('accessibility_action'), `${rel} must guard native screen commands`);
  }

  const ovJs = fs.readFileSync(path.join(__dirname, '..', 'electron', 'overlay.js'), 'utf8');
  const ovCss = fs.readFileSync(path.join(__dirname, '..', 'electron', 'overlay.css'), 'utf8');
  const preloadJs = fs.readFileSync(path.join(__dirname, '..', 'electron', 'preload.js'), 'utf8');
  assert.ok(ovJs.includes('shouldAutoCloseAfterResponse'), 'overlay.js missing shouldAutoCloseAfterResponse');
  assert.ok(ovJs.includes('onCloseQuickChat') && ovJs.includes('onOverlayBlurred'), 'overlay.js missing outside-click / blur close hooks');
  assert.ok(ovJs.includes('lastQuickChatOpenAt') && ovJs.includes('reportBirdHitbox'), 'overlay.js missing blur race guard & hitbox sync');
  assert.ok(ovCss.includes('.overlay-body.quick-chat-active'), 'overlay.css missing quick-chat-active pointer-events rule');
  assert.ok(preloadJs.includes('onCloseQuickChat') && preloadJs.includes('onOpenQuickChat') && preloadJs.includes('reportBirdHitbox'), 'preload.js missing overlay IPC hooks');

  const mainJs = fs.readFileSync(path.join(__dirname, '..', 'electron', 'main.js'), 'utf8');
  assert.ok(mainJs.includes('ensureAutoStartInitialized') && mainJs.includes('getCursorScreenPoint'), 'main.js missing 24/7 auto-start & cursor hitbox monitor');
  assert.ok(secSrc.includes('selectAll') && secSrc.includes('foregroundTitleHint'), 'command_security.js missing single-spawn selectAll paste optimization');

  const capRes = await safeDesktopScreenAction({ action: 'capture_screen' });
  assert.strictEqual(capRes.success, true);
  assert.ok(capRes.base64 && capRes.base64.length > 1000, 'capture_screen must return valid base64 image');
});


