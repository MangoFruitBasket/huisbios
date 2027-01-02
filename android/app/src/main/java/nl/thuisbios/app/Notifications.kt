package nl.thuisbios.app

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.util.Log
import org.json.JSONObject
import org.unifiedpush.android.connector.FailedReason
import org.unifiedpush.android.connector.PushService
import org.unifiedpush.android.connector.data.PushEndpoint
import org.unifiedpush.android.connector.data.PushMessage
import kotlin.concurrent.thread

class Notifications : PushService() {
    override fun onNewEndpoint(endpoint: PushEndpoint, instance: String) {
        val keys = endpoint.pubKeySet ?: return
        thread {
            try {
                Home.savePhone(endpoint.url, keys.pubKey, keys.auth)
            } catch (e: Exception) {
                Log.w("Thuisbios", "phone not saved", e)        // tried again at the next start
            }
        }
    }

    override fun onMessage(message: PushMessage, instance: String) {
        if (!message.decrypted) return
        val m = try { JSONObject(message.content.decodeToString()) } catch (e: Exception) { return }
        if (m.optString("what") == "alert") return alert(this, m.optString("code"))
        show(this, m.optString("what"), m.optString("title"), m.optString("who"), m.optString("reason"), m.optInt("id"),
            m.optJSONArray("seasons")?.let { a -> List(a.length()) { a.getInt(it) } }.orEmpty())
    }

    override fun onRegistrationFailed(reason: FailedReason, instance: String) { Log.w("Thuisbios", "no notifications: $reason") }
    override fun onUnregistered(instance: String) {}

    companion object {
        const val ADMIN = "admin"
        const val PART = "part"         // which page of the admin part a tap opens
        private const val CHANNEL = "requests"
        private const val SERVER = "server"

        fun prepare(c: Context) {
            val local = Home.local(c)
            val manager = c.getSystemService(NotificationManager::class.java)
            manager.createNotificationChannel(NotificationChannel(CHANNEL, local.getString(R.string.channel), NotificationManager.IMPORTANCE_DEFAULT))
            // a channel of its own, so Android lets you set the alerts about the server apart from the requests
            manager.createNotificationChannel(NotificationChannel(SERVER, local.getString(R.string.channel_server), NotificationManager.IMPORTANCE_HIGH))
        }

        /** Something stands still at home. A code this version doesn't know gets a general text. */
        fun alert(service: Context, code: String) {
            val c = Home.local(service)
            val known = when (code) {
                "disk" -> R.string.alert_disk
                "folder" -> R.string.alert_folder
                "vpn" -> R.string.alert_vpn
                "usenet" -> R.string.alert_usenet
                else -> null
            }
            val head = c.getString(if (known == null) R.string.alert_other_head else R.string.alert_head)
            val text = c.getString(known ?: R.string.alert_other)
            prepare(service)
            // the action keeps this tap apart from those of the requests
            val open = Intent(service, MainActivity::class.java).setAction("alert.$code").putExtra(ADMIN, true).putExtra(PART, "#inbox")
            service.getSystemService(NotificationManager::class.java).notify("alert.$code", 0, Notification.Builder(service, SERVER)
                .setSmallIcon(R.drawable.note).setColor(c.getColor(R.color.ticket)).setContentTitle(head).setContentText(text)
                .setStyle(Notification.BigTextStyle().bigText(text)).setAutoCancel(true)
                .setContentIntent(PendingIntent.getActivity(service, 0, open, PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT))
                .build())
        }

        fun show(service: Context, what: String, title: String, who: String, reason: String, id: Int, seasons: List<Int>) {
            val c = Home.local(service)
            val (head, text) = when (what) {
                "accepted" -> c.getString(R.string.accepted) to title
                // the reason is on the first line, so it can be read without opening anything
                "declined" -> c.getString(R.string.declined) to if (reason.isBlank()) title else "$title: $reason"
                "ready" -> c.getString(R.string.ready) to if (seasons.isEmpty()) title
                    else c.resources.getQuantityString(R.plurals.seasons, seasons.size, title, seasons.joinToString())
                "asked" -> c.getString(R.string.asked) to c.getString(R.string.asked_text, who, title)
                else -> return
            }
            prepare(service)
            val open = Intent(service, MainActivity::class.java).putExtra(ADMIN, what == "asked")
            // one per request and side, so "ready" replaces "accepted"
            // what an admin added has a number below zero, and each season its own
            val slot = if (id < 0) id * 1000 - (seasons.firstOrNull() ?: 0) else id * 2 + if (what == "asked") 1 else 0
            service.getSystemService(NotificationManager::class.java).notify(slot, Notification.Builder(service, CHANNEL)
                .setSmallIcon(R.drawable.note).setColor(c.getColor(R.color.ticket)).setContentTitle(head).setContentText(text)
                .setStyle(Notification.BigTextStyle().bigText(text)).setAutoCancel(true)
                .setContentIntent(PendingIntent.getActivity(service, slot, open, PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT))
                .build())
        }
    }
}
