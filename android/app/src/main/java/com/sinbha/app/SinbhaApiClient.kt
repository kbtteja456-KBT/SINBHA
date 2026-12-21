package com.sinbha.app

import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.graphics.Color
import android.os.Build
import androidx.core.app.NotificationCompat
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import okhttp3.ConnectionPool
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONArray
import org.json.JSONObject
import java.io.BufferedReader
import java.io.InputStreamReader
import java.io.OutputStreamWriter
import java.net.HttpURLConnection
import java.net.URL
import java.util.concurrent.TimeUnit

data class ReminderItem(
    val taskId: Int,
    val taskTitle: String,
    val reminderId: String?,
    val reminderTime: String,
    val label: String,
    val isExplicit: Boolean,
    val soundMode: String = "alarm_tone",
    val customSongUri: String? = null,
    val userName: String = "Friend",
    val speechText: String? = null
)

data class VersionInfo(
    val minVersionAndroid: String,
    val latestVersionAndroid: String,
    val downloadUrl: String,
    val message: String
)

class SinbhaApiClient(private val context: Context) {

    private val prefs = PreferencesManager(context)

    companion object {
        const val AUTH_NOTIFICATION_ID = 9998

        private val sharedHttpClient: OkHttpClient by lazy {
            OkHttpClient.Builder()
                .connectionPool(ConnectionPool(5, 5, TimeUnit.MINUTES))
                .connectTimeout(8, TimeUnit.SECONDS)
                .readTimeout(45, TimeUnit.SECONDS)
                .writeTimeout(15, TimeUnit.SECONDS)
                .build()
        }
        private val JSON_MEDIA = "application/json; charset=utf-8".toMediaType()
    }

    private fun showAuthPausedNotification() {
        // Requirement 1: Appear only once per failure period; do not repeat on every poll
        if (prefs.isAuthPausedAlertShown) {
            return
        }
        prefs.isAuthPausedAlertShown = true

        try {
            val manager = context.getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                val channel = NotificationChannel(
                    ReminderAlarmReceiver.REMINDER_CHANNEL_ID,
                    "SINBHA Task Reminders",
                    NotificationManager.IMPORTANCE_HIGH
                ).apply {
                    description = "Task reminders and system alerts"
                    enableVibration(true)
                    enableLights(true)
                    lightColor = Color.parseColor("#EC4899")
                }
                manager.createNotificationChannel(channel)
            }

            val launchIntent = context.packageManager.getLaunchIntentForPackage(context.packageName)?.apply {
                flags = Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_SINGLE_TOP
            }
            val pIntent = PendingIntent.getActivity(
                context,
                AUTH_NOTIFICATION_ID,
                launchIntent,
                PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
            )

            val notif = NotificationCompat.Builder(context, ReminderAlarmReceiver.REMINDER_CHANNEL_ID)
                .setSmallIcon(R.drawable.ic_sinbha)
                .setContentTitle("SINBHA Reminders")
                .setContentText("SINBHA reminders are paused, please open the app and log in again.")
                .setStyle(NotificationCompat.BigTextStyle().bigText("SINBHA reminders are paused, please open the app and log in again."))
                .setPriority(NotificationCompat.PRIORITY_MAX)
                .setCategory(NotificationCompat.CATEGORY_ERROR)
                .setColor(Color.parseColor("#EC4899"))
                .setAutoCancel(true)
                .setContentIntent(pIntent)
                .build()

            manager.notify(AUTH_NOTIFICATION_ID, notif)
        } catch (e: Exception) {
            e.printStackTrace()
        }
    }

    suspend fun markTaskDone(taskId: Int): Boolean = withContext(Dispatchers.IO) {
        val token = prefs.sessionToken ?: return@withContext false
        try {
            val url = URL("${prefs.backendUrl}/api/tasks/$taskId")
            val conn = (url.openConnection() as HttpURLConnection).apply {
                requestMethod = "PATCH"
                setRequestProperty("Content-Type", "application/json")
                setRequestProperty("Authorization", "Bearer $token")
                setRequestProperty("X-Requested-With", "XMLHttpRequest")
                connectTimeout = 10000
                readTimeout = 10000
                doOutput = true
            }

            val body = JSONObject().put("status", "completed").toString()
            OutputStreamWriter(conn.outputStream).use { it.write(body) }

            val code = conn.responseCode
            if (code == 401) {
                showAuthPausedNotification()
            } else if (code in 200..299) {
                prefs.isAuthPausedAlertShown = false
            }
            conn.disconnect()
            code in 200..299
        } catch (e: Exception) {
            e.printStackTrace()
            false
        }
    }

    suspend fun snoozeReminder(taskId: Int, minutes: Int = 15): Boolean = withContext(Dispatchers.IO) {
        val token = prefs.sessionToken ?: return@withContext false
        try {
            val url = URL("${prefs.backendUrl}/api/reminders/snooze")
            val conn = (url.openConnection() as HttpURLConnection).apply {
                requestMethod = "POST"
                setRequestProperty("Content-Type", "application/json")
                setRequestProperty("Authorization", "Bearer $token")
                setRequestProperty("X-Requested-With", "XMLHttpRequest")
                connectTimeout = 10000
                readTimeout = 10000
                doOutput = true
            }

            val body = JSONObject().apply {
                put("task_id", taskId)
                put("minutes", minutes)
            }.toString()

            OutputStreamWriter(conn.outputStream).use { it.write(body) }

            val code = conn.responseCode
            if (code == 401) {
                showAuthPausedNotification()
            } else if (code in 200..299) {
                prefs.isAuthPausedAlertShown = false
            }
            conn.disconnect()
            code in 200..299
        } catch (e: Exception) {
            e.printStackTrace()
            false
        }
    }

    private fun resolveUserSessionToken(): String? {
        var token = prefs.sessionToken?.takeIf {
            it.isNotBlank() && !it.startsWith("snb_cmd_") && !it.startsWith("snb_dev_")
        }
        if (token.isNullOrBlank()) {
            try {
                val rawCookie = android.webkit.CookieManager.getInstance().getCookie(prefs.backendUrl)
                if (!rawCookie.isNullOrBlank()) {
                    for (part in rawCookie.split(";")) {
                        val trimmed = part.trim()
                        if (trimmed.startsWith("sinbha_session=")) {
                            token = trimmed.substringAfter("sinbha_session=").trim()
                            break
                        }
                    }
                }
            } catch (_: Exception) {}
        }
        return token
    }

    private suspend fun postUserSessionJson(path: String, bodyObj: JSONObject, readTimeoutMs: Int = 15000): JSONObject? =
        withContext(Dispatchers.IO) {
            val token = resolveUserSessionToken()
            if (token.isNullOrBlank()) {
                return@withContext JSONObject().apply { put("auth_required", true) }
            }
            try {
                val url = "${prefs.backendUrl}$path"
                val client = if (readTimeoutMs > 15000) {
                    sharedHttpClient.newBuilder()
                        .readTimeout(readTimeoutMs.toLong(), TimeUnit.MILLISECONDS)
                        .build()
                } else {
                    sharedHttpClient
                }
                val req = Request.Builder()
                    .url(url)
                    .post(bodyObj.toString().toRequestBody(JSON_MEDIA))
                    .addHeader("Authorization", "Bearer $token")
                    .addHeader("Cookie", "sinbha_session=$token")
                    .addHeader("X-Requested-With", "XMLHttpRequest")
                    .addHeader("X-Client-Version", BuildConfig.VERSION_NAME)
                    .build()

                client.newCall(req).execute().use { resp ->
                    val code = resp.code
                    if (code == 401 || code == 403) {
                        return@withContext JSONObject().apply { put("auth_required", true) }
                    }
                    val responseText = resp.body?.string() ?: "{}"
                    return@withContext try {
                        JSONObject(responseText).apply { put("http_status", code) }
                    } catch (_: Exception) {
                        JSONObject().apply {
                            put("http_status", code)
                            put("error", responseText)
                        }
                    }
                }
            } catch (e: Exception) {
                e.printStackTrace()
                return@withContext JSONObject().apply {
                    put("error", e.message ?: "Network error")
                }
            }
        }

    suspend fun sendChat(
        message: String,
        tzOffsetMins: Int,
        tzName: String,
        sourceDevice: String = "phone",
        deviceId: String? = prefs.deviceId
    ): JSONObject? {
        val body = JSONObject().apply {
            put("message", message)
            put("tz_offset_minutes", tzOffsetMins)
            put("timezone", tzName)
            put("source_device", sourceDevice)
            if (!deviceId.isNullOrBlank()) put("device_id", deviceId)
        }
        return postUserSessionJson("/api/chat", body, readTimeoutMs = 45000)
    }

    suspend fun confirmTaskProposal(proposalId: Int?, reminders: JSONArray?, chosenTime: String?): JSONObject? {
        val body = JSONObject().apply {
            if (proposalId != null && proposalId > 0) put("proposal_id", proposalId)
            if (reminders != null) put("reminders", reminders)
            if (!chosenTime.isNullOrBlank()) put("chosen_time", chosenTime)
        }
        return postUserSessionJson("/api/tasks/confirm", body, readTimeoutMs = 15000)
    }

    suspend fun cancelTaskProposal(): JSONObject? {
        return postUserSessionJson("/api/tasks/cancel", JSONObject(), readTimeoutMs = 12000)
    }

    suspend fun confirmAction(action: String): JSONObject? {
        val body = JSONObject().apply { put("action", action) }
        return postUserSessionJson("/api/confirm-action", body, readTimeoutMs = 15000)
    }

    suspend fun fetchUpcomingReminders(): List<ReminderItem>? = withContext(Dispatchers.IO) {
        val token = prefs.sessionToken ?: return@withContext null
        val list = mutableListOf<ReminderItem>()
        try {
            val url = URL("${prefs.backendUrl}/api/reminders/upcoming")
            val conn = (url.openConnection() as HttpURLConnection).apply {
                requestMethod = "GET"
                setRequestProperty("Authorization", "Bearer $token")
                setRequestProperty("X-Requested-With", "XMLHttpRequest")
                connectTimeout = 10000
                readTimeout = 10000
            }

            val code = conn.responseCode
            if (code == 401) {
                // Requirement 3: 401 on sync -> show high priority notification
                prefs.recordError("Authentication paused / session expired (HTTP 401)")
                showAuthPausedNotification()
                conn.disconnect()
                return@withContext null
            }

            if (code in 200..299) {
                // Reset alert flag upon successful sync
                prefs.isAuthPausedAlertShown = false
                prefs.lastSyncTime = java.text.SimpleDateFormat("yyyy-MM-dd HH:mm:ss", java.util.Locale.getDefault()).format(java.util.Date())
                val responseText = BufferedReader(InputStreamReader(conn.inputStream)).use { it.readText() }
                val root = JSONObject(responseText)

                // Update settings cache if returned
                if (root.has("settings")) {
                    val sObj = root.getJSONObject("settings")
                    prefs.isEmergencyStopped = root.optBoolean("emergency_stopped", false)
                    prefs.isQuietHoursEnabled = sObj.optString("quiet_hours_enabled", "true") == "true"
                    prefs.quietHoursStart = sObj.optString("quiet_hours_start", "22:00")
                    prefs.quietHoursEnd = sObj.optString("quiet_hours_end", "08:00")
                    prefs.reminderSoundMode = sObj.optString("reminder_sound_mode", "alarm_tone")
                    prefs.customSongUri = sObj.optString("reminder_custom_song_uri", "")
                    prefs.userDisplayName = sObj.optString("user_display_name", "Friend")
                    prefs.dndAllowAlarms = sObj.optString("dnd_allow_alarms", "true") == "true"
                }

                val arr = root.optJSONArray("reminders") ?: JSONArray()
                for (i in 0 until arr.length()) {
                    val obj = arr.getJSONObject(i)
                    list.add(
                        ReminderItem(
                            taskId = obj.getInt("task_id"),
                            taskTitle = obj.optString("task_title", "Untitled Task"),
                            reminderId = obj.optString("reminder_id", null),
                            reminderTime = obj.getString("time"),
                            label = obj.optString("label", "Task Reminder"),
                            isExplicit = obj.optBoolean("is_explicit", true),
                            soundMode = obj.optString("sound_mode", prefs.reminderSoundMode),
                            customSongUri = obj.optString("custom_song_uri", prefs.customSongUri),
                            userName = obj.optString("user_name", prefs.userDisplayName ?: "Friend"),
                            speechText = obj.optString("speech_text", null)
                        )
                    )
                }
                conn.disconnect()
                return@withContext list
            }
            prefs.recordError("Sync failed with HTTP $code")
            conn.disconnect()
            return@withContext null
        } catch (e: Exception) {
            prefs.recordError("Sync network error: ${e.message}")
            e.printStackTrace()
            return@withContext null
        }
    }

    suspend fun checkAppVersion(): VersionInfo? = withContext(Dispatchers.IO) {
        try {
            val url = URL("${prefs.backendUrl}/api/app/version-check")
            val conn = (url.openConnection() as HttpURLConnection).apply {
                requestMethod = "GET"
                connectTimeout = 8000
                readTimeout = 8000
            }

            if (conn.responseCode in 200..299) {
                val responseText = BufferedReader(InputStreamReader(conn.inputStream)).use { it.readText() }
                val obj = JSONObject(responseText)
                VersionInfo(
                    minVersionAndroid = obj.optString("min_version_android", "1.0.0"),
                    latestVersionAndroid = obj.optString("latest_version_android", "1.0.0"),
                    downloadUrl = obj.optString("download_url_android", "https://github.com/kbtteja456-KBT/sinbha-releases/releases/latest"),
                    message = obj.optString("message", "A newer version of SINBHA is available.")
                )
            } else {
                null
            }
        } catch (e: Exception) {
            null
        }
    }

    suspend fun fetchPendingCommands(deviceId: String): List<JSONObject> = withContext(Dispatchers.IO) {
        val token = prefs.commandToken ?: prefs.sessionToken ?: return@withContext emptyList()
        val list = mutableListOf<JSONObject>()
        val nowStr = java.text.SimpleDateFormat("yyyy-MM-dd HH:mm:ss", java.util.Locale.getDefault()).format(java.util.Date())
        prefs.lastPollTime = nowStr
        try {
            val encodedId = java.net.URLEncoder.encode(deviceId, "UTF-8")
            val encodedVer = java.net.URLEncoder.encode(BuildConfig.VERSION_NAME, "UTF-8")
            val url = URL("${prefs.backendUrl}/api/devices/commands/pending?device_id=$encodedId&version=$encodedVer")
            val conn = (url.openConnection() as HttpURLConnection).apply {
                requestMethod = "GET"
                setRequestProperty("Authorization", "Bearer $token")
                setRequestProperty("X-Command-Token", token)
                setRequestProperty("Cookie", "sinbha_session=$token")
                setRequestProperty("X-Requested-With", "XMLHttpRequest")
                setRequestProperty("X-Client-Version", BuildConfig.VERSION_NAME)
                connectTimeout = 6000
                readTimeout = 6000
            }

            val code = conn.responseCode
            prefs.lastHttpStatus = code
            if (code in 200..299) {
                prefs.lastError = null
                val responseText = BufferedReader(InputStreamReader(conn.inputStream)).use { it.readText() }
                val root = JSONObject(responseText)
                val arr = root.optJSONArray("commands") ?: JSONArray()
                for (i in 0 until arr.length()) {
                    list.add(arr.getJSONObject(i))
                }
            } else {
                val errBody = try {
                    conn.errorStream?.let { BufferedReader(InputStreamReader(it)).use { r -> r.readText() } } ?: ""
                } catch (e: Exception) { "" }
                val errMsg = "HTTP $code: $errBody".trim()
                prefs.lastError = errMsg
                prefs.recordError("Command poll failed ($errMsg)")
            }
            conn.disconnect()
        } catch (e: Exception) {
            prefs.lastHttpStatus = -1
            val errMsg = "Network error: ${e.message}"
            prefs.lastError = errMsg
            prefs.recordError("Command poll network error: ${e.message}")
        }
        return@withContext list
    }

    suspend fun reportCommandStatus(
        commandId: String,
        status: String,
        result: JSONObject? = null,
        error: String? = null
    ): Boolean = withContext(Dispatchers.IO) {
        val token = prefs.commandToken ?: prefs.sessionToken ?: return@withContext false
        val nowIso = java.text.SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ss.SSS'Z'", java.util.Locale.US).apply {
            timeZone = java.util.TimeZone.getTimeZone("UTC")
        }.format(java.util.Date())
        val body = JSONObject().apply {
            put("command_id", commandId)
            put("status", status)
            put("client_timestamp", nowIso)
            if (result != null) put("result", result)
            if (!error.isNullOrBlank()) put("error", error)
        }.toString()

        for (attempt in 1..3) {
            try {
                val url = URL("${prefs.backendUrl}/api/devices/command-status")
                val conn = (url.openConnection() as HttpURLConnection).apply {
                    requestMethod = "POST"
                    setRequestProperty("Content-Type", "application/json")
                    setRequestProperty("Authorization", "Bearer $token")
                    setRequestProperty("X-Command-Token", token)
                    setRequestProperty("Cookie", "sinbha_session=$token")
                    setRequestProperty("X-Requested-With", "XMLHttpRequest")
                    connectTimeout = 8000
                    readTimeout = 8000
                    doOutput = true
                }

                OutputStreamWriter(conn.outputStream).use { it.write(body) }
                val code = conn.responseCode
                conn.disconnect()
                if (code in 200..299) {
                    return@withContext true
                }
            } catch (e: Exception) {
                if (attempt == 3) {
                    e.printStackTrace()
                }
            }
            if (attempt < 3) {
                kotlinx.coroutines.delay(500L * attempt)
            }
        }
        false
    }

    suspend fun registerDevice(
        deviceId: String,
        name: String,
        platform: String = "android"
    ): Boolean = withContext(Dispatchers.IO) {
        val token = prefs.commandToken ?: prefs.sessionToken ?: return@withContext false
        try {
            val url = URL("${prefs.backendUrl}/api/devices/register")
            val conn = (url.openConnection() as HttpURLConnection).apply {
                requestMethod = "POST"
                setRequestProperty("Content-Type", "application/json")
                setRequestProperty("Authorization", "Bearer $token")
                setRequestProperty("X-Command-Token", token)
                setRequestProperty("Cookie", "sinbha_session=$token")
                setRequestProperty("X-Requested-With", "XMLHttpRequest")
                setRequestProperty("X-Client-Version", BuildConfig.VERSION_NAME)
                connectTimeout = 8000
                readTimeout = 8000
                doOutput = true
            }

            val body = JSONObject().apply {
                put("device_id", deviceId)
                put("name", name)
                put("platform", platform)
                put("client_version", BuildConfig.VERSION_NAME)
                put("version", BuildConfig.VERSION_NAME)
            }.toString()

            OutputStreamWriter(conn.outputStream).use { it.write(body) }
            val code = conn.responseCode
            conn.disconnect()
            code in 200..299
        } catch (e: Exception) {
            false
        }
    }

    suspend fun sendHeartbeat(
        deviceId: String,
        installedApps: JSONArray? = null,
        battery: Int? = null,
        isCharging: Boolean = false
    ): Boolean = withContext(Dispatchers.IO) {
        val token = prefs.commandToken ?: prefs.sessionToken ?: return@withContext false
        try {
            val url = URL("${prefs.backendUrl}/api/devices/heartbeat")
            val conn = (url.openConnection() as HttpURLConnection).apply {
                requestMethod = "POST"
                setRequestProperty("Content-Type", "application/json")
                setRequestProperty("Authorization", "Bearer $token")
                setRequestProperty("X-Command-Token", token)
                setRequestProperty("Cookie", "sinbha_session=$token")
                setRequestProperty("X-Requested-With", "XMLHttpRequest")
                setRequestProperty("X-Client-Version", BuildConfig.VERSION_NAME)
                connectTimeout = 8000
                readTimeout = 8000
                doOutput = true
            }

            val body = JSONObject().apply {
                put("device_id", deviceId)
                put("platform", "android")
                put("version", BuildConfig.VERSION_NAME)
                put("client_version", BuildConfig.VERSION_NAME)
                put("android_version", Build.VERSION.RELEASE ?: "")
                put("sdk_int", Build.VERSION.SDK_INT)
                put("phone_model", "${Build.MANUFACTURER} ${Build.MODEL}".trim())
                if (battery != null) put("battery", battery)
                put("is_charging", isCharging)
                if (installedApps != null && installedApps.length() > 0) {
                    put("installed_apps", installedApps)
                }
                val toolsArr = JSONArray().apply {
                    for (t in SinbhaCompanionService.SUPPORTED_TOOLS) {
                        put(t)
                    }
                }
                put("supported_tools", toolsArr)
            }.toString()

            OutputStreamWriter(conn.outputStream).use { it.write(body) }
            val code = conn.responseCode
            conn.disconnect()
            code in 200..299
        } catch (e: Exception) {
            false
        }
    }
}

