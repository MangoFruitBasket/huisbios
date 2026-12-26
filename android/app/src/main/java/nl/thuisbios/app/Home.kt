package nl.thuisbios.app

import android.content.Context
import android.content.res.Configuration
import android.util.Log
import android.webkit.CookieManager
import org.json.JSONArray
import org.json.JSONObject
import org.unifiedpush.android.connector.UnifiedPush
import java.io.IOException
import java.io.OutputStream
import java.net.ConnectException
import java.net.HttpURLConnection
import java.net.SocketTimeoutException
import java.net.URI
import java.net.URL
import java.net.UnknownHostException
import java.security.MessageDigest
import java.security.SecureRandom
import java.util.Locale
import javax.crypto.Mac
import javax.crypto.spec.SecretKeySpec
import kotlin.concurrent.thread

/** What the app asks the server itself, next to the pages. Everything here waits for the network: never on the main thread. */
object Home {
    private const val COOKIE = "huisbios_friend"

    private fun prefs(c: Context) = c.getSharedPreferences("home", Context.MODE_PRIVATE)

    /** The login of the friends part, null when nobody is logged in. */
    fun login(): String? = CookieManager.getInstance().getCookie(BuildConfig.SERVER)
        ?.split(";")?.map { it.trim() }?.firstOrNull { it.startsWith("$COOKIE=") && it.length > COOKIE.length + 1 }

    /** Addresses of the admin part. Empty for everyone but the owner. */
    fun addresses(c: Context): List<String> = prefs(c).getString("addresses", null)
        ?.let { JSONArray(it) }?.let { a -> List(a.length()) { a.getString(it) } }.orEmpty().map(::tidy).filter(::isPrivate).distinct()

    /**
     * At home and over the VPN the same server has two addresses, and a login belongs to one. Takes it along,
     * so you log in once. Only to an address that just proved to be that server.
     */
    fun carry(c: Context, to: String) {
        val from = prefs(c).getString("last", null)
        prefs(c).edit().putString("last", to).apply()
        if (from == null || from == to || from.startsWith("https") && !to.startsWith("https")) return
        val jar = CookieManager.getInstance()
        val login = jar.getCookie(from)?.split(";")?.map { it.trim() }?.firstOrNull { it.startsWith("huisbios_owner=") } ?: return
        jar.setCookie(to, "$login; Path=/; Max-Age=2592000; HttpOnly; SameSite=Lax" + if (to.startsWith("https")) "; Secure" else "")
    }

    /** The chosen language, "en" or "nl". Empty: the same as the phone. */
    fun language(c: Context): String = prefs(c).getString("lang", "").orEmpty()

    /** Chosen in one part of the app. The account of the other part follows when its page opens, see other() in ui.js. */
    fun choose(c: Context, code: String, onAdmin: Boolean) = prefs(c).edit().putString("lang", code)
        .remove("owed_$onAdmin").putString("owed_${!onAdmin}", code).commit()          // at once: everything is opened again after this

    fun owed(c: Context, admin: Boolean): String? = prefs(c).getString("owed_$admin", null)
    fun paid(c: Context, admin: Boolean) = prefs(c).edit().remove("owed_$admin").apply()

    /** The same, but with texts in the chosen language. */
    fun local(c: Context): Context {
        val code = language(c).ifEmpty { return c }
        return c.createConfigurationContext(Configuration(c.resources.configuration).apply { setLocale(Locale.forLanguageTag(code)) })
    }

    fun forget(c: Context) = prefs(c).edit().clear().apply()

    /** After logging in and at every start: may this account see the admin part, and where do notifications go? */
    fun refresh(c: Context, login: String) {
        val answer = try {
            call("${BuildConfig.SERVER}/api/phone", login)
        } catch (e: Refused) {
            if (e.status == 401) forget(c)
            return
        } catch (e: Exception) {
            return          // no internet: what was known stays, at home the admin part still works
        }
        val admin = answer.optJSONObject("admin")
        prefs(c).edit().putString("addresses", admin?.getJSONArray("addresses")?.toString())
            .putString("key", admin?.getString("key"))
            .putInt("newest", answer.optJSONObject("app")?.optInt("code") ?: 0)
            .putString("newest_name", answer.optJSONObject("app")?.optString("name")).apply()
        try {
            // always Google's service through our own app; the server doesn't accept another one
            UnifiedPush.saveDistributor(c, c.packageName)
            UnifiedPush.register(c, vapid = answer.getString("key"))
        } catch (e: Exception) {
            Log.w("Thuisbios", "no notifications", e)
        }
    }

    /** The name of a newer version of this app that the server has, such as "1.5". */
    fun newer(c: Context): String? = prefs(c).run { if (getInt("newest", 0) > BuildConfig.VERSION_CODE) getString("newest_name", null) else null }

    /** Was someone sent to Android's settings for an update, less than ten minutes ago? */
    fun asking(c: Context, now: Boolean): Boolean {
        val before = prefs(c).getLong("asking", 0)
        prefs(c).edit().putLong("asking", if (now) System.currentTimeMillis() else 0).commit()      // at once: the app may be closed
        return System.currentTimeMillis() - before < 600_000
    }

    fun newVersion(to: OutputStream) {
        val web = URL("${BuildConfig.SERVER}/api/app").openConnection() as HttpURLConnection
        try {
            web.connectTimeout = 10_000
            web.readTimeout = 20_000
            web.instanceFollowRedirects = false
            web.setRequestProperty("Cookie", login() ?: throw Refused(401))
            if (web.responseCode != 200) throw Refused(web.responseCode)
            web.inputStream.use { it.copyTo(to) }
        } finally {
            web.disconnect()
        }
    }

    fun savePhone(endpoint: String, key: String, auth: String) {
        val login = login() ?: return
        call("${BuildConfig.SERVER}/api/phone", login, JSONObject().put("endpoint", endpoint).put("p256dh", key).put("auth", auth))
    }

    /** Where your own server answered, or per address why not (a text in strings.xml). */
    class Found(val address: String?, val problems: List<Pair<String, Int>>)

    /**
     * Another network can have a device at the same address, so the server has to prove itself before
     * the app opens the page or sends the login. Asks all addresses at once, because one that doesn't exist
     * on this network takes seconds. When more than one answers, `last` wins: your login belongs to that address.
     */
    fun find(c: Context, last: String?): Found {
        val key = prefs(c).getString("key", null)
        val all = addresses(c).sortedBy { it != last }
        if (key == null || all.isEmpty()) return Found(null, emptyList())
        val answers = arrayOfNulls<Int>(all.size)
        val lock = Object()
        all.forEachIndexed { i, address -> thread { val r = probe(address, key); synchronized(lock) { answers[i] = r; lock.notifyAll() } } }
        synchronized(lock) {
            var grace = 0L          // how long an address in front still gets once a later one has answered
            while (true) {
                val good = answers.indexOf(OK)
                val now = System.nanoTime() / 1_000_000
                if (good >= 0) {
                    if (grace == 0L) grace = now + 700
                    if (now >= grace || answers.take(good).none { it == null }) return Found(all[good], emptyList())
                } else if (answers.none { it == null }) return Found(null, all.zip(answers.map { it!! }))
                lock.wait(if (grace > now) grace - now else 1000)
            }
        }
    }

    private const val OK = 0

    private fun probe(address: String, key: String): Int {
        val nonce = ByteArray(16).also { SecureRandom().nextBytes(it) }.hex()
        return try {
            val proof = call("$address/api/here/$nonce", null).optString("proof")
            if (MessageDigest.isEqual(proof.toByteArray(), prove(key, nonce).toByteArray())) OK else R.string.why_other
        } catch (e: UnknownHostException) { R.string.why_name
        } catch (e: SocketTimeoutException) { R.string.why_silent
        } catch (e: Refused) { R.string.why_other
        } catch (e: ConnectException) { if (e.message.orEmpty().contains("ECONNREFUSED")) R.string.why_refused else R.string.why_silent
        } catch (e: Exception) { R.string.why_silent }
    }

    fun prove(key: String, nonce: String): String = Mac.getInstance("HmacSHA256").run {
        init(SecretKeySpec(key.chunked(2).map { it.toInt(16).toByte() }.toByteArray(), "HmacSHA256"))
        doFinal(nonce.toByteArray()).hex()
    }

    private fun ByteArray.hex() = joinToString("") { "%02x".format(it) }

    /** Only the server itself, and port 8700 when there is none: without it you'd get another page, such as the one of Unraid. */
    fun tidy(address: String): String = try {
        val u = URI(address.trim())
        if (u.host == null || u.userInfo != null) address
        else "${u.scheme}://${u.host}" + if (u.port > 0) ":${u.port}" else if (u.scheme == "http") ":8700" else ""
    } catch (e: Exception) { address }

    /** Inside your home or your own VPN. The server checks this as well. */
    fun isPrivate(address: String): Boolean {
        val uri = try { URI(address) } catch (e: Exception) { return false }
        val host = uri.host ?: return false
        if (uri.scheme != "http" && uri.scheme != "https" || uri.userInfo != null) return false
        val ip = Regex("""(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})""").matchEntire(host)?.groupValues?.drop(1)?.map { it.toInt() }
            ?: return !host.contains(":") && (!host.contains(".") || listOf(".ts.net", ".local", ".lan", ".home.arpa").any { host.endsWith(it) })
        return ip.all { it < 256 } && (ip[0] == 10 || ip[0] == 192 && ip[1] == 168 || ip[0] == 172 && ip[1] in 16..31 || ip[0] == 100 && ip[1] in 64..127)
    }

    /** The same scheme, host and port. */
    fun sameSite(a: String, b: String): Boolean = try {
        val (x, y) = URI(a) to URI(b)
        fun port(u: URI) = if (u.port > 0) u.port else if (u.scheme == "https") 443 else 80
        x.host != null && x.scheme == y.scheme && x.host.equals(y.host, true) && port(x) == port(y)
    } catch (e: Exception) { false }

    class Refused(val status: Int) : IOException("answer $status")

    private fun call(url: String, login: String?, body: JSONObject? = null): JSONObject {
        val web = URL(url).openConnection() as HttpURLConnection
        try {
            web.connectTimeout = 7000        // the first connection over Tailscale can take a while
            web.readTimeout = 8000
            web.instanceFollowRedirects = false
            web.setRequestProperty("x-app", "huisbios")
            login?.let { web.setRequestProperty("Cookie", it) }
            if (body != null) {
                web.doOutput = true
                web.setRequestProperty("Content-Type", "application/json")
                web.outputStream.use { it.write(body.toString().toByteArray()) }
            }
            if (web.responseCode != 200) throw Refused(web.responseCode)
            val text = web.inputStream.use { it.readBytes().decodeToString() }
            return if (text.startsWith("{")) JSONObject(text) else JSONObject()          // a page of something else
        } finally {
            web.disconnect()
        }
    }
}
