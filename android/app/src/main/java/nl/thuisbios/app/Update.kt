package nl.thuisbios.app

import android.app.Activity
import android.app.PendingIntent
import android.content.ActivityNotFoundException
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.pm.PackageInstaller
import android.net.Uri
import android.os.Build
import android.provider.Settings
import android.util.Log
import android.widget.Toast
import kotlin.concurrent.thread

/**
 * Gets a new version of this app from your own server and hands it to Android. Android asks for permission, and
 * refuses anything that wasn't signed with the same key as the app that is there.
 */
class Update : BroadcastReceiver() {
    override fun onReceive(c: Context, intent: Intent) {
        when (val status = intent.getIntExtra(PackageInstaller.EXTRA_STATUS, PackageInstaller.STATUS_FAILURE)) {
            PackageInstaller.STATUS_PENDING_USER_ACTION -> {
                @Suppress("DEPRECATION")            // the newer way fails on some phones with Android 13
                val question = intent.getParcelableExtra<Intent>(Intent.EXTRA_INTENT) ?: return go(State.FAILED)
                c.startActivity(question.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
            }
            PackageInstaller.STATUS_SUCCESS -> go(State.NONE)
            PackageInstaller.STATUS_FAILURE_ABORTED -> go(State.NONE)       // someone chose Cancel
            else -> {
                Log.w("Thuisbios", "not updated: $status ${intent.getStringExtra(PackageInstaller.EXTRA_STATUS_MESSAGE)}")
                go(State.FAILED)
            }
        }
    }

    enum class State { NONE, LOADING, INSTALLING, FAILED }

    companion object {
        @Volatile var state = State.NONE
            private set
        @Volatile var changed: (() -> Unit)? = null

        private fun go(to: State) { state = to; changed?.invoke() }

        /** The first time, Android wants you to allow this app to install. It closes the app for that, so remember what it was for. */
        fun ask(c: Activity) {
            if (c.packageManager.canRequestPackageInstalls()) return start(c)
            Home.asking(c, true)
            Toast.makeText(c, R.string.update_allow, Toast.LENGTH_LONG).show()
            try {
                c.startActivity(Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES, Uri.parse("package:" + c.packageName)))
            } catch (e: ActivityNotFoundException) {
                Home.asking(c, false)
                start(c)            // then Android asks in its own way
            }
        }

        /** Back from those settings: goes on when it was allowed. */
        fun goOn(c: Activity) {
            if (Home.asking(c, false) && c.packageManager.canRequestPackageInstalls() && Home.newer(c) != null) start(c)
        }

        private fun start(context: Context) {
            if (state == State.LOADING) return
            val c = context.applicationContext
            go(State.LOADING)
            thread {
                try {
                    val installer = c.packageManager.packageInstaller
                    installer.mySessions.forEach { try { installer.abandonSession(it.sessionId) } catch (e: Exception) { } }
                    val about = PackageInstaller.SessionParams(PackageInstaller.SessionParams.MODE_FULL_INSTALL)
                    about.setAppPackageName(c.packageName)
                    if (Build.VERSION.SDK_INT >= 31) about.setRequireUserAction(PackageInstaller.SessionParams.USER_ACTION_NOT_REQUIRED)
                    installer.openSession(installer.createSession(about)).use { session ->
                        session.openWrite("app", 0, -1).use { Home.newVersion(it); session.fsync(it) }
                        go(State.INSTALLING)
                        val answer = Intent(c, Update::class.java).setPackage(c.packageName)
                        // Android fills in the answer, so it has to be able to change this
                        val flags = PendingIntent.FLAG_UPDATE_CURRENT or if (Build.VERSION.SDK_INT >= 31) PendingIntent.FLAG_MUTABLE else 0
                        session.commit(PendingIntent.getBroadcast(c, 0, answer, flags).intentSender)
                    }
                } catch (e: Exception) {
                    Log.w("Thuisbios", "not updated", e)
                    go(State.FAILED)
                }
            }
        }
    }
}
