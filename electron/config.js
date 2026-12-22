// ========================================================
// SINBHA Desktop Configuration
// Single source of truth for backend URL and desktop settings.
// ========================================================

module.exports = {
  // Hosted backend URL (change here if you ever update your domain)
  BACKEND_URL: process.env.BACKEND_URL || 'https://sinbha-backend.onrender.com',

  // Application metadata
  APP_NAME: 'SINBHA',
  APP_ID: 'com.sinbha.desktop',

  // Reminder polling interval in seconds
  REMINDER_POLL_INTERVAL_SECONDS: 45,

  // Auto-updater check interval in milliseconds (4 hours)
  UPDATE_CHECK_INTERVAL_MS: 4 * 60 * 60 * 1000,

  // Version features for "What's New" popup
  WHATS_NEW: {
    '1.4.48': [
      '👁️ Fixed Chrome LeetCode & Multi-Tab Notepad UIA JSON control-character crash so live screen reading works smoothly across every window',
      '💻 Fixed Quick Text Bird multi-laptop targeting via exact source device_id and added native Gemini generateContent Vision OCR fallback',
      '🧪 Added visual post-Run LeetCode test verification and foreground overlay-window skip on active window checks'
    ],
    '1.4.47': [
      '👁️ Live Screen Reading Inside Chrome, Google Colab, VS Code & Editors: automatic ephemeral Vision OCR when UI trees only show toolbars, plus Document/Edit-first UIA capture',
      '🖱️ Visual Coordinate Clicking & Typing: SINBHA can now click buttons/cells, type code or searches, and scroll inside web pages and canvas apps with live verification',
      '🔒 Added automatic .env file privacy protection so secret credentials are never captured on screen'
    ],
    '1.4.46': [
      '🧠 Fixed "that command isn\'t supported on your phone" & screen snapshot errors by keeping accessibility_action & desktop_screen_action intact across heartbeats',
      '🌐 Fixed "Open Google" on Windows to launch https://www.google.com directly in your browser'
    ],
    '1.4.45': [
      '🧠 Fixed "that command isn\'t supported on your phone" & screen snapshot errors by keeping accessibility_action & desktop_screen_action intact across heartbeats',
      '🌐 Fixed "Open Google" on Windows to launch https://www.google.com directly in your browser'
    ],
    '1.4.44': [
      '🛠️ Fixed Windows Electron startup SyntaxError by consolidating duplicate lastDesktopHeartbeatTime declaration in electron/main.js'
    ],
    '1.4.43': [
      '🖼️ Fixed missing Pillow dependency & screen helper crash so "Read the screen" and "What are you seeing now?" inspect live UI smoothly',
      '⚡ Smart Fallback & Token Savings: pure greetings skip heavy tool schemas (zero 429 overload) and 429 errors now fail over immediately to Groq Key 2 / Gemini / OpenRouter',
      '🚀 Fast "Open WhatsApp" & "Open Google" routing on phone with exact Google App package targeting'
    ],
    '1.4.42': [
      '⚡ Fixed Render event-loop starvation & AI timeouts by offloading database/relay calls off the asyncio loop and caching token validation',
      '🔄 Cut redundant device polling & WebSocket DB writes by >90% (12s/10s WS safety sweeps + throttled 25s presence sync + unchanged app-list skip)',
      '📱 WebSocket-first Android command acknowledgements (open_settings, open_url, ring_phone, status) and fast deterministic app/settings launch routing'
    ],
    '1.4.41': [
      '🦜 24/7 Floating Quick Text Bird: persists independently of main activity with reboot/swipe recovery, user toggle, and network-aware reconnect',
      '💬 Fixed Quick Text Chat Box (Phone & Laptop): stays open indefinitely until you tap ✕; bird smoothly fades to semi-transparent within 5s after closing and restores immediately when reopened',
      '🎬 Landscape & Video Mode: automatically tucks closer to screen edge during fullscreen/landscape video playback with configurable edge distance',
      '🧠 General-Purpose Screen Intelligence & Coding Assistant: explains live screens & coding problems (Simple English & Telugu/Tenglish), gives hints, debugs, enters/tests Python code (pre-Submit gate), and runs fast local actions'
    ],
    '1.4.40': [
      '⚡ Major Speed Optimization: eliminated redundant 2nd AI round-trips on direct actions, added 30s session cache & background message saves on backend',
      '🚀 Faster Android Quick Text & Sync via persistent HTTP/2 OkHttp connection pooling (no repeated TLS handshakes)',
      '🏎️ Tighter prompt & Screen Agent budgets (`0.25s` step settle, compact screen context) for faster turn-by-turn phone & laptop automation'
    ],
    '1.4.39': [
      '✅ Full Main-App Parity inside Bird Quick Text (Phone & Laptop): interactive ✓ Confirm / ✕ Cancel cards for reminders, tasks, and Screen/WhatsApp/Gmail confirmations right inside the floating bubble',
      '⏰ Instant Reminder Scheduling: "after 1min", "in 1 min", etc. preserve due alerts cleanly and sync alarms immediately upon confirmation',
      '🤖 Turn-by-Turn Settings & Bluetooth UI Control: Android Accessibility ancestor/toggle state inspection + Windows non-cloaked UI Automation + ScreenSession context memory across turns'
    ],
    '1.4.38': [
      '🦜 Assistive Left-Edge Quetzal Bird (Phone & Laptop): tucks slightly into the left edge with gentle semi-transparency so watching videos is never disturbed',
      '💬 Tap/Click to pop out slightly and open Quick Text right beside the bird — auto-tucks back softly after ~5.5 seconds of inactivity',
      '✋ Fully movable overlay: drag the bird to any spot along your screen; reminders still fly cleanly out and return to your left perch on Done or Snooze'
    ],
    '1.4.37': [
      '🦜 Assistive Left-Edge Quetzal Bird (Phone & Laptop): tucks slightly into the left edge with gentle semi-transparency so watching videos is never disturbed',
      '💬 Tap/Click to pop out slightly and open Quick Text right beside the bird — auto-tucks back softly after ~5.5 seconds of inactivity',
      '✋ Fully movable overlay: drag the bird to any spot along your screen; reminders still fly cleanly out and return to your left perch on Done or Snooze'
    ],
    '1.4.36': [
      '🦜 Fixed Windows top-right Quetzal Quick-Text click handler so tapping the perched bird opens inline chat reliably',
      '📱 Fixed Android Quick-Chat timezone & cookie fallback so reminder times & chat replies work cleanly from the top-right bird'
    ],
    '1.4.35': [
      '🦜 Perched Quetzal Quick-Text on Windows & Phone top-right corner — tap the bird anytime to text SINBHA without opening the full app',
      '🕊️ Smooth curved reminder flight & return: reminders fly from the top-right perch and glide cleanly back when Done or Snoozed',
      '⚡ Instant Windows Laptop WebSocket relay + Turn-by-Turn Jarvis Text Skydive & Phone↔Laptop UI Automation across every app',
      '🌐 Updated 3D SINBHA Connectivity Globe website with smooth scroll-reveal animations'
    ],
    '1.4.34': [
      '🤖 Fixed "✓ Yes, proceed" confirmation cards so Phone Text Skydive, Draft WhatsApp Replies, and Screen Actions execute end-to-end when confirmed',
      '⚡ Fixed HTTP 400 fallback issues across Groq + Gemini tool schemas and accelerated Text Skydive multi-step UI accuracy',
      '🚀 Faster Android WebSocket acknowledgements & Windows desktop command pickup (non-blocking started status + 1s polling)'
    ],
    '1.4.33': [
      '⚡ Faster AI replies, signup, and login via async email dispatch, parallel Safe Data Vault reads, and persistent LLM connections',
      '📱 Native phone keyboard restored in Android app (full emoji bar, suggestions, and proper send key)',
      '📧 Reliable verification emails via Brevo HTTPS API with honest delivery status checks',
      '🌐 New 3D SINBHA website & Playground at sinbha.vercel.app with direct branded downloads'
    ],
    '1.4.32': [
      '🛡️ Full command parity across Windows & Android (type_text, send_note, find_installed_app, emergency_stop, get_device_status)',
      '🚀 Real background-aware Android launch route ladder (overlay, accessibility, full-screen intent, tap fallback)',
      '⚡ Automatic LLM failover (Groq Key 1/2 with GROQ_MODEL2 → Gemini Flash → OpenRouter) and STOP-before-AI safety',
      '🔒 Context-isolated What\'s New popup, Resend HTTPS email support, and auto-updater release artifacts fix'
    ],
    '1.1.2': [
      '🔔 High-priority loud sound & vibration alerts for Android reminders (even when locked or app is closed)',
      '⚡ Persistent 24h cross-device action queue (actions execute automatically as soon as device is active/connected)',
      '📱 Typo-tolerant app launcher & real-time connection status across phone and laptop',
      '🕊️ Smart screen-wake lock: lights up phone screen to show due reminders immediately'
    ],
    '1.1.0': [
      '⚡ Omnipresent Cross-Device Agent (Control phone from laptop & laptop from phone)',
      '📱 Remote native app launching (WhatsApp, YouTube, Spotify, Gmail, Chrome, etc.)',
      '🔒 Remote workstation locking and battery telemetry status',
      '📬 Cross-device notification and message reading companion',
      '🌐 Autonomous intelligent web search with zero-failure fallback'
    ],
    '1.0.1': [
      '✨ Fixed natural language reminder parsing & regional date formats',
      '🕊️ Instant desktop bird flight notification on due tasks',
      '☁️ High-speed direct connection to Render cloud backend',
      '🔄 Automatic background updates & seamless upgrade delivery'
    ],
    '1.0.0': [
      '🐘 Initial desktop release connected to cloud backend',
      '🕊️ Transparent desktop bird companion with reminder flights',
      '💬 Instant AI chat with habit & task intelligence',
      '🔒 Secure cloud synchronization & zero-knowledge database storage',
      '⚡ Per-user silent install with automatic desktop shortcut'
    ]
  }
};
