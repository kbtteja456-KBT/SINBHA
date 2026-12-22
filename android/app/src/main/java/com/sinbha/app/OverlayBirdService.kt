package com.sinbha.app

import android.animation.Animator
import android.animation.AnimatorListenerAdapter
import android.animation.ValueAnimator
import android.app.AlarmManager
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.content.res.Configuration
import android.graphics.Color
import android.graphics.ImageDecoder
import android.graphics.PixelFormat
import android.graphics.drawable.AnimatedImageDrawable
import android.graphics.drawable.GradientDrawable
import android.media.AudioManager
import android.os.Build
import android.os.Handler
import android.os.IBinder
import android.os.Looper
import android.os.PowerManager
import android.os.SystemClock
import android.provider.Settings
import android.text.InputType
import android.util.DisplayMetrics
import android.view.Gravity
import android.view.MotionEvent
import android.view.View
import android.view.WindowManager
import android.view.animation.DecelerateInterpolator
import android.view.inputmethod.EditorInfo
import android.view.inputmethod.InputMethodManager
import android.widget.EditText
import android.widget.FrameLayout
import android.widget.ImageView
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import androidx.core.app.NotificationCompat
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.launch
import org.json.JSONObject
import java.util.TimeZone
import kotlin.math.hypot

/**
 * Native Overlay Bird Foreground Service.
 * Displays a non-intrusive floating bird with wing-flap animation,
 * curved flight path, and reminder action card over other apps.
 *
 * Touch Pass-Through: The overlay window bounds tightly wrap ONLY the bird
 * and reminder card, ensuring all outside touches pass completely unblocked.
 */
class OverlayBirdService : Service() {

    private val serviceScope = CoroutineScope(Dispatchers.Main + SupervisorJob())
    private lateinit var windowManager: WindowManager
    private lateinit var prefs: PreferencesManager
    private lateinit var apiClient: SinbhaApiClient

    private var rootView: FrameLayout? = null
    private var birdImageView: ImageView? = null
    private var cardLayout: LinearLayout? = null
    private var quickChatLayout: LinearLayout? = null
    private var qcMessagesContainer: LinearLayout? = null
    private var qcScrollView: ScrollView? = null
    private var qcInputEditText: EditText? = null
    private var qcSendButton: TextView? = null
    private var windowParams: WindowManager.LayoutParams? = null

    private var flightAnimator: ValueAnimator? = null
    private var perchSlideAnimator: ValueAnimator? = null
    private var alphaFadeAnimator: ValueAnimator? = null
    private var flapHandler: Handler? = null
    private var flapIndex = 0
    private var isQuickChatOpen = false
    private var isReminderActive = false
    private var isEdgeTucked = true
    private var hasPendingQuickChatCard = false
    private var customPerchY = -1
    private var perchYFraction = -1f
    private var manualVideoDragOverride = false
    private var lastAppliedVideoEdge = false
    private val fadeHandler = Handler(Looper.getMainLooper())
    private val fadeToTransparentRunnable = Runnable {
        if (!isReminderActive && !isQuickChatOpen && !hasPendingQuickChatCard) {
            fadeBirdToRestingOpacity()
        }
    }
    private val videoWatchHandler = Handler(Looper.getMainLooper())
    private val videoWatchRunnable = object : Runnable {
        override fun run() {
            if (!isServiceRunning) return
            val pm = getSystemService(Context.POWER_SERVICE) as? PowerManager
            val interactive = pm?.isInteractive ?: true
            if (interactive && rootView != null && !isReminderActive && !isQuickChatOpen) {
                evaluateVideoEdgeAdjustment()
            }
            val interval = if (interactive) 2500L else 12000L
            videoWatchHandler.postDelayed(this, interval)
        }
    }

    private val flapSprites = arrayOf(
        R.drawable.bird_wings_up,
        R.drawable.bird_glide,
        R.drawable.bird_wings_down,
        R.drawable.bird_glide
    )

    private var currentTaskId: Int = -1
    private var currentTaskTitle: String = "Reminder"
    private var currentDueText: String = "Due now 🌸"

    companion object {
        const val ACTION_SHOW_BIRD = "com.sinbha.app.ACTION_SHOW_BIRD"
        const val ACTION_SHOW_IDLE_BIRD = "com.sinbha.app.ACTION_SHOW_IDLE_BIRD"
        const val ACTION_DISMISS_BIRD = "com.sinbha.app.ACTION_DISMISS_BIRD"
        const val ACTION_STOP_OVERLAY = "com.sinbha.app.ACTION_STOP_OVERLAY"
        const val ACTION_REFRESH_SETTINGS = "com.sinbha.app.ACTION_REFRESH_SETTINGS"
        const val EXTRA_TASK_ID = "extra_task_id"
        const val EXTRA_TASK_TITLE = "extra_task_title"
        const val EXTRA_DUE_TEXT = "extra_due_text"
        const val EXTRA_USER_EXPLICIT_STOP = "extra_user_explicit_stop"
        private const val NOTIFICATION_CHANNEL_ID = "sinbha_overlay_service_channel"
        private const val NOTIFICATION_ID = 2001

        @Volatile
        var isServiceRunning: Boolean = false
            private set

        fun launch(context: Context, taskId: Int, title: String, dueText: String) {
            val intent = Intent(context, OverlayBirdService::class.java).apply {
                action = ACTION_SHOW_BIRD
                putExtra(EXTRA_TASK_ID, taskId)
                putExtra(EXTRA_TASK_TITLE, title)
                putExtra(EXTRA_DUE_TEXT, dueText)
            }
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                context.startForegroundService(intent)
            } else {
                context.startService(intent)
            }
        }

        fun startIdle(context: Context) {
            val prefs = PreferencesManager(context)
            if (!prefs.isBirdOverlayEnabled) return
            val canOverlay = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.M) {
                Settings.canDrawOverlays(context)
            } else {
                true
            }
            if (!canOverlay) return
            try {
                val intent = Intent(context, OverlayBirdService::class.java).apply {
                    action = ACTION_SHOW_IDLE_BIRD
                }
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                    context.startForegroundService(intent)
                } else {
                    context.startService(intent)
                }
            } catch (_: Exception) {}
        }

        fun stopByUser(context: Context) {
            val prefs = PreferencesManager(context)
            prefs.isBirdOverlayEnabled = false
            try {
                val intent = Intent(context, OverlayBirdService::class.java).apply {
                    action = ACTION_STOP_OVERLAY
                    putExtra(EXTRA_USER_EXPLICIT_STOP, true)
                }
                context.startService(intent)
            } catch (_: Exception) {}
        }

        fun refreshSettings(context: Context) {
            val prefs = PreferencesManager(context)
            if (!prefs.isBirdOverlayEnabled) {
                stopByUser(context)
                return
            }
            startIdle(context)
            try {
                val intent = Intent(context, OverlayBirdService::class.java).apply {
                    action = ACTION_REFRESH_SETTINGS
                }
                context.startService(intent)
            } catch (_: Exception) {}
        }
    }

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onCreate() {
        super.onCreate()
        isServiceRunning = true
        windowManager = getSystemService(Context.WINDOW_SERVICE) as WindowManager
        prefs = PreferencesManager(this)
        apiClient = SinbhaApiClient(this)
        createNotificationChannel()
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.UPSIDE_DOWN_CAKE) {
            startForeground(
                NOTIFICATION_ID,
                buildForegroundNotification(),
                ServiceInfo.FOREGROUND_SERVICE_TYPE_SPECIAL_USE
            )
        } else {
            startForeground(NOTIFICATION_ID, buildForegroundNotification())
        }
        videoWatchHandler.postDelayed(videoWatchRunnable, 2500L)
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (!canDrawOverlays()) {
            stopSelf()
            return START_NOT_STICKY
        }

        when (intent?.action) {
            ACTION_STOP_OVERLAY -> {
                if (intent.getBooleanExtra(EXTRA_USER_EXPLICIT_STOP, true)) {
                    prefs.isBirdOverlayEnabled = false
                }
                removeOverlayView()
                stopSelf()
                return START_NOT_STICKY
            }
            ACTION_DISMISS_BIRD -> {
                if (isReminderActive) {
                    dismissBirdGracefully()
                } else if (prefs.isBirdOverlayEnabled && rootView == null) {
                    showIdlePerchedBird()
                }
            }
            ACTION_REFRESH_SETTINGS -> {
                if (!prefs.isBirdOverlayEnabled) {
                    removeOverlayView()
                    stopSelf()
                    return START_NOT_STICKY
                }
                if (!isReminderActive && !isQuickChatOpen) {
                    if (rootView == null) {
                        showIdlePerchedBird()
                    } else {
                        evaluateVideoEdgeAdjustment(forceUpdate = true)
                    }
                }
            }
            ACTION_SHOW_BIRD -> {
                currentTaskId = intent.getIntExtra(EXTRA_TASK_ID, -1)
                currentTaskTitle = intent.getStringExtra(EXTRA_TASK_TITLE) ?: "Reminder"
                currentDueText = intent.getStringExtra(EXTRA_DUE_TEXT) ?: "Due now 🌸"
                showOverlayBird()
            }
            ACTION_SHOW_IDLE_BIRD, null -> {
                if (!prefs.isBirdOverlayEnabled && !isReminderActive) {
                    stopSelf()
                    return START_NOT_STICKY
                }
                if (!isReminderActive && rootView == null) {
                    showIdlePerchedBird()
                }
            }
        }
        return START_STICKY
    }

    override fun onConfigurationChanged(newConfig: Configuration) {
        super.onConfigurationChanged(newConfig)
        if (rootView == null || isReminderActive) return
        val (_, screenHeight) = getScreenDimensions()
        val density = resources.displayMetrics.density
        if (perchYFraction > 0f) {
            val maxY = (screenHeight - (100 * density).toInt()).coerceAtLeast((48 * density).toInt())
            customPerchY = (screenHeight * perchYFraction).toInt().coerceIn((36 * density).toInt(), maxY)
        }
        manualVideoDragOverride = false
        if (isQuickChatOpen) {
            val params = windowParams ?: return
            val poppedX = (12 * density).toInt()
            val maxOpenY = (screenHeight - (340 * density).toInt()).coerceAtLeast((32 * density).toInt())
            val openY = getLeftPerchY(screenHeight, density, forVideo = false).coerceAtMost(maxOpenY)
            params.x = poppedX
            params.y = openY
            try {
                rootView?.let { windowManager.updateViewLayout(it, params) }
            } catch (_: Exception) {}
        } else {
            evaluateVideoEdgeAdjustment(forceUpdate = true)
        }
    }

    override fun onTaskRemoved(rootIntent: Intent?) {
        super.onTaskRemoved(rootIntent)
        if (prefs.isBirdOverlayEnabled && canDrawOverlays()) {
            scheduleServiceRecovery(this)
        }
    }

    private fun scheduleServiceRecovery(ctx: Context) {
        try {
            val am = ctx.getSystemService(Context.ALARM_SERVICE) as? AlarmManager ?: return
            val restartIntent = Intent(ctx, OverlayBirdService::class.java).apply {
                action = ACTION_SHOW_IDLE_BIRD
            }
            val pi = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                PendingIntent.getForegroundService(
                    ctx,
                    2091,
                    restartIntent,
                    PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
                )
            } else {
                PendingIntent.getService(
                    ctx,
                    2091,
                    restartIntent,
                    PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
                )
            }
            am.set(AlarmManager.ELAPSED_REALTIME_WAKEUP, SystemClock.elapsedRealtime() + 1500L, pi)
        } catch (_: Exception) {}
    }

    private fun canDrawOverlays(): Boolean {
        return if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.M) {
            Settings.canDrawOverlays(this)
        } else {
            true
        }
    }

    private fun isReduceMotionEnabled(): Boolean {
        if (prefs.isReduceMotion) return true
        return try {
            val scale = Settings.Global.getFloat(
                contentResolver,
                Settings.Global.ANIMATOR_DURATION_SCALE,
                1.0f
            )
            scale == 0f
        } catch (e: Exception) {
            false
        }
    }

    private fun getScreenDimensions(): Pair<Int, Int> {
        val displayMetrics = DisplayMetrics()
        @Suppress("DEPRECATION")
        windowManager.defaultDisplay.getMetrics(displayMetrics)
        return Pair(displayMetrics.widthPixels, displayMetrics.heightPixels)
    }

    private fun isLandscapeOrVideoActive(): Boolean {
        val (sw, sh) = getScreenDimensions()
        val isLand = resources.configuration.orientation == Configuration.ORIENTATION_LANDSCAPE || sw > sh
        if (!prefs.birdAutoHideVideo) return isLand
        val audioMgr = getSystemService(Context.AUDIO_SERVICE) as? AudioManager
        val isAudioActive = try { audioMgr?.isMusicActive == true } catch (_: Exception) { false }
        return isLand || isAudioActive
    }

    private fun computeRestingEdgeX(density: Float, forVideo: Boolean): Int {
        val birdWidthPx = (62 * density).toInt()
        val minVisiblePx = (24 * density).toInt()
        val maxNegativeX = -(birdWidthPx - minVisiblePx)
        val rawOffsetDp = if (forVideo) prefs.birdLandscapeEdgeOffsetDp else prefs.birdNormalEdgeOffsetDp
        return (-(rawOffsetDp * density).toInt()).coerceAtLeast(maxNegativeX)
    }

    private fun getLeftPerchY(screenHeight: Int, density: Float, forVideo: Boolean = false): Int {
        val bottomGuard = if (forVideo) (screenHeight * 0.25f).toInt().coerceAtLeast((110 * density).toInt()) else (100 * density).toInt()
        val maxY = (screenHeight - bottomGuard).coerceAtLeast((36 * density).toInt())
        val defaultY = if (forVideo) (screenHeight * 0.22f).toInt() else (84 * density).toInt()
        val base = if (customPerchY > 0) customPerchY else defaultY
        val clamped = base.coerceIn((36 * density).toInt(), maxY)
        return if (forVideo && !manualVideoDragOverride) clamped else base.coerceIn((36 * density).toInt(), (screenHeight - (100 * density).toInt()).coerceAtLeast((48 * density).toInt()))
    }

    private fun clearTransparencyTimer() {
        fadeHandler.removeCallbacks(fadeToTransparentRunnable)
        alphaFadeAnimator?.cancel()
        alphaFadeAnimator = null
    }

    private fun scheduleTransparencyTimerAfterClose() {
        clearTransparencyTimer()
        if (isQuickChatOpen || isReminderActive) return
        fadeHandler.postDelayed(fadeToTransparentRunnable, 3200L)
    }

    private fun fadeBirdToRestingOpacity() {
        val birdIv = birdImageView ?: return
        val startA = birdIv.alpha
        val targetA = if (lastAppliedVideoEdge) 0.44f else 0.50f
        alphaFadeAnimator?.cancel()
        alphaFadeAnimator = ValueAnimator.ofFloat(startA, targetA).apply {
            duration = 1200L
            interpolator = DecelerateInterpolator()
            addUpdateListener { anim ->
                if (!isQuickChatOpen && !isReminderActive) {
                    birdIv.alpha = anim.animatedValue as Float
                }
            }
            start()
        }
    }

    private fun evaluateVideoEdgeAdjustment(forceUpdate: Boolean = false) {
        val params = windowParams ?: return
        if (rootView == null || isQuickChatOpen || isReminderActive) return
        val isVideoEdge = isLandscapeOrVideoActive()
        if (!forceUpdate && isVideoEdge == lastAppliedVideoEdge) return
        lastAppliedVideoEdge = isVideoEdge
        val (_, screenHeight) = getScreenDimensions()
        val density = resources.displayMetrics.density
        val targetX = computeRestingEdgeX(density, isVideoEdge)
        val targetY = getLeftPerchY(screenHeight, density, forVideo = isVideoEdge)
        val targetAlpha = if (isVideoEdge) 0.44f else 0.50f
        animatePerchTo(targetX, targetY, targetAlpha)
    }

    private fun animatePerchTo(targetX: Int, targetY: Int, targetAlpha: Float) {
        val params = windowParams ?: return
        val startX = params.x
        val startY = params.y
        val birdIv = birdImageView
        val startAlpha = birdIv?.alpha ?: targetAlpha
        perchSlideAnimator?.cancel()
        perchSlideAnimator = ValueAnimator.ofFloat(0f, 1f).apply {
            duration = 300L
            interpolator = DecelerateInterpolator()
            addUpdateListener { anim ->
                val t = anim.animatedValue as Float
                params.x = (startX + t * (targetX - startX)).toInt()
                params.y = (startY + t * (targetY - startY)).toInt()
                birdIv?.alpha = startAlpha + t * (targetAlpha - startAlpha)
                try {
                    rootView?.let { windowManager.updateViewLayout(it, params) }
                } catch (_: Exception) {}
            }
            start()
        }
    }

    private fun showIdlePerchedBird() {
        removeOverlayView()
        clearTransparencyTimer()
        isReminderActive = false
        isQuickChatOpen = false
        isEdgeTucked = true
        currentTaskId = -1

        val (_, screenHeight) = getScreenDimensions()
        val density = resources.displayMetrics.density
        val birdWidth = (62 * density).toInt()
        val birdHeight = (88 * density).toInt()
        val forVideo = isLandscapeOrVideoActive()
        lastAppliedVideoEdge = forVideo
        val tuckedX = computeRestingEdgeX(density, forVideo)
        val perchY = getLeftPerchY(screenHeight, density, forVideo)

        val layoutFlag = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY
        } else {
            @Suppress("DEPRECATION")
            WindowManager.LayoutParams.TYPE_PHONE
        }

        windowParams = WindowManager.LayoutParams(
            WindowManager.LayoutParams.WRAP_CONTENT,
            WindowManager.LayoutParams.WRAP_CONTENT,
            layoutFlag,
            WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE or
                    WindowManager.LayoutParams.FLAG_NOT_TOUCH_MODAL or
                    WindowManager.LayoutParams.FLAG_LAYOUT_NO_LIMITS,
            PixelFormat.TRANSLUCENT
        ).apply {
            gravity = Gravity.TOP or Gravity.START
            x = tuckedX
            y = perchY
        }

        val container = object : FrameLayout(this) {
            override fun dispatchTouchEvent(ev: MotionEvent): Boolean {
                if (ev.action == MotionEvent.ACTION_OUTSIDE && isQuickChatOpen && !hasPendingQuickChatCard) {
                    closeQuickChat()
                    return true
                }
                return super.dispatchTouchEvent(ev)
            }
        }
        container.setOnTouchListener { _, ev ->
            if (ev.action == MotionEvent.ACTION_OUTSIDE && isQuickChatOpen && !hasPendingQuickChatCard) {
                closeQuickChat()
                true
            } else {
                false
            }
        }

        val birdIv = ImageView(this).apply {
            id = View.generateViewId()
            scaleType = ImageView.ScaleType.FIT_CENTER
            setImageResource(R.drawable.bird_landed)
            alpha = 0.50f
            layoutParams = FrameLayout.LayoutParams(birdWidth, birdHeight).apply {
                gravity = Gravity.TOP or Gravity.START
            }
        }
        birdImageView = birdIv

        val qcCard = buildQuickChatCard(density)
        quickChatLayout = qcCard

        container.addView(qcCard)
        container.addView(birdIv)
        rootView = container

        try {
            windowManager.addView(container, windowParams)
        } catch (e: Exception) {
            e.printStackTrace()
            stopSelf()
            return
        }

        setupDragListener(birdIv) {
            toggleQuickChat()
        }
    }

    private fun buildQuickChatCard(density: Float): LinearLayout {
        val cardWidth = (292 * density).toInt()
        val card = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            visibility = View.GONE
            background = GradientDrawable().apply {
                shape = GradientDrawable.RECTANGLE
                cornerRadius = 18 * density
                setColor(Color.WHITE)
                setStroke((1.5 * density).toInt(), Color.parseColor("#FBCFE8"))
            }
            setPadding((12 * density).toInt(), (10 * density).toInt(), (12 * density).toInt(), (10 * density).toInt())
            elevation = 18 * density
            layoutParams = FrameLayout.LayoutParams(
                cardWidth,
                FrameLayout.LayoutParams.WRAP_CONTENT
            ).apply {
                topMargin = (90 * density).toInt()
            }
        }

        // Header
        val header = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            setPadding(0, 0, 0, (6 * density).toInt())
        }
        val titleTv = TextView(this).apply {
            text = "🦜 SINBHA Quick Text"
            textSize = 13f
            setTextColor(Color.parseColor("#BE185D"))
            paint.isFakeBoldText = true
            layoutParams = LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f)
        }
        val appBtn = createActionButton("App ↗", "#FDF2F8") {
            closeQuickChat()
            val launchIntent = packageManager.getLaunchIntentForPackage(packageName)?.apply {
                flags = Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_SINGLE_TOP
            }
            if (launchIntent != null) startActivity(launchIntent)
        }.apply {
            setTextColor(Color.parseColor("#BE185D"))
        }
        val stopBtn = createActionButton("🛑", "#FEE2E2") {
            submitQuickChatMessage("STOP")
        }.apply {
            setTextColor(Color.parseColor("#DC2626"))
        }
        val closeBtn = createActionButton("✕", "#64748B") {
            closeQuickChat()
        }
        header.addView(titleTv)
        header.addView(stopBtn)
        header.addView(appBtn)
        header.addView(closeBtn)
        card.addView(header)

        // Messages ScrollView
        val msgBox = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
        }
        qcMessagesContainer = msgBox
        val scroll = ScrollView(this).apply {
            layoutParams = LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT,
                (170 * density).toInt()
            )
            addView(msgBox)
        }
        qcScrollView = scroll
        card.addView(scroll)

        appendQuickChatMessage("Hey! Text me directly from here anytime — reminders, phone or laptop actions 🐘", isUser = false)

        // Input Row
        val inputRow = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            setPadding(0, (8 * density).toInt(), 0, 0)
        }
        val inputEt = EditText(this).apply {
            hint = "Text SINBHA..."
            textSize = 13f
            setTextColor(Color.parseColor("#0F172A"))
            setHintTextColor(Color.parseColor("#94A3B8"))
            inputType = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_FLAG_CAP_SENTENCES
            imeOptions = EditorInfo.IME_ACTION_SEND
            maxLines = 2
            background = GradientDrawable().apply {
                shape = GradientDrawable.RECTANGLE
                cornerRadius = 12 * density
                setColor(Color.parseColor("#FFF5F8"))
                setStroke((1 * density).toInt(), Color.parseColor("#F9A8D4"))
            }
            setPadding((10 * density).toInt(), (7 * density).toInt(), (10 * density).toInt(), (7 * density).toInt())
            layoutParams = LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f).apply {
                marginEnd = (6 * density).toInt()
            }
            setOnEditorActionListener { _, actionId, _ ->
                if (actionId == EditorInfo.IME_ACTION_SEND) {
                    sendQuickChatInput()
                    true
                } else {
                    false
                }
            }
        }
        qcInputEditText = inputEt

        val sendBtn = TextView(this).apply {
            text = "Send"
            textSize = 12f
            setTextColor(Color.WHITE)
            paint.isFakeBoldText = true
            setPadding((12 * density).toInt(), (8 * density).toInt(), (12 * density).toInt(), (8 * density).toInt())
            background = GradientDrawable().apply {
                shape = GradientDrawable.RECTANGLE
                cornerRadius = 12 * density
                setColor(Color.parseColor("#EC4899"))
            }
            setOnClickListener {
                sendQuickChatInput()
            }
        }
        qcSendButton = sendBtn

        inputRow.addView(inputEt)
        inputRow.addView(sendBtn)
        card.addView(inputRow)
        return card
    }

    private fun appendQuickChatMessage(text: String, isUser: Boolean): TextView {
        val density = resources.displayMetrics.density
        val tv = TextView(this).apply {
            this.text = text
            textSize = 12f
            setTextColor(if (isUser) Color.WHITE else Color.parseColor("#1E293B"))
            background = GradientDrawable().apply {
                shape = GradientDrawable.RECTANGLE
                cornerRadius = 12 * density
                setColor(if (isUser) Color.parseColor("#EC4899") else Color.parseColor("#FDF2F8"))
            }
            setPadding((10 * density).toInt(), (6 * density).toInt(), (10 * density).toInt(), (6 * density).toInt())
            layoutParams = LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.WRAP_CONTENT,
                LinearLayout.LayoutParams.WRAP_CONTENT
            ).apply {
                gravity = if (isUser) Gravity.END else Gravity.START
                bottomMargin = (6 * density).toInt()
            }
        }
        qcMessagesContainer?.addView(tv)
        qcScrollView?.post { qcScrollView?.fullScroll(View.FOCUS_DOWN) }
        return tv
    }

    private fun toggleQuickChat() {
        if (isQuickChatOpen) {
            qcInputEditText?.requestFocus()
        } else {
            openQuickChat()
        }
    }

    private fun tuckToLeftEdge() {
        clearTransparencyTimer()
        if (isQuickChatOpen) {
            isQuickChatOpen = false
            val imm = getSystemService(Context.INPUT_METHOD_SERVICE) as? InputMethodManager
            qcInputEditText?.let { imm?.hideSoftInputFromWindow(it.windowToken, 0) }
            quickChatLayout?.visibility = View.GONE
        }
        val params = windowParams ?: return
        val (_, screenHeight) = getScreenDimensions()
        val density = resources.displayMetrics.density
        val forVideo = isLandscapeOrVideoActive()
        lastAppliedVideoEdge = forVideo
        val tuckedX = computeRestingEdgeX(density, forVideo)
        val perchY = getLeftPerchY(screenHeight, density, forVideo)
        isEdgeTucked = true
        params.flags = (params.flags or WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE) and WindowManager.LayoutParams.FLAG_WATCH_OUTSIDE_TOUCH.inv()
        try {
            rootView?.let { windowManager.updateViewLayout(it, params) }
        } catch (_: Exception) {}
        animatePerchTo(tuckedX, perchY, 1.0f)
        scheduleTransparencyTimerAfterClose()
    }

    private fun openQuickChat() {
        val params = windowParams ?: return
        val card = quickChatLayout ?: return
        val (_, screenHeight) = getScreenDimensions()
        val density = resources.displayMetrics.density
        val poppedX = (12 * density).toInt()
        val maxOpenY = (screenHeight - (380 * density).toInt()).coerceAtLeast((36 * density).toInt())
        val openY = getLeftPerchY(screenHeight, density, forVideo = false).coerceAtMost(maxOpenY)

        clearTransparencyTimer()
        isQuickChatOpen = true
        isEdgeTucked = false
        birdImageView?.alpha = 1.0f
        params.flags = (params.flags and WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE.inv()) or WindowManager.LayoutParams.FLAG_WATCH_OUTSIDE_TOUCH
        card.visibility = View.VISIBLE
        try {
            rootView?.let { windowManager.updateViewLayout(it, params) }
        } catch (_: Exception) {}
        animatePerchTo(poppedX, openY, 1.0f)

        qcInputEditText?.postDelayed({
            qcInputEditText?.requestFocus()
            val imm = getSystemService(Context.INPUT_METHOD_SERVICE) as? InputMethodManager
            imm?.showSoftInput(qcInputEditText, InputMethodManager.SHOW_IMPLICIT)
        }, 140)
    }

    private fun closeQuickChat() {
        hasPendingQuickChatCard = false
        tuckToLeftEdge()
    }

    private fun sendQuickChatInput() {
        val et = qcInputEditText ?: return
        val msg = et.text?.toString()?.trim() ?: ""
        if (msg.isEmpty()) return
        et.setText("")
        submitQuickChatMessage(msg)
    }

    private fun submitQuickChatMessage(msg: String) {
        if (msg.isBlank()) return
        hasPendingQuickChatCard = false
        appendQuickChatMessage(msg, isUser = true)
        qcSendButton?.isEnabled = false
        val pendingTv = appendQuickChatMessage("Checking & thinking...", isUser = false)

        val tz = TimeZone.getDefault()
        val tzOffsetMins = -(tz.getOffset(System.currentTimeMillis()) / 60000)
        val tzName = tz.id ?: "UTC"

        serviceScope.launch {
            val res = apiClient.sendChat(msg, tzOffsetMins, tzName, sourceDevice = "phone", deviceId = prefs.deviceId)
            qcSendButton?.isEnabled = true
            when {
                res == null -> pendingTv.text = "Could not connect to SINBHA."
                res.optBoolean("auth_required", false) ->
                    pendingTv.text = "Please log in inside SINBHA first (tap App ↗)."
                res.has("reply") || res.has("proposal") -> {
                    val prop = res.optJSONObject("proposal")
                    val reply = res.optString("reply", "").ifBlank {
                        if (prop != null) prop.optString("message", "Please confirm below:") else "Done!"
                    }
                    val receiptObj = res.optJSONObject("action_receipt")
                    val receipt = receiptObj?.optString("evidence", "") ?: ""
                    pendingTv.text = if (receipt.isNotBlank() && receipt != reply) "$reply\n\n✓ $receipt" else reply
                    if (res.optBoolean("task_confirmed", false) || res.has("task_action_performed")) {
                        CoroutineScope(Dispatchers.IO).launch {
                            try { AlarmScheduler.syncAndScheduleUpcoming(this@OverlayBirdService) } catch (_: Exception) {}
                        }
                    }
                    if (prop != null) {
                        renderQuickChatProposalCard(prop)
                    } else if (receiptObj != null && !receiptObj.optBoolean("read_only", false)) {
                        val recSt = receiptObj.optString("status", "").lowercase()
                        val recTool = receiptObj.optString("tool", "").lowercase()
                        val recRoute = receiptObj.optString("route", "").lowercase()
                        val actionTools = setOf(
                            "open_app", "open_url", "open_settings", "type_text", "type_input",
                            "press_keys", "screen_interact", "screen_task", "android_screen_task",
                            "coding_assistant", "desktop_screen_action", "accessibility_action",
                            "scroll_forward", "scroll_backward", "press_back", "press_home",
                            "media_control", "fast_local_relay", "fast_local_app", "fast_local_url",
                            "fast_local_settings"
                        )
                        if (recSt !in listOf("failed", "blocked", "not_installed") && (recTool in actionTools || recRoute in actionTools)) {
                            Handler(Looper.getMainLooper()).postDelayed({
                                if (!hasPendingQuickChatCard && isQuickChatOpen) {
                                    closeQuickChat()
                                }
                            }, 240L)
                        }
                    }
                }
                else -> pendingTv.text = "Error: ${res.optString("error", "Request failed")}"
            }
            qcScrollView?.post { qcScrollView?.fullScroll(View.FOCUS_DOWN) }
        }
    }

    private fun renderQuickChatProposalCard(proposal: JSONObject) {
        val type = proposal.optString("type", "")
        if (type.isBlank()) return
        val box = qcMessagesContainer ?: return
        val density = resources.displayMetrics.density

        hasPendingQuickChatCard = true

        val card = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            background = GradientDrawable().apply {
                shape = GradientDrawable.RECTANGLE
                cornerRadius = 12 * density
                setColor(Color.parseColor("#FFFAF5"))
                setStroke((1.5 * density).toInt(), Color.parseColor("#FBCFE8"))
            }
            setPadding((10 * density).toInt(), (8 * density).toInt(), (10 * density).toInt(), (8 * density).toInt())
            layoutParams = LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT,
                LinearLayout.LayoutParams.WRAP_CONTENT
            ).apply {
                bottomMargin = (6 * density).toInt()
            }
        }

        val actionsRow = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            setPadding(0, (6 * density).toInt(), 0, 0)
        }

        when {
            type == "task_proposal" -> {
                val titleTv = TextView(this).apply {
                    text = "📌 ${proposal.optString("title", "Reminder")}"
                    textSize = 12.5f
                    setTextColor(Color.parseColor("#9D174D"))
                    paint.isFakeBoldText = true
                }
                card.addView(titleTv)

                val dueTv = TextView(this).apply {
                    val disp = proposal.optString("display_due", "")
                    text = if (disp.isNotBlank()) "📅 $disp" else "📅 Ready to schedule"
                    textSize = 11.5f
                    setTextColor(Color.parseColor("#BE123C"))
                    setPadding(0, (2 * density).toInt(), 0, 0)
                }
                card.addView(dueTv)

                var chosenTime = proposal.optString("due_time", "").takeIf { it.isNotBlank() }
                val ambigArr = proposal.optJSONArray("ambiguous_options")
                if (proposal.optBoolean("is_ambiguous", false) && ambigArr != null && ambigArr.length() > 0) {
                    val ambRow = LinearLayout(this).apply {
                        orientation = LinearLayout.HORIZONTAL
                        setPadding(0, (5 * density).toInt(), 0, 0)
                    }
                    for (i in 0 until ambigArr.length()) {
                        val opt = ambigArr.optJSONObject(i) ?: continue
                        val lbl = opt.optString("label", opt.optString("time", "Select"))
                        ambRow.addView(createActionButton(lbl, "#BE123C") {
                            chosenTime = opt.optString("time", "")
                            val d = opt.optString("display", "")
                            if (d.isNotBlank()) dueTv.text = "📅 $d"
                        })
                    }
                    card.addView(ambRow)
                }

                val suggested = proposal.optJSONArray("suggested_reminders")
                val propId = if (proposal.has("id")) proposal.optInt("id", -1) else -1

                val btnConfirm = createActionButton("✓ Confirm", "#10B981") {}
                val btnCancel = createActionButton("✕ Cancel", "#64748B") {}

                btnConfirm.setOnClickListener {
                    btnConfirm.isEnabled = false
                    btnCancel.isEnabled = false
                    serviceScope.launch {
                        val res = apiClient.confirmTaskProposal(if (propId > 0) propId else null, suggested, chosenTime)
                        hasPendingQuickChatCard = false
                        actionsRow.removeAllViews()
                        val statusTv = TextView(this@OverlayBirdService).apply {
                            textSize = 11.5f
                            setTextColor(Color.parseColor("#047857"))
                            paint.isFakeBoldText = true
                            text = if (res != null && res.optBoolean("success", false)) "✓ Confirmed & saved!" else "Could not confirm."
                        }
                        actionsRow.addView(statusTv)
                        if (res != null && res.optBoolean("success", false)) {
                            val r = res.optString("reply", "")
                            if (r.isNotBlank()) appendQuickChatMessage(r, isUser = false)
                            CoroutineScope(Dispatchers.IO).launch {
                                try { AlarmScheduler.syncAndScheduleUpcoming(this@OverlayBirdService) } catch (_: Exception) {}
                            }
                        }
                        qcScrollView?.post { qcScrollView?.fullScroll(View.FOCUS_DOWN) }
                    }
                }
                btnCancel.setOnClickListener {
                    btnConfirm.isEnabled = false
                    btnCancel.isEnabled = false
                    serviceScope.launch {
                        apiClient.cancelTaskProposal()
                        hasPendingQuickChatCard = false
                        actionsRow.removeAllViews()
                        val statusTv = TextView(this@OverlayBirdService).apply {
                            text = "✕ Cancelled"
                            textSize = 11.5f
                            setTextColor(Color.parseColor("#DC2626"))
                        }
                        actionsRow.addView(statusTv)
                    }
                }
                actionsRow.addView(btnConfirm)
                actionsRow.addView(btnCancel)
                card.addView(actionsRow)
            }
            type == "task_complete" || type == "task_delete" || type == "confirm_forget" -> {
                val promptTv = TextView(this).apply {
                    text = proposal.optString("prompt", proposal.optString("task_title", proposal.optString("fact_text", "Confirm action?")))
                    textSize = 12f
                    setTextColor(Color.parseColor("#1E293B"))
                    paint.isFakeBoldText = true
                }
                card.addView(promptTv)

                val btnConfirm = createActionButton("✓ Confirm", "#10B981") {}
                val btnCancel = createActionButton("✕ Cancel", "#64748B") {}
                btnConfirm.setOnClickListener {
                    btnConfirm.isEnabled = false
                    btnCancel.isEnabled = false
                    serviceScope.launch {
                        val res = apiClient.confirmAction("confirm")
                        hasPendingQuickChatCard = false
                        actionsRow.removeAllViews()
                        val r = res?.optString("reply", "✓ Confirmed") ?: "✓ Confirmed"
                        appendQuickChatMessage(r, isUser = false)
                        CoroutineScope(Dispatchers.IO).launch {
                            try { AlarmScheduler.syncAndScheduleUpcoming(this@OverlayBirdService) } catch (_: Exception) {}
                        }
                        qcScrollView?.post { qcScrollView?.fullScroll(View.FOCUS_DOWN) }
                    }
                }
                btnCancel.setOnClickListener {
                    btnConfirm.isEnabled = false
                    btnCancel.isEnabled = false
                    serviceScope.launch {
                        apiClient.confirmAction("cancel")
                        hasPendingQuickChatCard = false
                        actionsRow.removeAllViews()
                        val st = TextView(this@OverlayBirdService).apply { text = "✕ Cancelled"; textSize = 11.5f }
                        actionsRow.addView(st)
                    }
                }
                actionsRow.addView(btnConfirm)
                actionsRow.addView(btnCancel)
                card.addView(actionsRow)
            }
            type.startsWith("confirm_") -> {
                val titleTv = TextView(this).apply {
                    text = "🛡️ ${proposal.optString("action_title", "Confirm Action")}"
                    textSize = 12f
                    setTextColor(Color.parseColor("#9A3412"))
                    paint.isFakeBoldText = true
                }
                card.addView(titleTv)
                val bodyTv = TextView(this).apply {
                    text = proposal.optString("message", "")
                    textSize = 11.5f
                    setTextColor(Color.parseColor("#431407"))
                    setPadding(0, (2 * density).toInt(), 0, 0)
                }
                card.addView(bodyTv)

                val btnConfirm = createActionButton("✓ Yes, proceed", "#10B981") {}
                val btnCancel = createActionButton("✕ Cancel", "#64748B") {}
                btnConfirm.setOnClickListener {
                    btnConfirm.isEnabled = false
                    btnCancel.isEnabled = false
                    actionsRow.removeAllViews()
                    actionsRow.addView(TextView(this@OverlayBirdService).apply {
                        text = "✓ Confirmed"
                        textSize = 11.5f
                        setTextColor(Color.parseColor("#047857"))
                    })
                    submitQuickChatMessage("yes, proceed")
                }
                btnCancel.setOnClickListener {
                    btnConfirm.isEnabled = false
                    btnCancel.isEnabled = false
                    actionsRow.removeAllViews()
                    actionsRow.addView(TextView(this@OverlayBirdService).apply {
                        text = "✕ Cancelled"
                        textSize = 11.5f
                        setTextColor(Color.parseColor("#DC2626"))
                    })
                    submitQuickChatMessage("cancel")
                }
                actionsRow.addView(btnConfirm)
                actionsRow.addView(btnCancel)
                card.addView(actionsRow)
            }
            else -> {
                hasPendingQuickChatCard = false
                return
            }
        }

        box.addView(card)
        qcScrollView?.post { qcScrollView?.fullScroll(View.FOCUS_DOWN) }
    }

    private fun showOverlayBird() {
        removeOverlayView()
        clearTransparencyTimer()
        isReminderActive = true
        isQuickChatOpen = false
        isEdgeTucked = false

        val (screenWidth, screenHeight) = getScreenDimensions()
        val density = resources.displayMetrics.density

        val layoutFlag = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY
        } else {
            @Suppress("DEPRECATION")
            WindowManager.LayoutParams.TYPE_PHONE
        }

        val perchStartX = -(16 * density).toInt()
        val perchStartY = getLeftPerchY(screenHeight, density)

        // Tightly bounds view to prevent blocking clicks anywhere else
        windowParams = WindowManager.LayoutParams(
            WindowManager.LayoutParams.WRAP_CONTENT,
            WindowManager.LayoutParams.WRAP_CONTENT,
            layoutFlag,
            WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE or
                    WindowManager.LayoutParams.FLAG_NOT_TOUCH_MODAL or
                    WindowManager.LayoutParams.FLAG_LAYOUT_NO_LIMITS or
                    WindowManager.LayoutParams.FLAG_SHOW_WHEN_LOCKED or
                    WindowManager.LayoutParams.FLAG_TURN_SCREEN_ON,
            PixelFormat.TRANSLUCENT
        ).apply {
            gravity = Gravity.TOP or Gravity.START
            x = perchStartX
            y = perchStartY
        }

        val container = object : FrameLayout(this) {
            override fun dispatchTouchEvent(ev: MotionEvent): Boolean {
                if (ev.action == MotionEvent.ACTION_OUTSIDE && isQuickChatOpen && !hasPendingQuickChatCard) {
                    closeQuickChat()
                    return true
                }
                return super.dispatchTouchEvent(ev)
            }
        }
        container.setOnTouchListener { _, ev ->
            if (ev.action == MotionEvent.ACTION_OUTSIDE && isQuickChatOpen && !hasPendingQuickChatCard) {
                closeQuickChat()
                true
            } else {
                false
            }
        }

        // Bird Sprite View
        val birdIv = ImageView(this).apply {
            id = View.generateViewId()
            scaleType = ImageView.ScaleType.FIT_CENTER
            setImageResource(R.drawable.bird_landed)
            layoutParams = FrameLayout.LayoutParams((78 * density).toInt(), (110 * density).toInt()).apply {
                gravity = Gravity.TOP or Gravity.START
            }
        }
        birdImageView = birdIv

        // Reminder Note Card
        val card = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            val bg = GradientDrawable().apply {
                shape = GradientDrawable.RECTANGLE
                cornerRadius = 18 * density
                setColor(Color.WHITE)
                setStroke((1.5 * density).toInt(), Color.parseColor("#FCE7F3"))
            }
            background = bg
            setPadding((14 * density).toInt(), (10 * density).toInt(), (14 * density).toInt(), (10 * density).toInt())
            elevation = 16 * density
            alpha = 0f
            visibility = View.GONE

            layoutParams = FrameLayout.LayoutParams(
                (245 * density).toInt(),
                FrameLayout.LayoutParams.WRAP_CONTENT
            ).apply {
                topMargin = (108 * density).toInt()
            }
        }
        cardLayout = card

        // Task Title
        val titleTv = TextView(this).apply {
            text = currentTaskTitle
            textSize = 14f
            setTextColor(Color.parseColor("#0F172A"))
            paint.isFakeBoldText = true
            maxLines = 2
        }
        card.addView(titleTv)

        // Due text
        val dueTv = TextView(this).apply {
            text = currentDueText
            textSize = 12f
            setTextColor(Color.parseColor("#EC4899"))
            setPadding(0, (2 * density).toInt(), 0, (6 * density).toInt())
        }
        card.addView(dueTv)

        // Action Buttons Row: Done, Snooze, Chat, Dismiss
        val actionsRow = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
        }

        val btnDone = createActionButton("✓ Done", "#10B981") {
            handleDoneAction()
        }
        val btnSnooze = createActionButton("⏰ Snooze ▾", "#F59E0B") {
            // Toggled below
        }
        val btnChat = createActionButton("💬 Chat", "#EC4899") {
            handleOpenChatAction()
        }
        val btnDismiss = createActionButton("✕", "#64748B") {
            dismissBirdGracefully()
        }

        actionsRow.addView(btnDone)
        actionsRow.addView(btnSnooze)
        actionsRow.addView(btnChat)
        actionsRow.addView(btnDismiss)
        card.addView(actionsRow)

        // Expandable Snooze Options Panel (1m, 2m, custom minutes)
        var selectedSnoozeMins = 2
        val snoozePanel = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            visibility = View.GONE
            setPadding(0, (8 * density).toInt(), 0, 0)
        }

        val snoozeHeaderTv = TextView(this).apply {
            text = "⏰ Snooze for:"
            textSize = 11f
            setTextColor(Color.parseColor("#D97706"))
            paint.isFakeBoldText = true
            setPadding(0, 0, 0, (4 * density).toInt())
        }
        snoozePanel.addView(snoozeHeaderTv)

        // Preset Chips Row: 1m, 2m, 5m, 15m, 30m
        val quickChipsRow = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            setPadding(0, 0, 0, (6 * density).toInt())
        }

        val presets = listOf(1, 2, 5, 15, 30)
        for (mins in presets) {
            val chip = TextView(this).apply {
                text = "${mins}m"
                textSize = 11f
                setTextColor(Color.parseColor("#92400E"))
                paint.isFakeBoldText = true
                setPadding((7 * density).toInt(), (4 * density).toInt(), (7 * density).toInt(), (4 * density).toInt())
                background = GradientDrawable().apply {
                    shape = GradientDrawable.RECTANGLE
                    cornerRadius = 8 * density
                    setColor(Color.parseColor("#FEF3C7"))
                    setStroke((1 * density).toInt(), Color.parseColor("#FDE68A"))
                }
                layoutParams = LinearLayout.LayoutParams(
                    LinearLayout.LayoutParams.WRAP_CONTENT,
                    LinearLayout.LayoutParams.WRAP_CONTENT
                ).apply {
                    marginEnd = (5 * density).toInt()
                }
                setOnClickListener {
                    handleSnoozeAction(mins)
                }
            }
            quickChipsRow.addView(chip)
        }
        snoozePanel.addView(quickChipsRow)

        // Custom Stepper Row: [-] [ 2 min ] [+] [ Set ✓ ]
        val customStepperRow = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
        }

        val customMinsTv = TextView(this).apply {
            text = "$selectedSnoozeMins min"
            textSize = 12f
            setTextColor(Color.parseColor("#0F172A"))
            paint.isFakeBoldText = true
            gravity = Gravity.CENTER
            setPadding((8 * density).toInt(), (2 * density).toInt(), (8 * density).toInt(), (2 * density).toInt())
        }

        val btnMinus = createSmallButton("－") {
            if (selectedSnoozeMins > 1) {
                selectedSnoozeMins--
                customMinsTv.text = "$selectedSnoozeMins min"
            }
        }

        val btnPlus = createSmallButton("＋") {
            if (selectedSnoozeMins < 1440) {
                selectedSnoozeMins++
                customMinsTv.text = "$selectedSnoozeMins min"
            }
        }

        val btnSetCustom = TextView(this).apply {
            text = "Set ✓"
            textSize = 11f
            setTextColor(Color.WHITE)
            paint.isFakeBoldText = true
            setPadding((10 * density).toInt(), (4 * density).toInt(), (10 * density).toInt(), (4 * density).toInt())
            background = GradientDrawable().apply {
                shape = GradientDrawable.RECTANGLE
                cornerRadius = 8 * density
                setColor(Color.parseColor("#F59E0B"))
            }
            layoutParams = LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.WRAP_CONTENT,
                LinearLayout.LayoutParams.WRAP_CONTENT
            ).apply {
                marginStart = (6 * density).toInt()
            }
            setOnClickListener {
                handleSnoozeAction(selectedSnoozeMins)
            }
        }

        customStepperRow.addView(btnMinus)
        customStepperRow.addView(customMinsTv)
        customStepperRow.addView(btnPlus)
        customStepperRow.addView(btnSetCustom)
        snoozePanel.addView(customStepperRow)

        card.addView(snoozePanel)

        btnSnooze.setOnClickListener {
            snoozePanel.visibility = if (snoozePanel.visibility == View.VISIBLE) View.GONE else View.VISIBLE
        }

        container.addView(card)
        container.addView(birdIv)
        rootView = container

        try {
            windowManager.addView(container, windowParams)
        } catch (e: Exception) {
            e.printStackTrace()
            stopSelf()
            return
        }

        // Draggable gesture on bird
        setupDragListener(birdIv)

        // Wing flapping timer
        startFlappingAnimation()

        // Flight trajectory animation
        if (isReduceMotionEnabled()) {
            // Resting position with gentle fade-in
            windowParams?.x = (screenWidth - (250 * density)).toInt().coerceAtLeast(30)
            windowParams?.y = (screenHeight * 0.22).toInt()
            windowManager.updateViewLayout(container, windowParams)
            birdIv.setImageResource(R.drawable.bird_landed)
            card.visibility = View.VISIBLE
            card.alpha = 1f
        } else {
            startCurvedFlightAnimation(screenWidth, screenHeight, density)
        }
    }

    private fun createActionButton(label: String, colorHex: String, onClick: () -> Unit): TextView {
        val density = resources.displayMetrics.density
        return TextView(this).apply {
            text = label
            textSize = 11f
            setTextColor(Color.WHITE)
            paint.isFakeBoldText = true
            setPadding((8 * density).toInt(), (5 * density).toInt(), (8 * density).toInt(), (5 * density).toInt())
            val bg = GradientDrawable().apply {
                shape = GradientDrawable.RECTANGLE
                cornerRadius = 10 * density
                setColor(Color.parseColor(colorHex))
            }
            background = bg
            layoutParams = LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.WRAP_CONTENT,
                LinearLayout.LayoutParams.WRAP_CONTENT
            ).apply {
                marginEnd = (6 * density).toInt()
            }
            setOnClickListener { onClick() }
        }
    }

    private fun createSmallButton(symbol: String, onClick: () -> Unit): TextView {
        val density = resources.displayMetrics.density
        return TextView(this).apply {
            text = symbol
            textSize = 13f
            setTextColor(Color.parseColor("#475569"))
            paint.isFakeBoldText = true
            gravity = Gravity.CENTER
            setPadding((8 * density).toInt(), (2 * density).toInt(), (8 * density).toInt(), (2 * density).toInt())
            val bg = GradientDrawable().apply {
                shape = GradientDrawable.RECTANGLE
                cornerRadius = 6 * density
                setColor(Color.parseColor("#F1F5F9"))
                setStroke((1 * density).toInt(), Color.parseColor("#CBD5E1"))
            }
            background = bg
            setOnClickListener { onClick() }
        }
    }

    private fun setupDragListener(view: View, onTap: (() -> Unit)? = null) {
        var initialX = 0
        var initialY = 0
        var touchX = 0f
        var touchY = 0f
        var hasDragged = false

        view.setOnTouchListener { _, event ->
            val params = windowParams ?: return@setOnTouchListener false
            when (event.action) {
                MotionEvent.ACTION_DOWN -> {
                    initialX = params.x
                    initialY = params.y
                    touchX = event.rawX
                    touchY = event.rawY
                    hasDragged = false
                    true
                }
                MotionEvent.ACTION_MOVE -> {
                    val dx = event.rawX - touchX
                    val dy = event.rawY - touchY
                    if (hypot(dx.toDouble(), dy.toDouble()) > 12.0) {
                        hasDragged = true
                        clearTransparencyTimer()
                        birdImageView?.alpha = 1.0f
                        params.x = initialX + dx.toInt()
                        params.y = initialY + dy.toInt()
                        try {
                            rootView?.let { windowManager.updateViewLayout(it, params) }
                        } catch (_: Exception) {}
                    }
                    true
                }
                MotionEvent.ACTION_UP -> {
                    if (!hasDragged) {
                        onTap?.invoke()
                    } else if (!isReminderActive) {
                        val (_, sh) = getScreenDimensions()
                        val density = resources.displayMetrics.density
                        customPerchY = params.y.coerceIn((36 * density).toInt(), (sh - (100 * density).toInt()).coerceAtLeast(100))
                        perchYFraction = if (sh > 0) customPerchY.toFloat() / sh.toFloat() else -1f
                        if (isLandscapeOrVideoActive()) {
                            manualVideoDragOverride = true
                        }
                        if (!isQuickChatOpen) {
                            scheduleTransparencyTimerAfterClose()
                        }
                    }
                    true
                }
                else -> false
            }
        }
    }

    private fun startFlappingAnimation() {
        stopFlappingAnimation()
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) {
            try {
                val src = ImageDecoder.createSource(resources, R.drawable.bird_fly_alpha)
                val drawable = ImageDecoder.decodeDrawable(src)
                if (drawable is AnimatedImageDrawable) {
                    birdImageView?.setImageDrawable(drawable)
                    drawable.start()
                    return
                }
            } catch (_: Throwable) {}
        }
        flapHandler = Handler(Looper.getMainLooper())
        val flapRunnable = object : Runnable {
            override fun run() {
                birdImageView?.let { iv ->
                    iv.setImageResource(flapSprites[flapIndex % flapSprites.size])
                    flapIndex++
                }
                flapHandler?.postDelayed(this, 130)
            }
        }
        flapHandler?.post(flapRunnable)
    }

    private fun stopFlappingAnimation() {
        flapHandler?.removeCallbacksAndMessages(null)
        flapHandler = null
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) {
            val d = birdImageView?.drawable
            if (d is AnimatedImageDrawable) {
                try { d.stop() } catch (_: Exception) {}
            }
        }
    }

    private fun startCurvedFlightAnimation(screenWidth: Int, screenHeight: Int, density: Float) {
        val startX = -(16 * density)
        val startY = getLeftPerchY(screenHeight, density).toFloat()
        val targetX = (screenWidth - (255 * density)).coerceAtLeast(20f)
        val targetY = (screenHeight * 0.20).toFloat()
        val controlX = (screenWidth * 0.45).toFloat()
        val controlY = (screenHeight * 0.10).toFloat()

        flightAnimator = ValueAnimator.ofFloat(0f, 1f).apply {
            duration = 2100
            interpolator = DecelerateInterpolator()
            addUpdateListener { animator ->
                val t = animator.animatedValue as Float
                val currentX = (1 - t) * (1 - t) * startX + 2 * (1 - t) * t * controlX + t * t * targetX
                val currentY = (1 - t) * (1 - t) * startY + 2 * (1 - t) * t * controlY + t * t * targetY

                windowParams?.let { params ->
                    params.x = currentX.toInt()
                    params.y = currentY.toInt()
                    try {
                        rootView?.let { windowManager.updateViewLayout(it, params) }
                    } catch (_: Exception) {}
                }
            }
            addListener(object : AnimatorListenerAdapter() {
                override fun onAnimationEnd(animation: Animator) {
                    stopFlappingAnimation()
                    birdImageView?.setImageResource(R.drawable.bird_landed)
                    cardLayout?.let { card ->
                        card.visibility = View.VISIBLE
                        card.animate().alpha(1f).setDuration(300).start()
                    }
                }
            })
            start()
        }
    }

    private fun handleDoneAction() {
        if (currentTaskId > 0) {
            serviceScope.launch {
                apiClient.markTaskDone(currentTaskId)
            }
        }
        dismissBirdGracefully()
    }

    private fun handleSnoozeAction(minutes: Int = 15) {
        if (currentTaskId > 0) {
            val triggerAtMillis = System.currentTimeMillis() + minutes * 60 * 1000L
            val snoozeRemId = "snooze_$currentTaskId"
            val dueLabel = "Snoozed (${minutes}m)"

            AlarmScheduler.scheduleExactAlarm(
                this,
                currentTaskId,
                currentTaskTitle,
                dueLabel,
                snoozeRemId,
                triggerAtMillis
            )
            AlarmScheduler.addOrUpdateCachedReminder(
                this,
                currentTaskId,
                currentTaskTitle,
                dueLabel,
                snoozeRemId,
                triggerAtMillis
            )

            serviceScope.launch {
                apiClient.snoozeReminder(currentTaskId, minutes)
            }
        }
        dismissBirdGracefully()
    }

    private fun handleOpenChatAction() {
        val launchIntent = packageManager.getLaunchIntentForPackage(packageName)?.apply {
            flags = Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_SINGLE_TOP
            putExtra("open_task_id", currentTaskId)
        }
        if (launchIntent != null) {
            startActivity(launchIntent)
        }
        dismissBirdGracefully()
    }

    private fun dismissBirdGracefully() {
        cardLayout?.animate()?.alpha(0f)?.setDuration(180)?.start()
        startFlappingAnimation()

        val params = windowParams
        val currentX = params?.x?.toFloat() ?: 0f
        val currentY = params?.y?.toFloat() ?: 0f

        val (screenWidth, screenHeight) = getScreenDimensions()
        val density = resources.displayMetrics.density
        val perchX = -(18 * density)
        val perchY = getLeftPerchY(screenHeight, density).toFloat()
        val controlX = (currentX * 0.45f).coerceAtLeast(20f)
        val controlY = ((currentY + perchY) * 0.5f - 60 * density).coerceAtLeast(20f)

        flightAnimator?.cancel()
        flightAnimator = ValueAnimator.ofFloat(0f, 1f).apply {
            duration = 1150
            interpolator = DecelerateInterpolator()
            addUpdateListener { anim ->
                val t = anim.animatedValue as Float
                params?.let { p ->
                    p.x = ((1 - t) * (1 - t) * currentX + 2 * (1 - t) * t * controlX + t * t * perchX).toInt()
                    p.y = ((1 - t) * (1 - t) * currentY + 2 * (1 - t) * t * controlY + t * t * perchY).toInt()
                    try {
                        rootView?.let { windowManager.updateViewLayout(it, p) }
                    } catch (_: Exception) {}
                }
            }
            addListener(object : AnimatorListenerAdapter() {
                override fun onAnimationEnd(animation: Animator) {
                    showIdlePerchedBird()
                }
            })
            start()
        }
    }

    private fun removeOverlayView() {
        clearTransparencyTimer()
        perchSlideAnimator?.cancel()
        stopFlappingAnimation()
        flightAnimator?.cancel()
        if (rootView != null) {
            try {
                windowManager.removeView(rootView)
            } catch (_: Exception) {}
            rootView = null
        }
        birdImageView = null
        cardLayout = null
        quickChatLayout = null
        qcMessagesContainer = null
        qcScrollView = null
        qcInputEditText = null
        qcSendButton = null
    }

    private fun createNotificationChannel() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            val channel = NotificationChannel(
                NOTIFICATION_CHANNEL_ID,
                "SINBHA Companion Overlay",
                NotificationManager.IMPORTANCE_LOW
            ).apply {
                description = "Keeps active companion bird visible over apps"
            }
            val manager = getSystemService(NotificationManager::class.java)
            manager.createNotificationChannel(channel)
        }
    }

    private fun buildForegroundNotification(): Notification {
        val launchIntent = packageManager.getLaunchIntentForPackage(packageName)?.apply {
            flags = Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_SINGLE_TOP
        }
        val pOpenApp = PendingIntent.getActivity(
            this,
            0,
            launchIntent,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
        )

        val hideIntent = Intent(this, OverlayBirdService::class.java).apply {
            action = ACTION_STOP_OVERLAY
            putExtra(EXTRA_USER_EXPLICIT_STOP, true)
        }
        val pHide = PendingIntent.getService(
            this,
            1,
            hideIntent,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
        )

        return NotificationCompat.Builder(this, NOTIFICATION_CHANNEL_ID)
            .setContentTitle("SINBHA Quick Text Bird 24/7")
            .setContentText("Quetzal ready at screen edge — tap to open SINBHA")
            .setSmallIcon(R.drawable.ic_sinbha)
            .setContentIntent(pOpenApp)
            .addAction(android.R.drawable.ic_menu_close_clear_cancel, "Hide Bird", pHide)
            .setPriority(NotificationCompat.PRIORITY_LOW)
            .setOngoing(true)
            .build()
    }

    override fun onDestroy() {
        super.onDestroy()
        isServiceRunning = false
        videoWatchHandler.removeCallbacksAndMessages(null)
        removeOverlayView()
        serviceScope.cancel()
    }
}
