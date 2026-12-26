package nl.thuisbios.app

import android.content.Context
import android.util.Log
import android.webkit.CookieManager
import org.json.JSONArray
import org.json.JSONObject
import org.unifiedpush.android.connector.UnifiedPush
import java.io.IOException
import java.net.HttpURLConnection
import java.net.URI
import java.net.URL
import java.security.MessageDigest
import java.security.SecureRandom
import javax.crypto.Mac
import javax.crypto.spec.SecretKeySpec

/** What the app asks the server itself, next to the pages. Everything here waits for the network: never on the main thread. */
object Home {
    private const val COOKIE = "huisbios_friend"

    private fun prefs(c: Context) = c.getSharedPreferences("home", Context.MODE_PRIVATE)

    /** The login of the friends part, null when nobody is logged in. */
    fun login(): String? = CookieManager.getInstance().getCookie(BuildConfig.SERVER)
        ?.split(";")?.map { it.trim() }?.firstOrNull { it.startsWith("$COOKIE=") && it.length > COOKIE.length + 1 }

    /** Addresses of the admin part. Empty for everyone but the owner. */
    fun addresses(c: Context): List<String> = prefs(c).getString("addresses", null)
        ?.let { JSONArray(it) }?.let { a -> List(a.length()) { a.getString(it) } }.orEmpty().filter(::isPrivate)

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
            .putString("key", admin?.getString("key")).apply()
        try {
            // always Google's service through our own app; the server doesn't accept another one
            UnifiedPush.saveDistributor(c, c.packageName)
            UnifiedPush.register(c, vapid = answer.getString("key"))
        } catch (e: Exception) {
            Log.w("Thuisbios", "no notifications", e)
        }
    }

    fun savePhone(endpoint: String, key: String, auth: String) {
        val login = login() ?: return
        call("${BuildConfig.SERVER}/api/phone", login, JSONObject().put("endpoint", endpoint).put("p256dh", key).put("auth", auth))
    }

    /**
     * The first address where your own server answers, or null.
     * Another network can have a device at the same address, so the server has to prove itself before
     * the app opens the page or sends the login.
     */
    fun find(c: Context): String? {
        val key = prefs(c).getString("key", null) ?: return null
        return addresses(c).firstOrNull { address ->
            val nonce = ByteArray(16).also { SecureRandom().nextBytes(it) }.hex()
            try {
                val proof = call("$address/api/here/$nonce", null).getString("proof")
                MessageDigest.isEqual(proof.toByteArray(), prove(key, nonce).toByteArray())
            } catch (e: Exception) {
                false
            }
        }
    }

    fun prove(key: String, nonce: String): String = Mac.getInstance("HmacSHA256").run {
        init(SecretKeySpec(key.chunked(2).map { it.toInt(16).toByte() }.toByteArray(), "HmacSHA256"))
        doFinal(nonce.toByteArray()).hex()
    }

    private fun ByteArray.hex() = joinToString("") { "%02x".format(it) }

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
            web.connectTimeout = 4000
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
            return if (text.startsWith("{")) JSONObject(text) else JSONObject()
        } finally {
            web.disconnect()
        }
    }
}
