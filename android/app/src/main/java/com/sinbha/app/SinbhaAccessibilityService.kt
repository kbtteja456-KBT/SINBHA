package com.sinbha.app

import android.accessibilityservice.AccessibilityService
import android.accessibilityservice.GestureDescription
import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context
import android.content.Intent
import android.graphics.Bitmap
import android.graphics.Color
import android.graphics.Path
import android.graphics.PixelFormat
import android.graphics.Rect
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import android.util.Base64
import android.util.Log
import android.view.Gravity
import android.view.LayoutInflater
import android.view.View
import android.view.WindowManager
import android.view.accessibility.AccessibilityEvent
import android.view.accessibility.AccessibilityNodeInfo
import android.widget.Button
import android.widget.LinearLayout
import android.widget.TextView
import org.json.JSONArray
import org.json.JSONObject
import java.io.ByteArrayOutputStream
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.regex.Pattern

/**
 * Step D1: Android Screen Agent Accessibility Service
 * 
 * Capabilities:
 * - Reads screen structure from Accessibility Node Tree (text and element roles)
 * - Actions: tap element, tap coordinates, type text, scroll, back, home, open app
 * - Never-touch list for banking, UPI, payment apps, and password managers
 * - Strictly rejects passwords, OTPs, and credit card numbers
 * - Floating "SINBHA is controlling your phone" indicator with emergency STOP button
 * - Real-time step results reported to companion service
 */
class SinbhaAccessibilityService : AccessibilityService() {

    companion object {
        private const val TAG = "SinbhaAccessibility"

        @Volatile
        var instance: SinbhaAccessibilityService? = null
            private set

        fun isRunning(): Boolean = instance != null

        // Never-touch list: Banking, UPI, payment apps, and password managers
        val NEVER_TOUCH_PACKAGES = setOf(
            // UPI & Payments (India & Global)
            "com.google.android.apps.nbu.paisa.user", // Google Pay (Tez)
            "com.phonepe.app",                       // PhonePe
            "net.one97.paytm",                       // Paytm
            "in.org.npci.upiapp",                    // BHIM UPI
            "com.dreamplug.androidapp",              // CRED
            "com.freecharge.android",                // Freecharge
            "com.mobikwik_new",                      // MobiKwik
            "com.paypal.android.p2pmobile",          // PayPal
            // Indian Banking Apps
            "com.sbi.lotusintouch",                  // YONO SBI
            "com.hdfcbank.android",                  // HDFC Bank MobileBanking
            "com.csam.icici.bank.imobile",           // iMobile Pay by ICICI
            "com.axis.mobile",                       // Axis Mobile
            "com.kotak.mobile",                      // Kotak - 811 & Mobile Banking
            "com.bankofbaroda.mconnect",             // bob World
            "com.canarabank.mobility",               // Canara ai1
            "com.pnb.pnbone",                        // PNB ONE
            "com.unionbank.ecommerce.mobile.android", // Vyom Union Bank
            // Password Managers & 2FA Authenticators
            "com.x8bit.bitwarden",                   // Bitwarden
            "com.agilebits.onepassword",             // 1Password
            "com.lastpass.lpandroid",                // LastPass
            "com.dashlane",                          // Dashlane
            "com.nordpass.android",                  // NordPass
            "keepass2android.keepass2android",       // KeePass2Android
            "com.google.android.apps.authenticator2",// Google Authenticator
            "com.authy.authy",                       // Authy
            "com.microsoft.authenticator"            // Microsoft Authenticator
        )

        // Actions gated for safety (Section 14A & D1 Invariants)
        val GATED_ACTION_VERBS = setOf(
            "send", "post", "submit", "buy", "pay", "delete", "remove", "install", "share", "transfer"
        )

        // Step M1+M2: Window state change listener for launch verification
        @Volatile
        private var lastWindowStateTime: Long = 0L

        @Volatile
        private var lastTopPackage: String = ""

        fun getLastWindowStateChange(): Pair<String, Long> {
            return Pair(lastTopPackage, lastWindowStateTime)
        }

        /**
         * Route 4: Launch via Accessibility Service context (bypasses Background Activity Start restriction).
         */
        fun launchIntentFromAccessibility(intent: Intent): Boolean {
            val s = instance ?: return false
            return try {
                intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_CLEAR_TOP)
                s.startActivity(intent)
                true
            } catch (e: Exception) {
                Log.e(TAG, "Failed to launch intent from accessibility service: ${e.message}")
                false
            }
        }
    }

    private var currentPackage: String = ""
    private var isControlling: Boolean = false
    private var windowManager: WindowManager? = null
    private var overlayView: View? = null
    private val mainHandler = Handler(Looper.getMainLooper())

    override fun onServiceConnected() {
        super.onServiceConnected()
        instance = this
        Log.i(TAG, "🌸 SinbhaAccessibilityService connected and ready.")
    }

    override fun onAccessibilityEvent(event: AccessibilityEvent?) {
        if (event == null) return
        val pkg = event.packageName?.toString() ?: ""
        if (pkg.isNotEmpty()) {
            currentPackage = pkg
            lastTopPackage = pkg
            lastWindowStateTime = System.currentTimeMillis()
        }
    }

    override fun onInterrupt() {
        Log.w(TAG, "SinbhaAccessibilityService interrupted.")
        hideControlIndicator()
    }

    override fun onDestroy() {
        super.onDestroy()
        hideControlIndicator()
        instance = null
        Log.i(TAG, "SinbhaAccessibilityService destroyed.")
    }

    fun getCurrentPackageName(): String {
        return currentPackage.ifEmpty {
            rootInActiveWindow?.packageName?.toString() ?: ""
        }
    }

    fun isCurrentAppNeverTouch(): Boolean {
        val pkg = getCurrentPackageName().lowercase()
        return NEVER_TOUCH_PACKAGES.any { it.lowercase() == pkg }
    }

    // =========================================================================
    // 1. SCREEN TREE READING (Text & Element Structure over Pixels)
    // =========================================================================

    /**
     * Traverses the active window and builds a structured JSON accessibility tree.
     * Respects privacy: never dumps password fields or sensitive banking windows.
     */
    fun dumpScreenTree(): JSONObject {
        val result = JSONObject()
        val pkg = getCurrentPackageName()
        result.put("package", pkg)

        if (isCurrentAppNeverTouch()) {
            result.put("success", false)
            result.put("error", "NEVER_TOUCH_APP")
            result.put("message", "Inspection blocked: active app '$pkg' is in the safety never-touch list.")
            return result
        }

        val rootNode = rootInActiveWindow
        if (rootNode == null) {
            result.put("success", false)
            result.put("error", "ROOT_NODE_NULL")
            result.put("message", "Could not retrieve root accessibility node (window may be secure or transitioning).")
            return result
        }

        val nodesArray = JSONArray()
        val visibleTextBuilder = StringBuilder()
        val screenMeta = JSONObject().apply {
            put("url", "")
            put("can_scroll_forward", false)
            put("can_scroll_backward", false)
            put("visited", 0)
            put("deadline_ms", SystemClock.uptimeMillis() + 1600L)
        }

        try {
            traverseNode(rootNode, nodesArray, visibleTextBuilder, 0, false, screenMeta)
            result.put("success", true)
            result.put("package", pkg)
            result.put("url", screenMeta.optString("url", ""))
            result.put("can_scroll_forward", screenMeta.optBoolean("can_scroll_forward", false))
            result.put("can_scroll_backward", screenMeta.optBoolean("can_scroll_backward", false))
            result.put("nodes_count", nodesArray.length())
            result.put("nodes", nodesArray)
            result.put("visible_text", visibleTextBuilder.toString().trim())
            result.put("is_untrusted_data", true)
        } catch (e: Exception) {
            result.put("success", false)
            result.put("error", e.message ?: "Failed to traverse node tree")
        } finally {
            rootNode.recycle()
        }

        return result
    }

    private fun traverseNode(
        node: AccessibilityNodeInfo,
        nodesArray: JSONArray,
        textBuilder: StringBuilder,
        depth: Int = 0,
        hasClickableAncestor: Boolean = false,
        screenMeta: JSONObject? = null
    ) {
        if (!node.isVisibleToUser || depth > 35) return
        if (screenMeta != null) {
            val visited = screenMeta.optInt("visited", 0) + 1
            if (visited > 1100 || nodesArray.length() >= 260) return
            if ((visited % 25 == 0) && SystemClock.uptimeMillis() > screenMeta.optLong("deadline_ms", Long.MAX_VALUE)) return
            screenMeta.put("visited", visited)
        }

        val text = node.text?.toString()?.trim() ?: ""
        val contentDesc = node.contentDescription?.toString()?.trim() ?: ""
        val viewId = node.viewIdResourceName ?: ""
        val isPassword = node.isPassword
        val isClickable = node.isClickable
        val isEditable = node.isEditable
        val isScrollable = node.isScrollable
        val isCheckable = node.isCheckable

        if (isScrollable && screenMeta != null) {
            screenMeta.put("can_scroll_forward", true)
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.LOLLIPOP) {
                for (act in node.actionList) {
                    if (act.id == AccessibilityNodeInfo.ACTION_SCROLL_BACKWARD) {
                        screenMeta.put("can_scroll_backward", true)
                    }
                }
            }
        }
        val lowId = viewId.lowercase()
        if (screenMeta != null && screenMeta.optString("url", "").isEmpty() &&
            text.isNotEmpty() && !isPassword &&
            (lowId.contains("url_bar") || lowId.contains("address_bar") || lowId.contains("omnibox") || lowId.contains("location_bar"))
        ) {
            screenMeta.put("url", text)
        }

        val bounds = Rect()
        node.getBoundsInScreen(bounds)

        // Record only informative or interactive nodes with visible area (prunes layout bloat by ~65%)
        val hasContentOrInteraction = text.isNotEmpty() || contentDesc.isNotEmpty() || isClickable || isEditable || isCheckable || isScrollable || isPassword
        if (hasContentOrInteraction && bounds.width() > 0 && bounds.height() > 0 && nodesArray.length() < 260) {
            val nodeObj = JSONObject()
            nodeObj.put("class", node.className?.toString() ?: "")
            nodeObj.put("view_id", viewId)
            nodeObj.put("bounds", JSONObject().apply {
                put("left", bounds.left)
                put("top", bounds.top)
                put("right", bounds.right)
                put("bottom", bounds.bottom)
                put("center_x", bounds.centerX())
                put("center_y", bounds.centerY())
            })
            nodeObj.put("is_clickable", isClickable)
            nodeObj.put("has_clickable_ancestor", hasClickableAncestor)
            nodeObj.put("is_editable", isEditable)
            nodeObj.put("is_scrollable", isScrollable)
            nodeObj.put("is_checkable", isCheckable)
            nodeObj.put("is_checked", node.isChecked)
            nodeObj.put("is_password", isPassword)

            // Strictly scrub password fields from text tree
            if (isPassword) {
                nodeObj.put("text", "••••••••")
                nodeObj.put("content_desc", "[PASSWORD FIELD]")
            } else {
                nodeObj.put("text", text)
                nodeObj.put("content_desc", contentDesc)
                if (text.isNotEmpty() && textBuilder.length < 6000) {
                    textBuilder.append(text).append("\n")
                } else if (contentDesc.isNotEmpty() && textBuilder.length < 6000) {
                    textBuilder.append(contentDesc).append("\n")
                }
            }

            nodesArray.put(nodeObj)
        }

        val childHasClickable = hasClickableAncestor || isClickable
        for (i in 0 until node.childCount) {
            val child = node.getChild(i) ?: continue
            traverseNode(child, nodesArray, textBuilder, depth + 1, childHasClickable, screenMeta)
            child.recycle()
        }
    }

    // =========================================================================
    // 2. ELEMENT & GESTURE ACTIONS
    // =========================================================================

    /**
     * Taps an element matching accessible text, contentDescription, or view_id.
     */
    fun tapElement(target: String): JSONObject {
        val result = JSONObject()
        val pkg = getCurrentPackageName()

        if (isCurrentAppNeverTouch()) {
            return result.apply {
                put("success", false)
                put("error", "NEVER_TOUCH_APP")
                put("message", "Tap refused: active app '$pkg' is in the safety never-touch list.")
            }
        }

        val rootNode = rootInActiveWindow ?: return result.apply {
            put("success", false)
            put("error", "NO_ROOT_NODE")
            put("message", "Cannot tap: no active window found.")
        }

        showControlIndicator("Tapping '$target'...")

        val cleanTarget = target.trim().lowercase()
        val matchedNode = findBestMatchingNode(rootNode, cleanTarget)

        if (matchedNode != null) {
            val clicked = performClickWithFallback(matchedNode)
            matchedNode.recycle()
            rootNode.recycle()
            return result.apply {
                put("success", clicked)
                put("action", "tap_element")
                put("target", target)
                put("status", if (clicked) "tap_sent" else "failed")
                put("message", if (clicked) "tap sent" else "Failed to click node for '$target'")
            }
        }

        rootNode.recycle()
        return result.apply {
            put("success", false)
            put("error", "ELEMENT_NOT_FOUND")
            put("message", "Element matching '$target' was not found on screen.")
        }
    }

    private fun targetAliasesForMatch(target: String): List<String> {
        val t = target.trim().lowercase()
        return when (t) {
            "+" -> listOf("+", "plus", "add")
            "plus" -> listOf("plus", "+")
            "-" -> listOf("-", "minus", "subtract")
            "minus" -> listOf("minus", "-")
            "=" -> listOf("=", "equals", "equal")
            "equals" -> listOf("equals", "=")
            "*", "×", "x" -> listOf(t, "multiply", "times", "×")
            "/", "÷" -> listOf(t, "divide", "÷")
            "back", "backspace", "del" -> listOf(t, "delete", "backspace")
            "search" -> listOf("search", "search youtube", "search or type", "find")
            else -> listOf(t)
        }
    }

    private fun findBestMatchingNode(root: AccessibilityNodeInfo, target: String): AccessibilityNodeInfo? {
        val aliases = targetAliasesForMatch(target)
        val candidates = mutableListOf<Pair<Int, AccessibilityNodeInfo>>()
        val targetAsksUrlBar = target.contains("url") || target.contains("address") || target.contains("omnibox")

        fun collect(node: AccessibilityNodeInfo, depth: Int) {
            if (!node.isVisibleToUser || depth > 35) return
            val text = node.text?.toString()?.trim()?.lowercase() ?: ""
            val desc = node.contentDescription?.toString()?.trim()?.lowercase() ?: ""
            val viewId = node.viewIdResourceName?.lowercase() ?: ""
            val bounds = Rect()
            node.getBoundsInScreen(bounds)
            val hasArea = bounds.width() > 0 && bounds.height() > 0

            var matchScore = 0
            if (hasArea) {
                for (cand in aliases) {
                    if (text == cand || desc == cand || viewId.endsWith("/$cand") || viewId == cand) {
                        matchScore = maxOf(matchScore, 100)
                    } else if (
                        (text.isNotEmpty() && (" $text ".contains(" $cand ") || text.startsWith("$cand "))) ||
                        (desc.isNotEmpty() && (" $desc ".contains(" $cand ") || desc.startsWith("$cand ")))
                    ) {
                        matchScore = maxOf(matchScore, 60)
                    } else if (
                        (text.isNotEmpty() && text.contains(cand)) ||
                        (desc.isNotEmpty() && desc.contains(cand))
                    ) {
                        matchScore = maxOf(matchScore, 30)
                    }
                }
            }

            if (matchScore > 0) {
                var clickableReachable = node.isClickable || node.isCheckable || node.isEditable
                if (!clickableReachable) {
                    var p = node.parent
                    var steps = 0
                    while (p != null && steps < 4) {
                        if (p.isClickable) {
                            clickableReachable = true
                            break
                        }
                        p = p.parent
                        steps++
                    }
                }
                if (clickableReachable) matchScore += 35
                if (!targetAsksUrlBar && (viewId.contains("url_bar") || viewId.contains("omnibox"))) {
                    matchScore -= 40
                }
                candidates.add(Pair(matchScore, AccessibilityNodeInfo.obtain(node)))
            }

            for (i in 0 until node.childCount) {
                val child = node.getChild(i) ?: continue
                collect(child, depth + 1)
                child.recycle()
            }
        }

        collect(root, 0)
        if (candidates.isEmpty()) return null
        val best = candidates.maxByOrNull { it.first }
        for (pair in candidates) {
            if (pair !== best) pair.second.recycle()
        }
        return best?.second
    }

    private fun performClickWithFallback(node: AccessibilityNodeInfo): Boolean {
        // Try direct ACTION_CLICK on node or its clickable parents
        var curr: AccessibilityNodeInfo? = node
        while (curr != null) {
            if (curr.isClickable) {
                val ok = curr.performAction(AccessibilityNodeInfo.ACTION_CLICK)
                if (ok) return true
            }
            curr = curr.parent
        }

        // Fallback to coordinate gesture tap on center
        val bounds = Rect()
        node.getBoundsInScreen(bounds)
        if (bounds.width() > 0 && bounds.height() > 0) {
            return tapCoordinatesSync(bounds.centerX().toFloat(), bounds.centerY().toFloat())
        }
        return false
    }

    /**
     * Taps exact screen coordinates via GestureDescription.
     */
    fun tapCoordinates(x: Float, y: Float): JSONObject {
        val result = JSONObject()
        if (isCurrentAppNeverTouch()) {
            return result.apply {
                put("success", false)
                put("error", "NEVER_TOUCH_APP")
                put("message", "Tap coordinates refused: active app is in never-touch list.")
            }
        }

        showControlIndicator("Tapping ($x, $y)...")
        val success = tapCoordinatesSync(x, y)
        return result.apply {
            put("success", success)
            put("action", "tap_coordinates")
            put("x", x)
            put("y", y)
            put("status", if (success) "tap_sent" else "failed")
            put("message", if (success) "tap sent" else "Gesture tap failed")
        }
    }

    private fun tapCoordinatesSync(x: Float, y: Float): Boolean {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.N) return false
        val path = Path().apply {
            moveTo(x, y)
            lineTo(x, y)
        }
        val stroke = GestureDescription.StrokeDescription(path, 0, 60)
        val gesture = GestureDescription.Builder().addStroke(stroke).build()

        val latch = CountDownLatch(1)
        var completed = false

        dispatchGesture(gesture, object : GestureResultCallback() {
            override fun onCompleted(gestureDescription: GestureDescription?) {
                completed = true
                latch.countDown()
            }
            override fun onCancelled(gestureDescription: GestureDescription?) {
                completed = false
                latch.countDown()
            }
        }, null)

        try {
            latch.await(1500, TimeUnit.MILLISECONDS)
        } catch (e: InterruptedException) {
            return false
        }
        return completed
    }

    /**
     * Types text into the focused or specified editable field.
     * Supports replaceAll for clean code entry without duplicate text, and skips IME enter unless requested.
     * Strictly validates against passwords, OTPs, and card numbers.
     */
    fun typeText(
        text: String,
        targetField: String? = null,
        replaceAll: Boolean = false,
        submitEnter: Boolean = false
    ): JSONObject {
        val result = JSONObject()
        val pkg = getCurrentPackageName()

        if (isCurrentAppNeverTouch()) {
            return result.apply {
                put("success", false)
                put("error", "NEVER_TOUCH_APP")
                put("message", "Typing refused: active app '$pkg' is in the safety never-touch list.")
            }
        }

        // Secret validation check
        val safe = validateSafeTyping(text)
        if (!safe.first) {
            return result.apply {
                put("success", false)
                put("error", "SECRET_TYPING_REFUSED")
                put("message", safe.second)
            }
        }

        showControlIndicator("Typing text...")
        val rootNode = rootInActiveWindow ?: return result.apply {
            put("success", false)
            put("error", "NO_ROOT_NODE")
            put("message", "Cannot type: no active window.")
        }

        // Find best editable node while avoiding browser URL bars unless explicitly targeted
        var editNode: AccessibilityNodeInfo? = null
        val targetHintLower = targetField?.trim()?.lowercase() ?: ""
        val targetAsksUrlBar = targetHintLower.contains("url") || targetHintLower.contains("address") || targetHintLower.contains("omnibox")
        if (targetHintLower.isNotBlank()) {
            val matched = findBestMatchingNode(rootNode, targetHintLower)
            if (matched != null) {
                val matchedId = (matched.viewIdResourceName ?: "").lowercase()
                val matchedIsUrlBar = matchedId.contains("url_bar") || matchedId.contains("omnibox") || matchedId.contains("location_bar")
                if (matched.isEditable && (!matchedIsUrlBar || targetAsksUrlBar)) {
                    editNode = matched
                } else {
                    performClickWithFallback(matched)
                    matched.recycle()
                    try { Thread.sleep(130L) } catch (_: InterruptedException) {}
                }
            }
        }
        if (editNode == null || !editNode.isEditable) {
            val freshRoot = rootInActiveWindow ?: rootNode
            editNode = findBestEditableNode(freshRoot, targetHintLower)
            if (editNode == null) {
                editNode = findLargestInputLikeNode(freshRoot)
            }
        }

        if (editNode == null) {
            rootNode.recycle()
            return result.apply {
                put("success", false)
                put("error", "NO_EDITABLE_FIELD")
                put("message", "No editable input field found on screen.")
            }
        }

        // Refuse if target node is flagged as a password field
        if (editNode.isPassword) {
            editNode.recycle()
            rootNode.recycle()
            return result.apply {
                put("success", false)
                put("error", "PASSWORD_FIELD_REFUSED")
                put("message", "Automated typing into password fields is strictly forbidden.")
            }
        }

        // Ensure node is clicked/focused before typing so soft InputConnection wakes cleanly
        if (!editNode.isFocused) {
            performClickWithFallback(editNode)
            try { editNode.performAction(AccessibilityNodeInfo.ACTION_FOCUS) } catch (_: Exception) {}
            try { Thread.sleep(110L) } catch (_: InterruptedException) {}
        }

        if (replaceAll) {
            val existingLen = editNode.text?.length ?: 0
            if (existingLen > 0) {
                try {
                    val selArgs = Bundle().apply {
                        putInt(AccessibilityNodeInfo.ACTION_ARGUMENT_SELECTION_START_INT, 0)
                        putInt(AccessibilityNodeInfo.ACTION_ARGUMENT_SELECTION_END_INT, existingLen)
                    }
                    editNode.performAction(AccessibilityNodeInfo.ACTION_SET_SELECTION, selArgs)
                } catch (_: Exception) {}
            }
        }

        val arguments = Bundle().apply {
            putCharSequence(AccessibilityNodeInfo.ACTION_ARGUMENT_SET_TEXT_CHARSEQUENCE, text)
        }
        var typed = editNode.performAction(AccessibilityNodeInfo.ACTION_SET_TEXT, arguments)
        val afterSetLen = editNode.text?.length ?: 0
        var pastedViaClip = false

        // WebView / Chrome / Code editors fallback: Clipboard + ACTION_PASTE on main Looper when SET_TEXT fails or truncates
        if (!typed || (text.length >= 20 && afterSetLen < (text.length / 2))) {
            pastedViaClip = pasteViaClipboardOnMainThread(editNode, text, replaceAll)
            typed = typed || pastedViaClip
        }

        if (typed && submitEnter && Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            try {
                editNode.performAction(AccessibilityNodeInfo.AccessibilityAction.ACTION_IME_ENTER.id)
            } catch (_: Exception) {}
        }

        val currentVal = editNode.text?.toString() ?: ""
        val severelyTruncated = text.length >= 20 && currentVal.isNotEmpty() && currentVal.length < minOf(12, text.length / 2) && !pastedViaClip
        val finalSuccess = typed && !severelyTruncated
        editNode.recycle()
        rootNode.recycle()

        return result.apply {
            put("success", finalSuccess)
            put("action", if (replaceAll) "select_all_type" else "type_text")
            put("chars_typed", text.length)
            put("verified_text_length", currentVal.length)
            put("pasted_via_clipboard", pastedViaClip)
            if (!finalSuccess) {
                put("error", if (severelyTruncated) "TEXT_TRUNCATED" else "TYPE_FAILED")
            }
            put(
                "message",
                if (finalSuccess) "Typed text successfully"
                else if (severelyTruncated) "Text did not fully enter active field (only ${currentVal.length} chars reflected)."
                else "Failed to set text on input field"
            )
        }
    }

    private fun pasteViaClipboardOnMainThread(editNode: AccessibilityNodeInfo, text: String, replaceAll: Boolean): Boolean {
        val latch = CountDownLatch(1)
        var ok = false
        mainHandler.post {
            try {
                val cm = getSystemService(Context.CLIPBOARD_SERVICE) as? ClipboardManager
                if (cm != null) {
                    val prevClip = cm.primaryClip
                    cm.setPrimaryClip(ClipData.newPlainText("sinbha_type", text))
                    if (replaceAll) {
                        val existingLen = editNode.text?.length ?: 0
                        if (existingLen > 0) {
                            val selArgs = Bundle().apply {
                                putInt(AccessibilityNodeInfo.ACTION_ARGUMENT_SELECTION_START_INT, 0)
                                putInt(AccessibilityNodeInfo.ACTION_ARGUMENT_SELECTION_END_INT, existingLen)
                            }
                            editNode.performAction(AccessibilityNodeInfo.ACTION_SET_SELECTION, selArgs)
                        }
                    }
                    ok = editNode.performAction(AccessibilityNodeInfo.ACTION_PASTE)
                    if (prevClip != null) {
                        mainHandler.postDelayed({
                            try { cm.setPrimaryClip(prevClip) } catch (_: Exception) {}
                        }, 180L)
                    }
                }
            } catch (_: Exception) {
                ok = false
            } finally {
                latch.countDown()
            }
        }
        try { latch.await(1500, TimeUnit.MILLISECONDS) } catch (_: InterruptedException) {}
        return ok
    }

    private fun findLargestInputLikeNode(node: AccessibilityNodeInfo): AccessibilityNodeInfo? {
        val cls = node.className?.toString()?.lowercase() ?: ""
        if (node.isVisibleToUser && !node.isPassword && (node.isEditable || cls.contains("edittext"))) {
            return node
        }
        for (i in 0 until node.childCount) {
            val child = node.getChild(i) ?: continue
            val found = findLargestInputLikeNode(child)
            if (found != null) return found
            child.recycle()
        }
        return null
    }

    fun pressKeyAction(keys: String): JSONObject {
        val clean = keys.trim().lowercase()
        return when (clean) {
            "back", "escape" -> pressBack()
            "home" -> pressHome()
            "recents", "recent_apps" -> {
                val ok = performGlobalAction(GLOBAL_ACTION_RECENTS)
                JSONObject().apply {
                    put("success", ok)
                    put("action", "press_keys")
                    put("keys", clean)
                    put("message", if (ok) "Opened Recent Apps" else "Could not open Recent Apps")
                }
            }
            "notifications" -> {
                val ok = performGlobalAction(GLOBAL_ACTION_NOTIFICATIONS)
                JSONObject().apply {
                    put("success", ok)
                    put("action", "press_keys")
                    put("keys", clean)
                    put("message", if (ok) "Opened Notifications" else "Could not open Notifications")
                }
            }
            "clear", "clear_text", "erase" -> clearText(null)
            "backspace", "delete", "del" -> {
                var ok = false
                val rootNode = rootInActiveWindow
                if (rootNode != null) {
                    val editNode = findFocusedOrFirstEditable(rootNode) ?: findBestEditableNode(rootNode, "")
                    if (editNode != null && !editNode.isPassword) {
                        val cur = editNode.text?.toString() ?: ""
                        if (cur.isNotEmpty()) {
                            val trimmed = cur.substring(0, cur.length - 1)
                            val args = Bundle().apply {
                                putCharSequence(AccessibilityNodeInfo.ACTION_ARGUMENT_SET_TEXT_CHARSEQUENCE, trimmed)
                            }
                            ok = editNode.performAction(AccessibilityNodeInfo.ACTION_SET_TEXT, args)
                        } else {
                            ok = true
                        }
                        editNode.recycle()
                    }
                    rootNode.recycle()
                }
                JSONObject().apply {
                    put("success", ok)
                    put("action", "press_keys")
                    put("keys", clean)
                    put("message", if (ok) "Deleted character in active field" else "No editable field found for backspace")
                }
            }
            "enter" -> {
                var ok = false
                val rootNode = rootInActiveWindow
                if (rootNode != null && Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
                    val editNode = findFocusedOrFirstEditable(rootNode)
                    if (editNode != null) {
                        ok = editNode.performAction(AccessibilityNodeInfo.AccessibilityAction.ACTION_IME_ENTER.id)
                        editNode.recycle()
                    }
                }
                rootNode?.recycle()
                JSONObject().apply {
                    put("success", ok)
                    put("action", "press_keys")
                    put("keys", clean)
                    put("message", if (ok) "Pressed Enter" else "Could not trigger Enter on active field")
                }
            }
            else -> JSONObject().apply {
                put("success", false)
                put("action", "press_keys")
                put("keys", clean)
                put("error", "UNSUPPORTED_ANDROID_KEY")
                put("message", "Key '$clean' is not supported directly on Android; use enter, back, home, backspace, delete, clear, or recents.")
            }
        }
    }

    fun clearText(targetField: String? = null): JSONObject {
        if (isCurrentAppNeverTouch()) {
            return JSONObject().apply {
                put("success", false)
                put("error", "NEVER_TOUCH_APP")
                put("message", "Clear text refused: active app is protected.")
            }
        }
        val rootNode = rootInActiveWindow ?: return JSONObject().apply {
            put("success", false)
            put("error", "NO_ROOT_NODE")
        }
        val hint = targetField?.trim()?.lowercase() ?: ""
        val editNode = findBestEditableNode(rootNode, hint) ?: findFocusedOrFirstEditable(rootNode) ?: findLargestInputLikeNode(rootNode)
        if (editNode == null) {
            rootNode.recycle()
            return JSONObject().apply {
                put("success", false)
                put("error", "NO_EDITABLE_FIELD")
                put("message", "No editable input field found to clear.")
            }
        }
        if (editNode.isPassword) {
            editNode.recycle()
            rootNode.recycle()
            return JSONObject().apply {
                put("success", false)
                put("error", "PASSWORD_FIELD_REFUSED")
                put("message", "Automated modification of password fields is strictly forbidden.")
            }
        }
        if (!editNode.isFocused) {
            performClickWithFallback(editNode)
        }
        val args = Bundle().apply {
            putCharSequence(AccessibilityNodeInfo.ACTION_ARGUMENT_SET_TEXT_CHARSEQUENCE, "")
        }
        val ok = editNode.performAction(AccessibilityNodeInfo.ACTION_SET_TEXT, args)
        editNode.recycle()
        rootNode.recycle()
        return JSONObject().apply {
            put("success", ok)
            put("action", "clear_text")
            put("message", if (ok) "Cleared text field" else "Failed to clear text field")
        }
    }

    private data class EditableCandidate(
        val node: AccessibilityNodeInfo,
        val isFocused: Boolean,
        val isUrlBar: Boolean,
        val area: Long
    )

    private fun isBrowserUrlBarId(viewIdLower: String): Boolean {
        return viewIdLower.contains("url_bar") ||
            viewIdLower.contains("omnibox") ||
            viewIdLower.contains("location_bar") ||
            viewIdLower.contains("address_bar")
    }

    private fun collectEditableCandidates(node: AccessibilityNodeInfo, out: MutableList<EditableCandidate>, depth: Int = 0) {
        if (depth > 48) return
        if (node.isVisibleToUser && !node.isPassword && node.isEditable) {
            val rect = Rect()
            node.getBoundsInScreen(rect)
            val area = maxOf(0L, rect.width().toLong()) * maxOf(0L, rect.height().toLong())
            if (area > 0L) {
                val vidLow = (node.viewIdResourceName ?: "").lowercase()
                out.add(
                    EditableCandidate(
                        node = AccessibilityNodeInfo.obtain(node),
                        isFocused = node.isFocused,
                        isUrlBar = isBrowserUrlBarId(vidLow),
                        area = area
                    )
                )
            }
        }
        for (i in 0 until node.childCount) {
            val child = node.getChild(i) ?: continue
            collectEditableCandidates(child, out, depth + 1)
            child.recycle()
        }
    }

    private fun findBestEditableNode(root: AccessibilityNodeInfo, targetHintLower: String = ""): AccessibilityNodeInfo? {
        val candidates = mutableListOf<EditableCandidate>()
        collectEditableCandidates(root, candidates)
        if (candidates.isEmpty()) return null

        val wantsUrl = targetHintLower.contains("url") || targetHintLower.contains("address") || targetHintLower.contains("omnibox")
        val contentPool = if (wantsUrl) candidates else candidates.filter { !it.isUrlBar }
        val pool = if (contentPool.isNotEmpty()) contentPool else candidates

        // Priority: focused content node -> largest area content node
        val best = pool.sortedWith(
            compareByDescending<EditableCandidate> { it.isFocused }
                .thenByDescending { it.area }
        ).first()
        val chosen = best.node
        for (c in candidates) {
            if (c.node !== chosen) {
                try { c.node.recycle() } catch (_: Exception) {}
            }
        }
        return chosen
    }

    private fun findFocusedOrFirstEditable(node: AccessibilityNodeInfo): AccessibilityNodeInfo? {
        return findBestEditableNode(node, "")
    }

    /**
     * Scrolls the current window forward or backward.
     */
    fun scroll(forward: Boolean = true): JSONObject {
        val result = JSONObject()
        if (isCurrentAppNeverTouch()) {
            return result.apply {
                put("success", false)
                put("error", "NEVER_TOUCH_APP")
                put("message", "Scroll refused: active app is in never-touch list.")
            }
        }

        showControlIndicator("Scrolling...")
        val rootNode = rootInActiveWindow ?: return result.apply {
            put("success", false)
            put("error", "NO_ROOT_NODE")
        }

        val action = if (forward) AccessibilityNodeInfo.ACTION_SCROLL_FORWARD else AccessibilityNodeInfo.ACTION_SCROLL_BACKWARD
        val scrollableNode = findScrollableNode(rootNode)

        var scrolled = false
        if (scrollableNode != null) {
            scrolled = scrollableNode.performAction(action)
            scrollableNode.recycle()
        }

        // Gesture swipe fallback if standard action fails
        if (!scrolled && Build.VERSION.SDK_INT >= Build.VERSION_CODES.N) {
            val displayMetrics = resources.displayMetrics
            val cx = (displayMetrics.widthPixels / 2).toFloat()
            val startY = if (forward) (displayMetrics.heightPixels * 0.75).toFloat() else (displayMetrics.heightPixels * 0.25).toFloat()
            val endY = if (forward) (displayMetrics.heightPixels * 0.25).toFloat() else (displayMetrics.heightPixels * 0.75).toFloat()

            val path = Path().apply {
                moveTo(cx, startY)
                lineTo(cx, endY)
            }
            val stroke = GestureDescription.StrokeDescription(path, 0, 300)
            val gesture = GestureDescription.Builder().addStroke(stroke).build()
            dispatchGesture(gesture, null, null)
            scrolled = true
        }

        rootNode.recycle()
        return result.apply {
            put("success", scrolled)
            put("action", "scroll")
            put("movement", scrolled)
            put("direction", if (forward) "forward" else "backward")
            put("message", if (scrolled) "Scrolled successfully" else "no movement")
        }
    }

    private fun findScrollableNode(node: AccessibilityNodeInfo): AccessibilityNodeInfo? {
        if (node.isScrollable) return node
        for (i in 0 until node.childCount) {
            val child = node.getChild(i) ?: continue
            val found = findScrollableNode(child)
            if (found != null) return found
            child.recycle()
        }
        return null
    }

    fun pressBack(): JSONObject {
        val ok = performGlobalAction(GLOBAL_ACTION_BACK)
        return JSONObject().apply {
            put("success", ok)
            put("action", "press_back")
            put("message", if (ok) "Pressed Back" else "Global back action failed")
        }
    }

    fun pressHome(): JSONObject {
        val ok = performGlobalAction(GLOBAL_ACTION_HOME)
        return JSONObject().apply {
            put("success", ok)
            put("action", "press_home")
            put("message", if (ok) "Pressed Home" else "Global home action failed")
        }
    }

    fun closeApp(target: String? = null): JSONObject {
        val beforePkg = getCurrentPackageName()
        val ok = performGlobalAction(GLOBAL_ACTION_HOME)
        return JSONObject().apply {
            put("success", ok)
            put("action", "close_app")
            put("previous_package", beforePkg)
            put("target", target ?: beforePkg)
            put("message", if (ok) "Closed active view and returned to Home screen (left $beforePkg)." else "Could not close active app view.")
        }
    }

    fun swipe(direction: String): JSONObject {
        if (isCurrentAppNeverTouch()) {
            return JSONObject().apply {
                put("success", false)
                put("error", "NEVER_TOUCH_APP")
                put("message", "Swipe refused: active app is in never-touch list.")
            }
        }
        val dir = direction.trim().lowercase()
        val dm = resources.displayMetrics
        val w = dm.widthPixels.toFloat()
        val h = dm.heightPixels.toFloat()
        val (sx, sy, ex, ey) = when (dir) {
            "left" -> listOf(w * 0.82f, h * 0.50f, w * 0.18f, h * 0.50f)
            "right" -> listOf(w * 0.18f, h * 0.50f, w * 0.82f, h * 0.50f)
            "down", "backward" -> listOf(w * 0.50f, h * 0.28f, w * 0.50f, h * 0.78f)
            else -> listOf(w * 0.50f, h * 0.78f, w * 0.50f, h * 0.28f)
        }
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.N) {
            return scroll(forward = (dir != "down" && dir != "backward" && dir != "right"))
        }
        showControlIndicator("Swiping $dir...")
        val path = Path().apply {
            moveTo(sx, sy)
            lineTo(ex, ey)
        }
        val stroke = GestureDescription.StrokeDescription(path, 0, 260)
        val gesture = GestureDescription.Builder().addStroke(stroke).build()
        val ok = dispatchGesture(gesture, null, null)
        return JSONObject().apply {
            put("success", ok)
            put("action", "swipe")
            put("direction", dir)
            put("message", if (ok) "Swiped $dir" else "Swipe gesture $dir cancelled")
        }
    }

    fun setVolume(level: String): JSONObject {
        return try {
            val am = getSystemService(Context.AUDIO_SERVICE) as? android.media.AudioManager
            if (am == null) {
                return JSONObject().apply {
                    put("success", false)
                    put("error", "AUDIO_MANAGER_UNAVAILABLE")
                    put("message", "Could not access AudioManager.")
                }
            }
            val maxVol = am.getStreamMaxVolume(android.media.AudioManager.STREAM_MUSIC)
            val clean = level.trim().lowercase()
            val numPct = clean.toIntOrNull()
            when {
                numPct != null -> {
                    val clamped = numPct.coerceIn(0, 100)
                    val targetIdx = Math.round(maxVol * (clamped / 100.0f)).coerceIn(0, maxVol)
                    am.setStreamVolume(android.media.AudioManager.STREAM_MUSIC, targetIdx, android.media.AudioManager.FLAG_SHOW_UI)
                }
                clean in listOf("max", "full", "100") -> {
                    am.setStreamVolume(android.media.AudioManager.STREAM_MUSIC, maxVol, android.media.AudioManager.FLAG_SHOW_UI)
                }
                clean in listOf("high", "loud") -> {
                    val highIdx = Math.max(1, Math.round(maxVol * 0.85f))
                    am.setStreamVolume(android.media.AudioManager.STREAM_MUSIC, highIdx, android.media.AudioManager.FLAG_SHOW_UI)
                }
                clean in listOf("medium", "mid", "normal") -> {
                    val midIdx = Math.max(1, Math.round(maxVol * 0.55f))
                    am.setStreamVolume(android.media.AudioManager.STREAM_MUSIC, midIdx, android.media.AudioManager.FLAG_SHOW_UI)
                }
                clean == "low" -> {
                    val lowIdx = Math.max(1, Math.round(maxVol * 0.25f))
                    am.setStreamVolume(android.media.AudioManager.STREAM_MUSIC, lowIdx, android.media.AudioManager.FLAG_SHOW_UI)
                }
                clean in listOf("up", "louder", "increase") -> {
                    am.adjustStreamVolume(android.media.AudioManager.STREAM_MUSIC, android.media.AudioManager.ADJUST_RAISE, android.media.AudioManager.FLAG_SHOW_UI)
                    am.adjustStreamVolume(android.media.AudioManager.STREAM_MUSIC, android.media.AudioManager.ADJUST_RAISE, 0)
                }
                clean in listOf("down", "quieter", "decrease", "lower") -> {
                    am.adjustStreamVolume(android.media.AudioManager.STREAM_MUSIC, android.media.AudioManager.ADJUST_LOWER, android.media.AudioManager.FLAG_SHOW_UI)
                    am.adjustStreamVolume(android.media.AudioManager.STREAM_MUSIC, android.media.AudioManager.ADJUST_LOWER, 0)
                }
                clean == "mute" -> {
                    am.setStreamVolume(android.media.AudioManager.STREAM_MUSIC, 0, android.media.AudioManager.FLAG_SHOW_UI)
                }
                else -> {
                    val highIdx = Math.max(1, Math.round(maxVol * 0.85f))
                    am.setStreamVolume(android.media.AudioManager.STREAM_MUSIC, highIdx, android.media.AudioManager.FLAG_SHOW_UI)
                }
            }
            val curVol = am.getStreamVolume(android.media.AudioManager.STREAM_MUSIC)
            val pct = if (maxVol > 0) Math.round((curVol.toFloat() / maxVol.toFloat()) * 100f) else 0
            JSONObject().apply {
                put("success", true)
                put("action", "set_volume")
                put("volume_level", clean)
                put("volume_percent", pct)
                put("message", "Media volume set to $pct% on Android.")
            }
        } catch (e: Exception) {
            JSONObject().apply {
                put("success", false)
                put("error", e.message ?: "SET_VOLUME_FAILED")
            }
        }
    }

    fun performMediaAction(command: String = "toggle"): JSONObject {
        return try {
            val am = getSystemService(Context.AUDIO_SERVICE) as? android.media.AudioManager
            val keyCode = when (command.lowercase().trim()) {
                "pause" -> android.view.KeyEvent.KEYCODE_MEDIA_PAUSE
                "play" -> android.view.KeyEvent.KEYCODE_MEDIA_PLAY
                else -> android.view.KeyEvent.KEYCODE_MEDIA_PLAY_PAUSE
            }
            if (am != null) {
                am.dispatchMediaKeyEvent(android.view.KeyEvent(android.view.KeyEvent.ACTION_DOWN, keyCode))
                am.dispatchMediaKeyEvent(android.view.KeyEvent(android.view.KeyEvent.ACTION_UP, keyCode))
                JSONObject().apply {
                    put("success", true)
                    put("action", "media_control")
                    put("command", command)
                    put("message", "Sent media '$command' command.")
                }
            } else {
                JSONObject().apply {
                    put("success", false)
                    put("error", "AUDIO_MANAGER_UNAVAILABLE")
                    put("message", "Could not access AudioManager for media playback control.")
                }
            }
        } catch (e: Exception) {
            JSONObject().apply {
                put("success", false)
                put("error", e.message ?: "MEDIA_CONTROL_FAILED")
            }
        }
    }

    fun openAppByPackage(packageName: String): JSONObject {
        val result = JSONObject()
        if (NEVER_TOUCH_PACKAGES.any { it.equals(packageName.trim(), ignoreCase = true) }) {
            return result.apply {
                put("success", false)
                put("error", "NEVER_TOUCH_APP")
                put("message", "App '$packageName' is in the safety never-touch list and cannot be controlled.")
            }
        }

        val launchIntent = packageManager.getLaunchIntentForPackage(packageName.trim())
        if (launchIntent == null) {
            return result.apply {
                put("success", false)
                put("error", "APP_NOT_INSTALLED")
                put("message", "App package '$packageName' is not installed on this device.")
            }
        }

        launchIntent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_RESET_TASK_IF_NEEDED)
        try {
            startActivity(launchIntent)

            // Step C2.9 Item 6: Wait for window-state change that confirms package is in foreground
            val cleanPkg = packageName.trim()
            var confirmed = false
            val startMs = System.currentTimeMillis()
            while (System.currentTimeMillis() - startMs < 3000L) {
                if (cleanPkg.equals(getCurrentPackageName(), ignoreCase = true)) {
                    confirmed = true
                    break
                }
                try {
                    Thread.sleep(150L)
                } catch (ignored: InterruptedException) {
                    break
                }
            }

            if (confirmed) {
                return result.apply {
                    put("success", true)
                    put("verified", true)
                    put("action", "open_app")
                    put("package", packageName)
                    put("message", "Opened $packageName")
                }
            } else {
                return result.apply {
                    put("success", false)
                    put("verified", false)
                    put("status", "sent_not_verified")
                    put("action", "open_app")
                    put("package", packageName)
                    put("message", "sent, not verified: window state did not confirm foreground within 3s")
                }
            }
        } catch (e: Exception) {
            return result.apply {
                put("success", false)
                put("error", e.message ?: "Failed to launch activity")
            }
        }
    }

    // =========================================================================
    // 3. SCREENSHOT CAPTURE (Vision Verification Fallback)
    // =========================================================================

    /**
     * Takes screenshot via AccessibilityService takeScreenshot API (Android 11+).
     * Refuses capture if active window is in never-touch list.
     */
    fun captureScreenBase64(): JSONObject {
        val result = JSONObject()
        val pkg = getCurrentPackageName()

        if (isCurrentAppNeverTouch()) {
            return result.apply {
                put("success", false)
                put("error", "NEVER_TOUCH_APP")
                put("message", "Screenshot refused: active app '$pkg' is in the never-touch list.")
            }
        }

        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.R) {
            return result.apply {
                put("success", false)
                put("error", "API_TOO_LOW")
                put("message", "takeScreenshot requires Android 11 (API 30) or higher.")
            }
        }

        val latch = CountDownLatch(1)
        var base64Jpeg = ""
        var errorMsg = ""

        takeScreenshot(
            0,
            mainHandler::post,
            object : TakeScreenshotCallback {
                override fun onSuccess(screenshotResult: ScreenshotResult) {
                    try {
                        val hardwareBuffer = screenshotResult.hardwareBuffer
                        val colorSpace = screenshotResult.colorSpace
                        val bitmap = Bitmap.wrapHardwareBuffer(hardwareBuffer, colorSpace)
                            ?.copy(Bitmap.Config.ARGB_8888, false)
                        hardwareBuffer.close()

                        if (bitmap != null) {
                            val stream = ByteArrayOutputStream()
                            // Proportional downscale preserving portrait & landscape orientation aspect ratio
                            val maxDim = 1080f
                            val scale = minOf(maxDim / bitmap.width.toFloat(), maxDim / bitmap.height.toFloat(), 1.0f)
                            val targetW = (bitmap.width * scale).toInt().coerceAtLeast(1)
                            val targetH = (bitmap.height * scale).toInt().coerceAtLeast(1)
                            val scaled = if (scale < 0.99f) {
                                Bitmap.createScaledBitmap(bitmap, targetW, targetH, true)
                            } else {
                                bitmap
                            }
                            scaled.compress(Bitmap.CompressFormat.JPEG, 75, stream)
                            base64Jpeg = Base64.encodeToString(stream.toByteArray(), Base64.NO_WRAP)
                            if (scaled != bitmap) scaled.recycle()
                            bitmap.recycle()
                        } else {
                            errorMsg = "Failed to convert hardware buffer to bitmap."
                        }
                    } catch (e: Exception) {
                        errorMsg = e.message ?: "Error processing screenshot"
                    } finally {
                        latch.countDown()
                    }
                }

                override fun onFailure(errorCode: Int) {
                    errorMsg = "takeScreenshot failed with error code: $errorCode"
                    latch.countDown()
                }
            }
        )

        try {
            latch.await(4500, TimeUnit.MILLISECONDS)
        } catch (e: InterruptedException) {
            return result.apply {
                put("success", false)
                put("error", "TIMEOUT")
                put("message", "Screenshot capture timed out.")
            }
        }

        if (base64Jpeg.isNotEmpty()) {
            return result.apply {
                put("success", true)
                put("base64", base64Jpeg)
                put("package", pkg)
            }
        }

        return result.apply {
            put("success", false)
            put("error", "CAPTURE_FAILED")
            put("message", errorMsg)
        }
    }

    // =========================================================================
    // 4. FLOATING CONTROL OVERLAY & STOP BUTTON
    // =========================================================================

    fun showControlIndicator(actionText: String = "Controlling phone...") {
        isControlling = true
        mainHandler.post {
            try {
                if (overlayView == null) {
                    windowManager = getSystemService(Context.WINDOW_SERVICE) as WindowManager
                    val layout = LinearLayout(this).apply {
                        orientation = LinearLayout.HORIZONTAL
                        setBackgroundColor(Color.parseColor("#E61A1A24")) // Semi-transparent dark
                        setPadding(32, 16, 32, 16)
                        gravity = Gravity.CENTER_VERTICAL
                    }

                    val textV = TextView(this).apply {
                        text = "🌸 SINBHA is controlling your phone"
                        setTextColor(Color.WHITE)
                        textSize = 12f
                        layoutParams = LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1.0f)
                    }

                    val stopBtn = Button(this).apply {
                        text = "STOP 🛑"
                        setBackgroundColor(Color.parseColor("#EF4444"))
                        setTextColor(Color.WHITE)
                        textSize = 12f
                        setOnClickListener {
                            stopAutomationImmediately()
                        }
                    }

                    layout.addView(textV)
                    layout.addView(stopBtn)

                    val type = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                        WindowManager.LayoutParams.TYPE_ACCESSIBILITY_OVERLAY
                    } else {
                        @Suppress("DEPRECATION")
                        WindowManager.LayoutParams.TYPE_SYSTEM_ALERT
                    }

                    val params = WindowManager.LayoutParams(
                        WindowManager.LayoutParams.MATCH_PARENT,
                        WindowManager.LayoutParams.WRAP_CONTENT,
                        type,
                        WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE or WindowManager.LayoutParams.FLAG_LAYOUT_IN_SCREEN,
                        PixelFormat.TRANSLUCENT
                    ).apply {
                        gravity = Gravity.TOP
                    }

                    windowManager?.addView(layout, params)
                    overlayView = layout
                }
            } catch (e: Exception) {
                Log.w(TAG, "Could not show accessibility overlay: ${e.message}")
            }
        }
    }

    fun hideControlIndicator() {
        isControlling = false
        mainHandler.post {
            try {
                overlayView?.let {
                    windowManager?.removeView(it)
                    overlayView = null
                }
            } catch (e: Exception) {
                // Ignore removal errors
            }
        }
    }

    fun stopAutomationImmediately() {
        Log.i(TAG, "🛑 User clicked Emergency STOP on accessibility overlay.")
        hideControlIndicator()
        // Notify companion service to report emergency stop
        val intent = Intent(this, SinbhaCompanionService::class.java).apply {
            action = "ACTION_EMERGENCY_STOP"
        }
        startService(intent)
    }

    // =========================================================================
    // 5. SECRET & SAFE TYPING VALIDATION
    // =========================================================================

    private fun validateSafeTyping(text: String): Pair<Boolean, String> {
        val lower = text.lowercase()
        if (lower.contains("password") || lower.contains("passcode") || lower.contains("passwd")) {
            return Pair(false, "Automated typing of passwords is strictly forbidden.")
        }
        if (Pattern.compile("\\b\\d{6}\\b").matcher(text).find() && (lower.contains("otp") || lower.contains("code") || lower.contains("pin"))) {
            return Pair(false, "Automated typing of OTP verification codes is strictly forbidden.")
        }
        if (Pattern.compile("\\b(?:\\d[ -]*?){13,19}\\b").matcher(text).find()) {
            return Pair(false, "Automated typing of credit/debit card numbers is strictly forbidden.")
        }
        return Pair(true, "")
    }
}

