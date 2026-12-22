const { contextBridge, ipcRenderer } = require('electron');

contextBridge.exposeInMainWorld('electronAPI', {
  // Mouse click-through & quick-chat focus control
  setIgnoreMouseEvents: (ignore, options) => {
    ipcRenderer.send('set-ignore-mouse-events', ignore, options);
  },
  setOverlayFocusable: (focusable) => ipcRenderer.invoke('set-overlay-focusable', focusable),
  sendQuickChat: (message) => ipcRenderer.invoke('send-quick-chat', message),
  confirmTaskProposal: (payload) => ipcRenderer.invoke('confirm-task-proposal', payload),
  cancelTaskProposal: () => ipcRenderer.invoke('cancel-task-proposal'),
  confirmAction: (action) => ipcRenderer.invoke('confirm-action', action),
  syncDesktopReminders: () => ipcRenderer.invoke('sync-desktop-reminders'),

  // Bird reminder events
  onShowBird: (callback) => {
    ipcRenderer.on('show-bird', (_event, data) => callback(data));
  },
  onHideBird: (callback) => {
    ipcRenderer.on('hide-bird', () => callback());
  },
  onVideoPlaybackMode: (callback) => {
    ipcRenderer.on('video-playback-mode', (_event, data) => callback(data));
  },
  onScreenAgentState: (callback) => {
    ipcRenderer.on('screen-agent-state', (_event, state) => callback(state));
  },
  onCloseQuickChat: (callback) => {
    ipcRenderer.on('close-quick-chat', () => callback());
  },
  onOpenQuickChat: (callback) => {
    ipcRenderer.on('open-quick-chat', () => callback());
  },
  onOverlayBlurred: (callback) => {
    ipcRenderer.on('overlay-blurred', () => callback());
  },
  reportBirdHitbox: (rect) => {
    ipcRenderer.send('report-bird-hitbox', rect);
  },
  triggerEmergencyStop: () => ipcRenderer.invoke('trigger-emergency-stop'),

  // Actions from overlay
  markTaskDone: (taskId) => ipcRenderer.invoke('mark-task-done', taskId),
  snoozeReminder: (taskId, minutes, taskTitle) => ipcRenderer.invoke('snooze-reminder', taskId, minutes, taskTitle),
  openChatWindow: () => ipcRenderer.send('open-chat-window'),
  dismissBird: () => ipcRenderer.send('dismiss-bird'),
  birdDeparted: () => ipcRenderer.send('bird-departed'),

  // Settings & Status
  getComputerName: () => ipcRenderer.invoke('get-computer-name'),
  getAppStatus: () => ipcRenderer.invoke('get-app-status'),
  setDnd: (enabled) => ipcRenderer.invoke('set-dnd', enabled),
  setStartWithWindows: (enabled) => ipcRenderer.invoke('set-start-with-windows', enabled),

  // Step 16b: Native Device Commands
  showNotification: (title, body) => ipcRenderer.send('show-device-notification', { title, body }),
  showConfirmDialog: (options) => ipcRenderer.invoke('show-confirm-dialog', options),
  startAlarmRing: (sender) => ipcRenderer.send('start-alarm-ring', sender),
  stopAlarmRing: () => ipcRenderer.send('stop-alarm-ring'),

  // Step 16c & C2.9 & C2.11: Cross-Device App Launcher, Trace & Hardware Control
  getDeviceId: () => ipcRenderer.invoke('get-device-id'),
  getCommandTrace: () => ipcRenderer.invoke('get-command-trace'),
  getInstalledApps: () => ipcRenderer.invoke('get-installed-apps'),
  launchDesktopApp: (appName) => ipcRenderer.invoke('launch-desktop-app', appName),
  typeInput: (payload) => ipcRenderer.invoke('type-input', payload),
  lockWorkstation: () => ipcRenderer.invoke('lock-workstation'),
  getDesktopBattery: () => ipcRenderer.invoke('get-desktop-battery'),

  // What's New popup (safe context-isolated IPC)
  onWhatsNewData: (callback) => {
    ipcRenderer.on('whats-new-data', (_event, data) => callback(data));
  },

  // Backend connection control & Local presentation switch
  switchBackendUrl: (url) => ipcRenderer.invoke('switch-backend-url', url)
});
