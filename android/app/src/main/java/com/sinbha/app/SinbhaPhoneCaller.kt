package com.sinbha.app

import android.Manifest
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.provider.CallLog
import android.provider.ContactsContract
import androidx.core.content.ContextCompat
import org.json.JSONObject

/**
 * Resolves contact names from Call Log & Contacts and places phone calls cleanly.
 * Uses zero regexes; prefers exact/prefix/substring name matches across Call Log and Contacts.
 * Places immediate ACTION_CALL when CALL_PHONE is granted, else opens dialer via ACTION_DIAL.
 */
object SinbhaPhoneCaller {

    data class ContactCandidate(
        val name: String,
        val number: String,
        val source: String
    )

    private fun extractDialablePhone(raw: String): String {
        val sb = StringBuilder()
        for (ch in raw.trim()) {
            if (ch.isDigit() || ch == '+' || ch == '*' || ch == '#') {
                sb.append(ch)
            }
        }
        return sb.toString()
    }

    private fun scoreNameMatch(candidateName: String, queryLower: String): Int {
        val cLow = candidateName.trim().lowercase()
        if (cLow.isEmpty() || queryLower.isEmpty()) return 0
        if (cLow == queryLower) return 100
        if (cLow.startsWith("$queryLower ") || cLow.startsWith(queryLower)) return 85
        val words = cLow.split(" ", "-", "_").filter { it.isNotBlank() }
        if (words.any { it == queryLower }) return 78
        if (words.any { it.startsWith(queryLower) }) return 65
        if (cLow.contains(queryLower)) return 50
        return 0
    }

    private fun queryCallLog(context: Context, queryLower: String): List<ContactCandidate> {
        if (ContextCompat.checkSelfPermission(context, Manifest.permission.READ_CALL_LOG) != PackageManager.PERMISSION_GRANTED) {
            return emptyList()
        }
        val results = mutableListOf<ContactCandidate>()
        try {
            val projection = arrayOf(
                CallLog.Calls.CACHED_NAME,
                CallLog.Calls.NUMBER
            )
            context.contentResolver.query(
                CallLog.Calls.CONTENT_URI,
                projection,
                null,
                null,
                "${CallLog.Calls.DATE} DESC"
            )?.use { cursor ->
                val nameIdx = cursor.getColumnIndex(CallLog.Calls.CACHED_NAME)
                val numIdx = cursor.getColumnIndex(CallLog.Calls.NUMBER)
                var scanned = 0
                while (cursor.moveToNext() && scanned < 250) {
                    scanned++
                    val name = if (nameIdx >= 0) cursor.getString(nameIdx)?.trim() ?: "" else ""
                    val num = if (numIdx >= 0) cursor.getString(numIdx)?.trim() ?: "" else ""
                    if (name.isNotEmpty() && num.isNotEmpty() && scoreNameMatch(name, queryLower) > 0) {
                        results.add(ContactCandidate(name = name, number = num, source = "call_log"))
                    }
                }
            }
        } catch (_: Exception) {}
        return results
    }

    private fun queryContacts(context: Context, queryLower: String): List<ContactCandidate> {
        if (ContextCompat.checkSelfPermission(context, Manifest.permission.READ_CONTACTS) != PackageManager.PERMISSION_GRANTED) {
            return emptyList()
        }
        val results = mutableListOf<ContactCandidate>()
        try {
            val projection = arrayOf(
                ContactsContract.CommonDataKinds.Phone.DISPLAY_NAME,
                ContactsContract.CommonDataKinds.Phone.NUMBER
            )
            context.contentResolver.query(
                ContactsContract.CommonDataKinds.Phone.CONTENT_URI,
                projection,
                null,
                null,
                ContactsContract.CommonDataKinds.Phone.DISPLAY_NAME + " ASC"
            )?.use { cursor ->
                val nameIdx = cursor.getColumnIndex(ContactsContract.CommonDataKinds.Phone.DISPLAY_NAME)
                val numIdx = cursor.getColumnIndex(ContactsContract.CommonDataKinds.Phone.NUMBER)
                var scanned = 0
                while (cursor.moveToNext() && scanned < 800) {
                    scanned++
                    val name = if (nameIdx >= 0) cursor.getString(nameIdx)?.trim() ?: "" else ""
                    val num = if (numIdx >= 0) cursor.getString(numIdx)?.trim() ?: "" else ""
                    if (name.isNotEmpty() && num.isNotEmpty() && scoreNameMatch(name, queryLower) > 0) {
                        results.add(ContactCandidate(name = name, number = num, source = "contacts"))
                    }
                }
            }
        } catch (_: Exception) {}
        return results
    }

    fun placeCall(context: Context, rawContactOrNumber: String): JSONObject {
        val target = rawContactOrNumber.trim()
        if (target.isEmpty()) {
            return JSONObject().apply {
                put("success", false)
                put("error", "EMPTY_CONTACT")
                put("message", "Please tell me the contact name or phone number to call.")
            }
        }

        val queryLower = target.lowercase()
        val hasContactsPerm = ContextCompat.checkSelfPermission(context, Manifest.permission.READ_CONTACTS) == PackageManager.PERMISSION_GRANTED
        val hasCallLogPerm = ContextCompat.checkSelfPermission(context, Manifest.permission.READ_CALL_LOG) == PackageManager.PERMISSION_GRANTED
        val hasCallPhonePerm = ContextCompat.checkSelfPermission(context, Manifest.permission.CALL_PHONE) == PackageManager.PERMISSION_GRANTED

        var chosenName = target
        var dialNumber = ""
        var matchedSource = "direct_number"

        // Check if caller passed a direct phone number (mostly digits, min 6 digits)
        val digitsOnly = extractDialablePhone(target)
        val digitCount = digitsOnly.count { it.isDigit() }
        val hasLetters = target.any { it.isLetter() }
        if (!hasLetters && digitCount >= 6) {
            dialNumber = digitsOnly
        } else {
            val allMatches = mutableListOf<Pair<Int, ContactCandidate>>()
            for (c in queryCallLog(context, queryLower)) {
                val baseScore = scoreNameMatch(c.name, queryLower) + 2 // Slight recency preference
                allMatches.add(Pair(baseScore, c))
            }
            for (c in queryContacts(context, queryLower)) {
                val baseScore = scoreNameMatch(c.name, queryLower)
                allMatches.add(Pair(baseScore, c))
            }

            if (allMatches.isEmpty()) {
                val missingPerms = mutableListOf<String>()
                if (!hasCallLogPerm) missingPerms.add("Call Log")
                if (!hasContactsPerm) missingPerms.add("Contacts")
                val errCode = if (missingPerms.isNotEmpty()) "CONTACTS_PERMISSION_REQUIRED" else "CONTACT_NOT_FOUND"
                val msg = if (missingPerms.isNotEmpty()) {
                    "Cannot look up '$target' because ${missingPerms.joinToString(" & ")} permission is not granted yet. Open SINBHA app to allow Phone & Contacts access."
                } else {
                    "I checked your Call Log and Contacts, but could not find anyone named '$target'."
                }
                return JSONObject().apply {
                    put("success", false)
                    put("error", errCode)
                    put("message", msg)
                }
            }

            allMatches.sortByDescending { it.first }
            val best = allMatches[0].second
            chosenName = best.name
            dialNumber = extractDialablePhone(best.number).ifEmpty { best.number }
            matchedSource = best.source
        }

        return try {
            val telUri = Uri.parse("tel:${Uri.encode(dialNumber)}")
            if (hasCallPhonePerm) {
                val callIntent = Intent(Intent.ACTION_CALL, telUri).apply {
                    addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                }
                context.startActivity(callIntent)
                JSONObject().apply {
                    put("success", true)
                    put("action", "call_placed")
                    put("contact_name", chosenName)
                    put("source", matchedSource)
                    put("message", "Calling $chosenName now.")
                }
            } else {
                val dialIntent = Intent(Intent.ACTION_DIAL, telUri).apply {
                    addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                }
                context.startActivity(dialIntent)
                JSONObject().apply {
                    put("success", true)
                    put("action", "dialer_opened")
                    put("contact_name", chosenName)
                    put("source", matchedSource)
                    put("needs_call_permission", true)
                    put("message", "Opened phone dialer for $chosenName. Allow Phone permission in SINBHA Settings to place calls directly next time.")
                }
            }
        } catch (e: SecurityException) {
            try {
                val dialIntent = Intent(Intent.ACTION_DIAL, Uri.parse("tel:${Uri.encode(dialNumber)}")).apply {
                    addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                }
                context.startActivity(dialIntent)
                JSONObject().apply {
                    put("success", true)
                    put("action", "dialer_opened")
                    put("contact_name", chosenName)
                    put("needs_call_permission", true)
                    put("message", "Opened dialer for $chosenName (CALL_PHONE permission required for instant calling).")
                }
            } catch (ex: Exception) {
                JSONObject().apply {
                    put("success", false)
                    put("error", "CALL_FAILED")
                    put("message", "Could not call $chosenName: ${ex.message}")
                }
            }
        } catch (e: Exception) {
            JSONObject().apply {
                put("success", false)
                put("error", "CALL_FAILED")
                put("message", "Could not start phone call: ${e.message}")
            }
        }
    }
}
