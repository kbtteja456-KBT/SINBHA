package com.sinbha.app

import android.app.AlarmManager
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.graphics.Color
import android.net.ConnectivityManager
import android.net.Network
import android.net.NetworkCapabilities
import android.net.NetworkRequest
import android.os.Build
import android.os.IBinder
import android.os.PowerManager
import android.os.SystemClock
import android.provider.Settings
import androidx.core.app.NotificationCompat
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import org.json.JSONArray
import org.json.JSONObject
import java.util.UUID
import java.util.concurrent.TimeUnit

/**
 * Persistent Foreground Service that keeps Android Companion connected to the SINBHA
 * device mesh even when swiped away from recent apps or screen is locked.
 *
 * Step C2.6:
 * - Uses native OkHttp WebSocket with exponential reconnect & ping/pong keepalive
 * - Polling loop as reliable fallback
 * - Correct Android 14/15 foregroundServiceType (dataSync)
 * - Reports full command lifecycle (received, started, succeeded, failed, needs_tap)
 * - OnePlus / Oppo Android 15 robustness (START_STICKY, boot restart)
 */
class SinbhaCompanionService : Service() {

    private val serviceScope = CoroutineScope(Dispatchers.IO + SupervisorJob())
    private lateinit var prefs: PreferencesManager
    private lateinit var apiClient: SinbhaApiClient

    private var okHttpClient: OkHttpClient? = null
    private var webSocket: WebSocket? = null
    @Volatile
    private var isWsConnecting = false
    @Volatile
    private var isWsConnectingStartedAt = 0L
    @Volatile
    private var activeWebSocketOpen = false
    private var reconnectAttempts = 0
    @Volatile
    private var lastCommandReceivedAt = 0L
    private var connectivityCallback: ConnectivityManager.NetworkCallback? = null
    private val processedCommandIds = java.util.Collections.synchronizedSet(LinkedHashSet<String>())

    companion object {
        const val PERSISTENT_CHANNEL_ID = "sinbha_companion_persistent_channel"
        const val PERSISTENT_NOTIF_ID = 2002

        val SUPPORTED_TOOLS = listOf(
            "open_app",
            "open_url",
            "open_settings",
            "type_text",
            "type_input",
            "press_keys",
            "call_contact",
            "send_note",
            "ring_phone",
            "sync_tasks",
            "emergency_stop",
            "get_device_status",
            "android_screen_task",
            "accessibility_action",
            "get_notifications",
            "get_inbox",
            "volume_control",
            "close_app"
        )

        // Step C2.9 Item 1: Command trace buffer (max 50 items)
        private val commandTraceBuffer = java.util.concurrent.CopyOnWriteArrayList<JSONObject>()

        fun recordCommandTrace(cmdId: String, type: String, handler: String, resultOrError: String, timeReceived: String, timeSent: String) {
            val trace = JSONObject().apply {
                put("command_id", cmdId)
                put("type", type)
                put("handler", handler)
                put("result", resultOrError)
                put("time_received", timeReceived)
                put("time_sent", timeSent)
            }
            commandTraceBuffer.add(0, trace)
            while (commandTraceBuffer.size > 50) {
                commandTraceBuffer.removeAt(commandTraceBuffer.size - 1)
            }
        }

        fun getCommandTrace(): List<JSONObject> = commandTraceBuffer.toList()

        fun start(context: Context) {
            val intent = Intent(context, SinbhaCompanionService::class.java)
            try {
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                    context.startForegroundService(intent)
                } else {
                    context.startService(intent)
                }
            } catch (e: Exception) {
                e.printStackTrace()
            }
        }

        /**
         * Step C2.12: Truthfully checks Android accessibility service state:
         * - "enabled": service is connected and running.
         * - "blocked_by_restricted_settings": blocked by Android 13+ sideload restrictions.
         * - "disabled": installed but not turned on in Accessibility settings.
         * - "missing": service component not found in manifest/package.
         */
        fun getAccessibilityStatus(context: Context): String {
            if (SinbhaAccessibilityService.isRunning()) {
                return "enabled"
            }

            // Check if blocked by Android 13+ restricted settings (API >= 33)
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
                try {
                    val appOps = context.getSystemService(Context.APP_OPS_SERVICE) as? android.app.AppOpsManager
                    if (appOps != null) {
                        val mode = appOps.unsafeCheckOpNoThrow(
                            "android:access_restricted_settings",
                            android.os.Process.myUid(),
                            context.packageName
                        )
                        if (mode == android.app.AppOpsManager.MODE_IGNORED) {
                            return "blocked_by_restricted_settings"
                        }
                    }
                } catch (ignored: Exception) {}
            }

            val intent = Intent("android.accessibilityservice.AccessibilityService")
            intent.setPackage(context.packageName)
            val services = context.packageManager.queryIntentServices(intent, 0)
            if (services.isEmpty()) {
                return "missing"
            }

            return "disabled"
        }

        fun getAccessibilityGuidance(status: String): String {
            return when (status) {
                "blocked_by_restricted_settings" ->
                    "Accessibility is blocked by Android restricted settings. Go to Settings -> Apps -> SINBHA -> tap ⋮ (top-right) -> tap 'Allow restricted settings', then turn on SINBHA in Settings -> Accessibility."
                "disabled" ->
                    "SINBHA Screen Agent is turned off. Open Phone Settings -> Accessibility -> Installed apps -> SINBHA Screen Agent and turn it on."
                "missing" ->
                    "The screen accessibility service is not available on this phone build."
                else ->
                    "Accessibility service is ready."
            }
        }
    }

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onCreate() {
        super.onCreate()
        prefs = PreferencesManager(this)
        apiClient = SinbhaApiClient(this)
        activeWebSocketOpen = false
        isWsConnecting = false
        prefs.wsConnected = false

        createNotificationChannel()

        // Android 14 & 15: Correct ServiceInfo foregroundServiceType
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            startForeground(
                PERSISTENT_NOTIF_ID,
                buildForegroundNotification(),
                ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC
            )
        } else {
            startForeground(PERSISTENT_NOTIF_ID, buildForegroundNotification())
        }

        initOkHttp()
        registerNetworkRecoveryCallback()
        startWebSocketConnection()
        startPollingLoop()
        ensureOverlayBirdAliveIfEnabled()
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        ensureOverlayBirdAliveIfEnabled()
        // Return START_STICKY to guarantee restart if killed by OS
        return START_STICKY
    }

    override fun onTaskRemoved(rootIntent: Intent?) {
        super.onTaskRemoved(rootIntent)
        try {
            val am = getSystemService(Context.ALARM_SERVICE) as? AlarmManager ?: return
            val restartIntent = Intent(applicationContext, SinbhaCompanionService::class.java)
            val pi = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                PendingIntent.getForegroundService(
                    applicationContext,
                    2092,
                    restartIntent,
                    PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
                )
            } else {
                PendingIntent.getService(
                    applicationContext,
                    2092,
                    restartIntent,
                    PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
                )
            }
            am.set(AlarmManager.ELAPSED_REALTIME_WAKEUP, SystemClock.elapsedRealtime() + 1500L, pi)
        } catch (_: Exception) {}
    }

    override fun onDestroy() {
        super.onDestroy()
        activeWebSocketOpen = false
        isWsConnecting = false
        prefs.wsConnected = false
        unregisterNetworkRecoveryCallback()
        try {
            webSocket?.close(1000, "Service destroyed")
        } catch (e: Exception) {}
        serviceScope.cancel()
    }

    private fun ensureOverlayBirdAliveIfEnabled() {
        try {
            val canOverlay = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.M) {
                Settings.canDrawOverlays(applicationContext)
            } else {
                true
            }
            if (prefs.isBirdOverlayEnabled && canOverlay && !OverlayBirdService.isServiceRunning) {
                OverlayBirdService.startIdle(applicationContext)
            }
        } catch (_: Exception) {}
    }

    private fun registerNetworkRecoveryCallback() {
        try {
            val cm = getSystemService(Context.CONNECTIVITY_SERVICE) as? ConnectivityManager ?: return
            val req = NetworkRequest.Builder()
                .addCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET)
                .build()
            val cb = object : ConnectivityManager.NetworkCallback() {
                override fun onAvailable(network: Network) {
                    reconnectAttempts = 0
                    val token = prefs.commandToken ?: prefs.sessionToken
                    if (!token.isNullOrEmpty() && (!activeWebSocketOpen || webSocket == null) && !isWsConnecting) {
                        serviceScope.launch {
                            delay(250L)
                            connectWebSocket(token)
                        }
                    }
                }
            }
            connectivityCallback = cb
            cm.registerNetworkCallback(req, cb)
        } catch (_: Exception) {}
    }

    private fun unregisterNetworkRecoveryCallback() {
        try {
            val cm = getSystemService(Context.CONNECTIVITY_SERVICE) as? ConnectivityManager ?: return
            connectivityCallback?.let { cm.unregisterNetworkCallback(it) }
            connectivityCallback = null
        } catch (_: Exception) {}
    }

    private fun createNotificationChannel() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            val nm = getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
            val channel = NotificationChannel(
                PERSISTENT_CHANNEL_ID,
                "SINBHA Companion Sync",
                NotificationManager.IMPORTANCE_LOW
            ).apply {
                description = "Keeps device commands & reminders synced across your phone and laptop"
                setShowBadge(false)
            }
            nm.createNotificationChannel(channel)
        }
    }

    private fun buildForegroundNotification(): Notification {
        val launchIntent = packageManager.getLaunchIntentForPackage(packageName)?.apply {
            flags = Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_SINGLE_TOP
        }
        val pi = PendingIntent.getActivity(
            this,
            PERSISTENT_NOTIF_ID,
            launchIntent,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
        )

        return NotificationCompat.Builder(this, PERSISTENT_CHANNEL_ID)
            .setSmallIcon(R.mipmap.ic_launcher)
            .setContentTitle("SINBHA Companion Connected 🌸")
            .setContentText("Listening for phone & laptop commands in background")
            .setPriority(NotificationCompat.PRIORITY_LOW)
            .setCategory(NotificationCompat.CATEGORY_SERVICE)
            .setOngoing(true)
            .setContentIntent(pi)
            .build()
    }

    private fun initOkHttp() {
        okHttpClient = OkHttpClient.Builder()
            .pingInterval(15, TimeUnit.SECONDS)
            .connectTimeout(10, TimeUnit.SECONDS)
            .readTimeout(0, TimeUnit.SECONDS) // Infinite read timeout for long-lived WebSocket
            .build()
    }

    private fun ensureDeviceId(): String {
        var deviceId = prefs.deviceId
        if (deviceId.isNullOrEmpty()) {
            val androidId = Settings.Secure.getString(contentResolver, Settings.Secure.ANDROID_ID)
            deviceId = "android_" + (androidId ?: UUID.randomUUID().toString().substring(0, 8))
            prefs.deviceId = deviceId
        }
        return deviceId
    }

    private fun startWebSocketConnection() {
        serviceScope.launch {
            while (isActive) {
                val token = prefs.commandToken ?: prefs.sessionToken
                if (isWsConnecting && (System.currentTimeMillis() - isWsConnectingStartedAt) > 15_000L) {
                    isWsConnecting = false
                }
                if (!token.isNullOrEmpty() && (!activeWebSocketOpen || webSocket == null) && !isWsConnecting) {
                    connectWebSocket(token)
                }
                delay(5000L)
            }
        }
    }

    private fun connectWebSocket(token: String) {
        val client = okHttpClient ?: return
        isWsConnecting = true
        isWsConnectingStartedAt = System.currentTimeMillis()
        try { webSocket?.cancel() } catch (_: Exception) {}

        val deviceId = ensureDeviceId()
        val manufacturer = Build.MANUFACTURER.replaceFirstChar { if (it.isLowerCase()) it.titlecase(java.util.Locale.ROOT) else it.toString() }
        val model = Build.MODEL
        val phoneModel = if (model.startsWith(manufacturer, ignoreCase = true)) model else "$manufacturer $model"

        // Step 1C Item 4: Register device declaring platform and friendly phone model
        serviceScope.launch {
            try {
                apiClient.registerDevice(deviceId, phoneModel, "android")
            } catch (e: Exception) {}
        }

        val backend = prefs.backendUrl
        val wsBase = backend.replace("https://", "wss://").replace("http://", "ws://")
        val encodedVer = java.net.URLEncoder.encode(BuildConfig.VERSION_NAME, "UTF-8")
        val wsUrl = "$wsBase/api/ws/devices?token=$token&device_id=$deviceId&platform=android&version=$encodedVer"

        val request = Request.Builder()
            .url(wsUrl)
            .addHeader("Cookie", "sinbha_session=$token")
            .addHeader("X-Client-Version", BuildConfig.VERSION_NAME)
            .build()

        webSocket = client.newWebSocket(request, object : WebSocketListener() {
            override fun onOpen(ws: WebSocket, response: Response) {
                isWsConnecting = false
                reconnectAttempts = 0
                activeWebSocketOpen = true
                prefs.wsConnected = true
                prefs.lastWsError = null

                // Send immediate auth frame to ensure session validity
                try {
                    val authPayload = JSONObject().apply {
                        put("type", "auth")
                        put("token", token)
                        put("device_id", deviceId)
                        put("version", BuildConfig.VERSION_NAME)
                        put("client_version", BuildConfig.VERSION_NAME)
                    }
                    ws.send(authPayload.toString())
                } catch (e: Exception) {}

                // Send capability handshake with installed apps
                serviceScope.launch {
                    try {
                        val installedAppsList = SinbhaAppLauncher.getInstalledApps(applicationContext)
                        val appsArr = JSONArray()
                        for (app in installedAppsList) {
                            appsArr.put(JSONObject().apply {
                                put("name", app["name"])
                                put("package", app["package"])
                            })
                        }
                        val toolsArr = JSONArray().apply {
                            for (t in SUPPORTED_TOOLS) {
                                put(t)
                            }
                        }
                        val accStatus = getAccessibilityStatus(applicationContext)
                        val handshake = JSONObject().apply {
                            put("type", "device_status")
                            put("platform", "android")
                            put("version", BuildConfig.VERSION_NAME)
                            put("supported_tools", toolsArr)
                            put("installed_apps", appsArr)
                            put("accessibility_status", accStatus)
                        }
                        ws.send(handshake.toString())
                    } catch (e: Exception) {
                        e.printStackTrace()
                    }
                }

                // WebSocket Keepalive Loop (20s ping to survive reverse proxy timeouts)
                serviceScope.launch {
                    while (activeWebSocketOpen && webSocket === ws) {
                        delay(20_000L)
                        try {
                            ws.send(JSONObject().apply { put("type", "ping") }.toString())
                        } catch (e: Exception) {}
                    }
                }
            }

            override fun onMessage(ws: WebSocket, text: String) {
                try {
                    val msg = JSONObject(text)
                    val rawType = msg.optString("type")
                    val type = if (rawType == "remote_command") msg.optString("command_type", rawType) else rawType
                    if (type in listOf("open_app", "open_url", "open_settings", "type_text", "type_input", "press_keys", "call_contact", "ring_phone", "send_note", "emergency_stop", "get_device_status", "accessibility_action", "android_screen_task", "get_notifications", "get_inbox")) {
                        serviceScope.launch {
                            executeAndReportCommand(msg)
                        }
                    }
                } catch (e: Exception) {
                    e.printStackTrace()
                }
            }

            override fun onClosing(ws: WebSocket, code: Int, reason: String) {
                if (webSocket === ws) {
                    activeWebSocketOpen = false
                    prefs.wsConnected = false
                }
                ws.close(1000, "Normal closure")
            }

            override fun onClosed(ws: WebSocket, code: Int, reason: String) {
                if (webSocket === ws) {
                    activeWebSocketOpen = false
                    prefs.wsConnected = false
                    isWsConnecting = false
                    val msg = "WebSocket closed code=$code reason=$reason"
                    prefs.lastWsError = msg
                    android.util.Log.i("SinbhaWS", msg)
                    scheduleWsReconnect()
                }
            }

            override fun onFailure(ws: WebSocket, t: Throwable, response: Response?) {
                if (webSocket === ws || webSocket == null) {
                    activeWebSocketOpen = false
                    prefs.wsConnected = false
                    isWsConnecting = false
                    val code = response?.code ?: -1
                    val err = "WebSocket failure code=$code error=${t.message ?: "unknown"}"
                    prefs.lastWsError = err
                    android.util.Log.e("SinbhaWS", err, t)
                    scheduleWsReconnect()
                }
            }
        })
    }

    private fun scheduleWsReconnect() {
        serviceScope.launch {
            reconnectAttempts++
            // Exponential backoff: 1s, 2s, 4s, 8s, up to 30s
            val backoffMs = minOf(1000L * (1 shl minOf(reconnectAttempts, 5)), 30_000L)
            delay(backoffMs)
            val token = prefs.commandToken ?: prefs.sessionToken
            if (!token.isNullOrEmpty() && (!activeWebSocketOpen || webSocket == null) && !isWsConnecting) {
                connectWebSocket(token)
            }
        }
    }

    private fun sendWsStatus(commandId: String, status: String, result: JSONObject? = null, error: String? = null) {
        try {
            if (activeWebSocketOpen && webSocket != null) {
                val nowIso = java.text.SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ss.SSS'Z'", java.util.Locale.US).apply {
                    timeZone = java.util.TimeZone.getTimeZone("UTC")
                }.format(java.util.Date())
                val payload = JSONObject().apply {
                    put("type", "command_status")
                    put("command_id", commandId)
                    put("status", status)
                    put("client_timestamp", nowIso)
                    if (result != null) put("result", result)
                    if (!error.isNullOrBlank()) put("error", error)
                }
                webSocket?.send(payload.toString())
            }
        } catch (e: Exception) {}
    }

    private fun startPollingLoop() {
        serviceScope.launch {
            var lastAlarmSyncTime = 0L
            var lastHeartbeatTime = 0L

            while (isActive) {
                try {
                    val token = prefs.commandToken ?: prefs.sessionToken
                    if (!token.isNullOrEmpty()) {
                        val deviceId = ensureDeviceId()

                        // Poll for pending remote commands as fallback
                        val commands = apiClient.fetchPendingCommands(deviceId)
                        for (cmd in commands) {
                            executeAndReportCommand(cmd)
                        }

                        val now = System.currentTimeMillis()

                        // Periodically report heartbeat and presence (every 60s)
                        if (now - lastHeartbeatTime > 60_000L) {
                            lastHeartbeatTime = now
                            try {
                                val bm = getSystemService(Context.BATTERY_SERVICE) as? android.os.BatteryManager
                                val batLevel = bm?.getIntProperty(android.os.BatteryManager.BATTERY_PROPERTY_CAPACITY) ?: 100
                                apiClient.sendHeartbeat(deviceId, battery = batLevel)
                            } catch (e: Exception) {}
                        }

                        // Periodically verify 24/7 bird overlay health if enabled & screen awake (every 60s)
                        if (now - lastAlarmSyncTime > 60_000L) {
                            lastAlarmSyncTime = now
                            ensureOverlayBirdAliveIfEnabled()
                            try {
                                AlarmScheduler.syncAndScheduleUpcoming(applicationContext)
                            } catch (e: Exception) {}
                        }
                    }
                } catch (e: Exception) {
                    prefs.lastError = e.message
                }

                // Adaptive polling: fast 400ms during active screen/multi-step tasks so sequential steps never stall 8-10s
                val inActiveTask = (System.currentTimeMillis() - lastCommandReceivedAt) < 35_000L
                val wsAlive = activeWebSocketOpen && webSocket != null
                val pollDelay = when {
                    inActiveTask -> 400L
                    !wsAlive -> 1200L
                    else -> 5000L
                }
                delay(pollDelay)
            }
        }
    }

    /**
     * Step M1+M2 Item 3: Android launch verification.
     * Waits up to 2.0s for accessibility service window-state change or foreground package.
     * Returns true only if verified; otherwise returns false (sent_not_verified).
     */
    private suspend fun verifyLaunchSuccess(targetPackage: String?, launchTime: Long): Boolean {
        // If accessibility service is not running, we cannot verify window appearance truthfully
        if (!SinbhaAccessibilityService.isRunning()) {
            return false
        }

        // Poll for window state change OR active foreground package for up to 2800ms
        val startTime = System.currentTimeMillis()
        while (System.currentTimeMillis() - startTime < 2800L) {
            val (lastPkg, lastTime) = SinbhaAccessibilityService.getLastWindowStateChange()
            val curPkg = SinbhaAccessibilityService.instance?.getCurrentPackageName() ?: ""
            val checkPkg = if (lastTime >= launchTime && lastPkg.isNotBlank()) lastPkg else curPkg
            if (checkPkg.isNotBlank()) {
                if (targetPackage == null ||
                    checkPkg.equals(targetPackage, ignoreCase = true) ||
                    checkPkg.contains(targetPackage, ignoreCase = true) ||
                    ((targetPackage.contains("files", ignoreCase = true) || targetPackage.contains("filemanager", ignoreCase = true) || targetPackage.contains("documentsui", ignoreCase = true)) &&
                        (checkPkg.contains("files", ignoreCase = true) || checkPkg.contains("filemanager", ignoreCase = true) || checkPkg.contains("documentsui", ignoreCase = true))) ||
                    (targetPackage == "settings" && !checkPkg.equals(applicationContext.packageName, ignoreCase = true) && !checkPkg.contains("launcher", ignoreCase = true))
                ) {
                    return true
                }
            }
            delay(100L)
        }
        return false
    }

    /**
     * Step C2.6 & C2.7 Item 1: Reports full lifecycle of every command to /api/devices/command-status
     * (received, started, succeeded, failed, needs_tap) with real results and exact reasons.
     * Uses WakeLock, retries, and idempotent command tracking so reports survive backgrounding.
     */
    private suspend fun executeAndReportCommand(cmd: JSONObject) {
        val cmdId = cmd.optString("command_id").takeIf { it.isNotBlank() }
            ?: cmd.optString("id").takeIf { it.isNotBlank() } ?: return

        // Step C2.7 Item 1: Idempotent command processing
        if (processedCommandIds.contains(cmdId)) {
            return
        }
        processedCommandIds.add(cmdId)
        if (processedCommandIds.size > 200) {
            val it = processedCommandIds.iterator()
            if (it.hasNext()) {
                it.next()
                it.remove()
            }
        }

        // Step C2.7 Item 3: Unwrap legacy 'remote_command' envelopes
        lastCommandReceivedAt = System.currentTimeMillis()
        val rawType = cmd.optString("type")
        val type = if (rawType == "remote_command") cmd.optString("command_type", rawType) else rawType
        val payload = cmd.optJSONObject("payload") ?: JSONObject()
        val sender = cmd.optString("sender_name", "Paired Companion")

        val timeReceived = java.text.SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ss.SSS'Z'", java.util.Locale.US).apply { timeZone = java.util.TimeZone.getTimeZone("UTC") }.format(java.util.Date())
        var handlerRan = "android:SinbhaCompanionService"
        var finalOutcome = "started"

        // Step C2.7 Item 1: Short WakeLock so execution survives when another app takes the screen
        val pm = getSystemService(Context.POWER_SERVICE) as? PowerManager
        val wakeLock = pm?.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "sinbha:command_execution")
        wakeLock?.acquire(15_000L) // 15 seconds max

        try {
            // 1. Report "received" and "started" asynchronously so network HTTP latency does not delay app launch
            serviceScope.launch {
                apiClient.reportCommandStatus(cmdId, "received")
            }
            sendWsStatus(cmdId, "received")

            serviceScope.launch {
                apiClient.reportCommandStatus(cmdId, "started")
            }
            sendWsStatus(cmdId, "started")

            // 3. Execute command and report result
            when (type) {
                "open_app" -> {
                    handlerRan = "android:SinbhaAppLauncher"
                    val launchTime = System.currentTimeMillis()
                    val launchResult = SinbhaAppLauncher.launchFromPayload(applicationContext, payload)
                    if (launchResult.success) {
                        // Step M1+M2: Verify launch via window-state change or accessibility service
                        val verified = verifyLaunchSuccess(launchResult.packageName, launchTime)
                        finalOutcome = if (verified) "succeeded" else "sent_not_verified"
                        val resObj = JSONObject().apply {
                            put("app", launchResult.app)
                            put("package", launchResult.packageName ?: "")
                            put("method", launchResult.method ?: "direct_start")
                            put("route", launchResult.method ?: "direct_start")
                            put("verified", verified)
                            put("status", finalOutcome)
                        }
                        sendWsStatus(cmdId, finalOutcome, result = resObj)
                        if (!apiClient.reportCommandStatus(cmdId, finalOutcome, result = resObj)) {
                            delay(180L)
                            apiClient.reportCommandStatus(cmdId, finalOutcome, result = resObj)
                        }
                    } else if (launchResult.needsTap) {
                        finalOutcome = "needs_tap"
                        val resObj = JSONObject().apply {
                            put("app", launchResult.app)
                            put("package", launchResult.packageName ?: "")
                            put("needs_tap", true)
                            put("route", "needs_tap")
                            put("status", "needs_tap")
                            put("reason", "background launch blocked by Android OS")
                        }
                        val err = launchResult.error ?: "needs a tap"
                        sendWsStatus(cmdId, "needs_tap", result = resObj, error = err)
                        if (!apiClient.reportCommandStatus(cmdId, "needs_tap", result = resObj, error = err)) {
                            delay(180L)
                            apiClient.reportCommandStatus(cmdId, "needs_tap", result = resObj, error = err)
                        }
                    } else {
                        val isNotInstalled = launchResult.status == "not_installed" ||
                                              launchResult.error?.contains("not installed", ignoreCase = true) == true ||
                                              launchResult.error?.contains("not found", ignoreCase = true) == true ||
                                              launchResult.error?.contains("No installed app", ignoreCase = true) == true
                        finalOutcome = if (isNotInstalled) "not_installed" else "failed"
                        val err = launchResult.error ?: "App '${launchResult.app}' is not installed on this Android device."
                        val candArr = org.json.JSONArray()
                        for (c in launchResult.candidates) {
                            candArr.put(c)
                        }
                        val resObj = JSONObject().apply {
                            put("app", launchResult.app)
                            put("status", finalOutcome)
                            put("error", err)
                            if (candArr.length() > 0) {
                                put("candidates", candArr)
                            }
                        }
                        sendWsStatus(cmdId, finalOutcome, result = resObj, error = err)
                        serviceScope.launch { apiClient.reportCommandStatus(cmdId, finalOutcome, result = resObj, error = err) }
                    }
                }
                "open_url" -> {
                    handlerRan = "android:SinbhaAppLauncher"
                    val launchTime = System.currentTimeMillis()
                    val urlStr = payload.optString("url")
                    val launchResult = SinbhaAppLauncher.launchFromPayload(applicationContext, JSONObject().apply {
                        put("url", urlStr)
                    })
                    if (launchResult.success) {
                        val verified = verifyLaunchSuccess(null, launchTime)
                        finalOutcome = if (verified) "succeeded" else "sent_not_verified"
                        val resObj = JSONObject().apply {
                            put("url", urlStr)
                            put("method", launchResult.method ?: "browser_launch")
                            put("route", launchResult.method ?: "browser_launch")
                            put("verified", verified)
                            put("status", finalOutcome)
                        }
                        sendWsStatus(cmdId, finalOutcome, result = resObj)
                        serviceScope.launch { apiClient.reportCommandStatus(cmdId, finalOutcome, result = resObj) }
                    } else if (launchResult.needsTap) {
                        finalOutcome = "needs_tap"
                        val resObj = JSONObject().apply {
                            put("url", urlStr)
                            put("needs_tap", true)
                            put("route", "needs_tap")
                            put("status", "needs_tap")
                        }
                        sendWsStatus(cmdId, "needs_tap", result = resObj, error = "needs a tap")
                        serviceScope.launch { apiClient.reportCommandStatus(cmdId, "needs_tap", result = resObj, error = "needs a tap") }
                    } else {
                        finalOutcome = "failed"
                        val err = launchResult.error ?: "Failed to open URL"
                        sendWsStatus(cmdId, "failed", error = err)
                        serviceScope.launch { apiClient.reportCommandStatus(cmdId, "failed", error = err) }
                    }
                }
                "open_settings" -> {
                    handlerRan = "android:SinbhaAppLauncher.openSettingsPage"
                    val launchTime = System.currentTimeMillis()
                    val pageStr = payload.optString("page", payload.optString("target", payload.optString("app", "settings")))
                    val launchResult = SinbhaAppLauncher.openSettingsPage(applicationContext, pageStr)
                    if (launchResult.success) {
                        var verified = verifyLaunchSuccess("settings", launchTime)
                        if (launchResult.method == "settings_intent_fallback" && !pageStr.equals("settings", ignoreCase = true)) {
                            val accSvc = SinbhaAccessibilityService.instance
                            if (accSvc != null) {
                                delay(350L)
                                val tapRes = accSvc.tapElement(pageStr)
                                if (tapRes.optBoolean("success", false)) {
                                    verified = true
                                }
                            }
                        }
                        finalOutcome = if (verified) "succeeded" else "sent_not_verified"
                        val resObj = JSONObject().apply {
                            put("page", pageStr)
                            put("app", launchResult.app)
                            put("method", launchResult.method ?: "settings_intent")
                            put("route", launchResult.method ?: "settings_intent")
                            put("verified", verified)
                            put("status", finalOutcome)
                        }
                        sendWsStatus(cmdId, finalOutcome, result = resObj)
                        if (!apiClient.reportCommandStatus(cmdId, finalOutcome, result = resObj)) {
                            delay(180L)
                            apiClient.reportCommandStatus(cmdId, finalOutcome, result = resObj)
                        }
                    } else if (launchResult.needsTap) {
                        finalOutcome = "needs_tap"
                        val resObj = JSONObject().apply {
                            put("page", pageStr)
                            put("app", launchResult.app)
                            put("needs_tap", true)
                            put("route", "needs_tap")
                            put("status", "needs_tap")
                        }
                        sendWsStatus(cmdId, "needs_tap", result = resObj, error = "needs a tap")
                        if (!apiClient.reportCommandStatus(cmdId, "needs_tap", result = resObj, error = "needs a tap")) {
                            delay(180L)
                            apiClient.reportCommandStatus(cmdId, "needs_tap", result = resObj, error = "needs a tap")
                        }
                    } else {
                        finalOutcome = "failed"
                        val err = launchResult.error ?: "Failed to open Settings page: $pageStr"
                        sendWsStatus(cmdId, "failed", error = err)
                        if (!apiClient.reportCommandStatus(cmdId, "failed", error = err)) {
                            delay(180L)
                            apiClient.reportCommandStatus(cmdId, "failed", error = err)
                        }
                    }
                }
                "call_contact" -> {
                    handlerRan = "android:SinbhaPhoneCaller.placeCall"
                    val contactQuery = payload.optString(
                        "contact",
                        payload.optString("name", payload.optString("phone", payload.optString("target", "")))
                    )
                    val outcome = SinbhaPhoneCaller.placeCall(applicationContext, contactQuery)
                    val ok = outcome.optBoolean("success", false)
                    val st = if (ok) "succeeded" else "failed"
                    finalOutcome = st
                    val err = outcome.optString("error", null)
                    sendWsStatus(cmdId, st, result = outcome, error = err)
                    if (!apiClient.reportCommandStatus(cmdId, st, result = outcome, error = err)) {
                        delay(180L)
                        apiClient.reportCommandStatus(cmdId, st, result = outcome, error = err)
                    }
                }
                "ring_phone" -> {
                    handlerRan = "android:SinbhaPlugin.startAlarmRing"
                    val ok = SinbhaPlugin.startAlarmRing(applicationContext, sender)
                    if (ok) {
                        finalOutcome = "succeeded"
                        val resObj = JSONObject().put("status", "ringing")
                        sendWsStatus(cmdId, "succeeded", result = resObj)
                        serviceScope.launch { apiClient.reportCommandStatus(cmdId, "succeeded", result = resObj) }
                    } else {
                        finalOutcome = "failed"
                        val err = "Failed to start phone ring"
                        sendWsStatus(cmdId, "failed", error = err)
                        serviceScope.launch { apiClient.reportCommandStatus(cmdId, "failed", error = err) }
                    }
                }
                "send_note" -> {
                    handlerRan = "android:showNoteHeadsUp"
                    showNoteHeadsUp(
                        payload.optString("title", "Note from Paired Device"),
                        payload.optString("text", "")
                    )
                    finalOutcome = "succeeded"
                    val resObj = JSONObject().put("delivered", true)
                    sendWsStatus(cmdId, "succeeded", result = resObj)
                    serviceScope.launch { apiClient.reportCommandStatus(cmdId, "succeeded", result = resObj) }
                }
                "emergency_stop" -> {
                    handlerRan = "android:emergency_stop"
                    prefs.isEmergencyStopped = true
                    try { SinbhaPlugin.stopCurrentAlarmRing(applicationContext) } catch (ignored: Exception) {}
                    finalOutcome = "succeeded"
                    val resObj = JSONObject().put("emergency_stopped", true)
                    sendWsStatus(cmdId, "succeeded", result = resObj)
                    serviceScope.launch { apiClient.reportCommandStatus(cmdId, "succeeded", result = resObj) }
                }
                "get_device_status" -> {
                    handlerRan = "android:get_device_status"
                    val bm = getSystemService(Context.BATTERY_SERVICE) as? android.os.BatteryManager
                    val batLevel = bm?.getIntProperty(android.os.BatteryManager.BATTERY_PROPERTY_CAPACITY) ?: -1
                    val accStatus = getAccessibilityStatus(applicationContext)
                    val canOverlay = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.M) Settings.canDrawOverlays(applicationContext) else true
                    val resObj = JSONObject().apply {
                        put("platform", "android")
                        put("model", "${Build.MANUFACTURER} ${Build.MODEL}")
                        put("android_version", Build.VERSION.RELEASE)
                        put("sdk_int", Build.VERSION.SDK_INT)
                        put("app_version", BuildConfig.VERSION_NAME)
                        put("battery", batLevel)
                        put("ws_connected", prefs.wsConnected)
                        put("can_draw_overlays", canOverlay)
                        put("accessibility_status", accStatus)
                        put("emergency_stopped", prefs.isEmergencyStopped)
                    }
                    finalOutcome = "succeeded"
                    sendWsStatus(cmdId, "succeeded", result = resObj)
                    serviceScope.launch { apiClient.reportCommandStatus(cmdId, "succeeded", result = resObj) }
                }
                "get_notifications", "get_inbox" -> {
                    handlerRan = "android:SinbhaNotificationListener"
                    val recent = SinbhaNotificationListener.getRecent()
                    val arr = org.json.JSONArray()
                    for (item in recent) {
                        val obj = JSONObject().apply {
                            put("app", item.app)
                            put("title", item.title)
                            put("text", item.text)
                            put("timestamp", item.timestamp)
                        }
                        arr.put(obj)
                    }
                    finalOutcome = "succeeded"
                    val resObj = JSONObject().apply {
                        put("notifications", arr)
                        put("count", arr.length())
                    }
                    sendWsStatus(cmdId, "succeeded", result = resObj)
                    serviceScope.launch { apiClient.reportCommandStatus(cmdId, "succeeded", result = resObj) }
                }
                "accessibility_action", "android_screen_task" -> {
                    handlerRan = "android:SinbhaAccessibilityService"
                    val s = SinbhaAccessibilityService.instance
                    if (s == null) {
                        finalOutcome = "failed"
                        val accStatus = getAccessibilityStatus(applicationContext)
                        val guidance = getAccessibilityGuidance(accStatus)
                        val resObj = JSONObject().apply {
                            put("success", false)
                            put("accessibility_status", accStatus)
                            put("guidance", guidance)
                            put("error", guidance)
                        }
                        sendWsStatus(cmdId, "failed", error = guidance, result = resObj)
                        serviceScope.launch { apiClient.reportCommandStatus(cmdId, "failed", error = guidance, result = resObj) }
                    } else {
                        val act = payload.optString("action", "dump_tree")
                        val target = payload.optString("target")
                        val text = payload.optString("text")
                        val x = payload.optDouble("x", 0.0).toFloat()
                        val y = payload.optDouble("y", 0.0).toFloat()
                        val pkg = payload.optString("package")
                        val replaceAll = payload.optBoolean("replace_all", false)
                        val submitEnter = payload.optBoolean("submit_enter", payload.optBoolean("press_enter", false))
                        val mediaCmd = payload.optString("command", target.ifEmpty { "toggle" })
                        val direction = payload.optString("direction", target.ifEmpty { "up" })
                        val volLevel = payload.optString("level", payload.optString("volume", target.ifEmpty { "high" }))
                        val keysStr = payload.optString("keys", target.ifEmpty { "enter" })

                        val outcome: JSONObject = when (act.lowercase()) {
                            "dump_screen", "dump_tree" -> s.dumpScreenTree()
                            "tap_element" -> s.tapElement(target)
                            "tap_coordinates" -> s.tapCoordinates(x, y)
                            "type_text" -> s.typeText(text, target.ifEmpty { null }, replaceAll = replaceAll, submitEnter = submitEnter)
                            "select_all_type" -> s.typeText(text, target.ifEmpty { null }, replaceAll = true, submitEnter = submitEnter)
                            "clear_text", "remove_text", "erase" -> s.clearText(target.ifEmpty { null })
                            "press_keys" -> s.pressKeyAction(keysStr)
                            "scroll_forward" -> s.scroll(forward = true)
                            "scroll_backward" -> s.scroll(forward = false)
                            "scroll_left" -> s.swipe("left")
                            "scroll_right" -> s.swipe("right")
                            "swipe" -> s.swipe(direction)
                            "press_back" -> s.pressBack()
                            "press_home" -> s.pressHome()
                            "close_app" -> s.closeApp(pkg.ifEmpty { target.ifEmpty { null } })
                            "set_volume", "volume_control" -> s.setVolume(volLevel)
                            "volume_up" -> s.setVolume("up")
                            "volume_down" -> s.setVolume("down")
                            "volume_max" -> s.setVolume("max")
                            "volume_mute" -> s.setVolume("mute")
                            "open_app" -> s.openAppByPackage(pkg.ifEmpty { target })
                            "open_url" -> {
                                val uStr = payload.optString("url", target)
                                val lr = SinbhaAppLauncher.launchFromPayload(applicationContext, JSONObject().put("url", uStr))
                                JSONObject().apply {
                                    put("success", lr.success)
                                    put("url", uStr)
                                    if (!lr.success) put("error", lr.error ?: "OPEN_URL_FAILED")
                                }
                            }
                            "open_settings" -> {
                                val pStr = payload.optString("page", target.ifEmpty { "settings" })
                                val lr = SinbhaAppLauncher.openSettingsPage(applicationContext, pStr)
                                JSONObject().apply {
                                    put("success", lr.success)
                                    put("page", pStr)
                                    if (!lr.success) put("error", lr.error ?: "OPEN_SETTINGS_FAILED")
                                }
                            }
                            "capture_screen" -> s.captureScreenBase64()
                            "media_control", "media_play_pause" -> s.performMediaAction(mediaCmd)
                            else -> JSONObject().apply {
                                put("success", false)
                                put("error", "UNKNOWN_ACTION")
                                put("message", "Unknown action: $act")
                            }
                        }

                        val success = outcome.optBoolean("success", false)
                        val st = if (success) "succeeded" else (outcome.optString("status", "failed"))
                        finalOutcome = st
                        val err = outcome.optString("error", null)
                        sendWsStatus(cmdId, st, result = outcome, error = err)
                        if (!apiClient.reportCommandStatus(cmdId, st, result = outcome, error = err)) {
                            delay(180L)
                            apiClient.reportCommandStatus(cmdId, st, result = outcome, error = err)
                        }
                    }
                }
                "type_input", "type_text" -> {
                    handlerRan = "android:SinbhaAccessibilityService.typeText"
                    val s = SinbhaAccessibilityService.instance
                    if (s == null) {
                        finalOutcome = "failed"
                        val accStatus = getAccessibilityStatus(applicationContext)
                        val guidance = getAccessibilityGuidance(accStatus)
                        val resObj = JSONObject().apply {
                            put("success", false)
                            put("accessibility_status", accStatus)
                            put("guidance", guidance)
                            put("error", guidance)
                        }
                        sendWsStatus(cmdId, "failed", error = guidance, result = resObj)
                        if (!apiClient.reportCommandStatus(cmdId, "failed", error = guidance, result = resObj)) {
                            delay(180L)
                            apiClient.reportCommandStatus(cmdId, "failed", error = guidance, result = resObj)
                        }
                    } else {
                        val txt = payload.optString("text", "")
                        val target = payload.optString("target", "").ifEmpty { null }
                        val replaceAll = payload.optBoolean("replace_all", false)
                        val submitEnter = payload.optBoolean("submit_enter", payload.optBoolean("press_enter", false))
                        val outcome = s.typeText(txt, target, replaceAll = replaceAll, submitEnter = submitEnter)
                        val st = if (outcome.optBoolean("success", false)) "succeeded" else "failed"
                        finalOutcome = st
                        val err = outcome.optString("error", null)
                        sendWsStatus(cmdId, st, result = outcome, error = err)
                        if (!apiClient.reportCommandStatus(cmdId, st, result = outcome, error = err)) {
                            delay(180L)
                            apiClient.reportCommandStatus(cmdId, st, result = outcome, error = err)
                        }
                    }
                }
                "press_keys" -> {
                    handlerRan = "android:SinbhaAccessibilityService.pressKeyAction"
                    val s = SinbhaAccessibilityService.instance
                    if (s == null) {
                        finalOutcome = "failed"
                        val accStatus = getAccessibilityStatus(applicationContext)
                        val guidance = getAccessibilityGuidance(accStatus)
                        sendWsStatus(cmdId, "failed", error = guidance)
                        if (!apiClient.reportCommandStatus(cmdId, "failed", error = guidance)) {
                            delay(180L)
                            apiClient.reportCommandStatus(cmdId, "failed", error = guidance)
                        }
                    } else {
                        val keys = payload.optString("keys", "enter")
                        val outcome = s.pressKeyAction(keys)
                        val st = if (outcome.optBoolean("success", false)) "succeeded" else "failed"
                        finalOutcome = st
                        val err = outcome.optString("error", null)
                        sendWsStatus(cmdId, st, result = outcome, error = err)
                        if (!apiClient.reportCommandStatus(cmdId, st, result = outcome, error = err)) {
                            delay(180L)
                            apiClient.reportCommandStatus(cmdId, st, result = outcome, error = err)
                        }
                    }
                }
                else -> {
                    finalOutcome = "failed"
                    val err = "Unsupported command type: $type"
                    sendWsStatus(cmdId, "failed", error = err)
                    serviceScope.launch { apiClient.reportCommandStatus(cmdId, "failed", error = err) }
                }
            }
        } catch (t: Throwable) {
            finalOutcome = "failed"
            val errMsg = t.message ?: "Android command execution failed"
            val errObj = JSONObject().apply {
                put("success", false)
                put("error", errMsg)
            }
            sendWsStatus(cmdId, "failed", result = errObj, error = errMsg)
            serviceScope.launch { apiClient.reportCommandStatus(cmdId, "failed", result = errObj, error = errMsg) }
        } finally {
            val timeSent = java.text.SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ss.SSS'Z'", java.util.Locale.US).apply { timeZone = java.util.TimeZone.getTimeZone("UTC") }.format(java.util.Date())
            recordCommandTrace(cmdId, type, handlerRan, finalOutcome, timeReceived, timeSent)

            if (wakeLock != null && wakeLock.isHeld) {
                try {
                    wakeLock.release()
                } catch (ignored: Exception) {}
            }
        }
    }

    private fun showNoteHeadsUp(title: String, text: String) {
        val nm = getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        val launchIntent = packageManager.getLaunchIntentForPackage(packageName)?.apply {
            flags = Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_SINGLE_TOP
        }
        val pi = PendingIntent.getActivity(
            this,
            (System.currentTimeMillis() % 10000).toInt(),
            launchIntent,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
        )

        val notif = NotificationCompat.Builder(this, SinbhaPlugin.DEVICE_COMMANDS_CHANNEL_ID)
            .setSmallIcon(R.mipmap.ic_launcher)
            .setContentTitle(title)
            .setContentText(text)
            .setStyle(NotificationCompat.BigTextStyle().bigText(text))
            .setPriority(NotificationCompat.PRIORITY_HIGH)
            .setAutoCancel(true)
            .setContentIntent(pi)
            .build()

        nm.notify((System.currentTimeMillis() % 10000).toInt() + 1000, notif)
    }
}
