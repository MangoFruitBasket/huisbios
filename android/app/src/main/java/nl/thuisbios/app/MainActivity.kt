package nl.thuisbios.app

import android.Manifest
import android.annotation.SuppressLint
import android.app.Activity
import android.content.ActivityNotFoundException
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.graphics.Bitmap
import android.net.ConnectivityManager
import android.net.LinkProperties
import android.net.Network
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import android.util.Base64
import android.view.Gravity
import android.view.View
import android.view.ViewGroup.LayoutParams.MATCH_PARENT
import android.view.ViewGroup.LayoutParams.WRAP_CONTENT
import android.view.WindowInsets
import android.webkit.CookieManager
import android.webkit.JavascriptInterface
import android.webkit.RenderProcessGoneDetail
import android.webkit.ValueCallback
import android.webkit.WebChromeClient
import android.webkit.WebResourceError
import android.webkit.WebResourceRequest
import android.webkit.WebResourceResponse
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.Button
import android.widget.FrameLayout
import android.widget.ImageView
import android.widget.LinearLayout
import android.widget.TextView
import android.widget.Toast
import android.window.OnBackInvokedDispatcher
import java.util.concurrent.Executors

/**
 * Two pages in one app: the friends part from the internet, and for an admin the admin part from home.
 * An admin sees the admin part whenever it can be reached, and the friends part otherwise.
 */
class MainActivity : Activity() {
    private lateinit var friends: WebView
    private lateinit var pages: FrameLayout
    private lateinit var problem: View
    private lateinit var missing: TextView      // for an admin: why this is the friends part
    private lateinit var update: TextView       // there is a new version of the app
    private lateinit var heading: LinearLayout  // the header and those two
    private val covered = HashSet<WebView>()    // pages with something open that goes over the header
    private var problems = emptyList<Pair<String, Int>>()
    private var admin: WebView? = null
    @Volatile private var adminLoaded: String? = null

    /** Where your own server answered on this network. Null closes the admin page: nothing of it goes out. */
    @Volatile private var home: String? = null
    private var onAdmin = false
    private var wantAdmin = false           // a notification asked for it, but the address isn't known yet
    private var wantPart = "#requests"      // and which page of it
    private var misses = 0
    private var touched = 0L                // the switch waits while someone is busy, see BUSY
    private var stay = 0L                   // an invitation was opened: its page stays for a moment
    private var left = 0L
    private var fresh = false               // back after a while: what was open then doesn't hold the switch
    @Volatile private var networks = 0      // counts changes, so an answer from the previous network doesn't count
    private var looking = false
    private var lookAgain = false
    private var login: String? = null

    private val main = Handler(Looper.getMainLooper())
    private val work = Executors.newSingleThreadExecutor()
    private val scout = Executors.newSingleThreadExecutor()     // of its own: finding home must not wait for the internet
    private var choosing: ValueCallback<Array<Uri>>? = null
    private var saving: ByteArray? = null

    private val network = object : ConnectivityManager.NetworkCallback() {
        private var last: Pair<Network, String>? = null
        override fun onLinkPropertiesChanged(n: Network, p: LinkProperties) {
            val now = n to p.linkAddresses.toString() + p.routes
            if (now != last) { last = now; changed() }
        }
        override fun onLost(n: Network) { last = null; changed() }
        private fun changed() {
            networks++
            home = null             // first prove again that this is home
            main.post { look() }
        }
    }

    override fun attachBaseContext(base: Context) = super.attachBaseContext(Home.local(base))

    override fun onCreate(state: Bundle?) {
        super.onCreate(state)
        Notifications.prepare(this)
        if (BuildConfig.TESTING) WebView.setWebContentsDebuggingEnabled(true)
        build()
        if (Build.VERSION.SDK_INT >= 33)
            onBackInvokedDispatcher.registerOnBackInvokedCallback(OnBackInvokedDispatcher.PRIORITY_DEFAULT) { back() }
        open(intent, true)
        if (stay == 0L && Home.login() != null && Home.addresses(this).isNotEmpty()) {
            pages.visibility = View.INVISIBLE       // first see which of the two it will be
            main.postDelayed({ pages.visibility = View.VISIBLE }, 2500)
        }
        if (state == null) ask()
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        open(intent, false)
    }

    private fun open(intent: Intent, first: Boolean) {
        wantAdmin = intent.getBooleanExtra(Notifications.ADMIN, false) && Home.addresses(this).isNotEmpty()
        wantPart = intent.getStringExtra(Notifications.PART)?.takeIf { it == "#inbox" } ?: "#requests"
        val link = intent.data?.toString()?.takeIf { Home.sameSite(it, BuildConfig.SERVER) }
        if (link != null) {
            stay = SystemClock.elapsedRealtime() + 10_000
            show(false)
        }
        if (first || link != null) friends.loadUrl(link ?: BuildConfig.SERVER)
        if (!first && wantAdmin) { misses = 0; look() }
        setIntent(Intent())
    }

    override fun onStart() {
        super.onStart()
        getSystemService(ConnectivityManager::class.java).registerDefaultNetworkCallback(network)
        Update.changed = { main.post { offer() } }
        Update.goOn(this)
        offer()
        fresh = SystemClock.elapsedRealtime() - left > 60_000
        login = null                // asks the server again who this is
        look()
        watch.run()
    }

    override fun onStop() {
        super.onStop()
        getSystemService(ConnectivityManager::class.java).unregisterNetworkCallback(network)
        main.removeCallbacks(watch)
        Update.changed = null
        networks++
        home = null
        left = SystemClock.elapsedRealtime()
        CookieManager.getInstance().flush()
    }

    override fun onDestroy() {
        work.shutdown()
        scout.shutdown()
        friends.destroy()
        admin?.destroy()
        super.onDestroy()
    }

    override fun onUserInteraction() {
        super.onUserInteraction()
        touched = SystemClock.elapsedRealtime()
    }

    /** Every two seconds: did someone log in or out? Every ten: is the admin part still there? */
    private val watch = object : Runnable {
        private var beat = 0
        override fun run() {
            val now = Home.login()
            if (now != login) {
                login = now
                touched = 0
                if (now == null) { Home.forget(this@MainActivity); home = null; problems = emptyList(); misses = 9; settle() }
                else {
                    work.execute { Home.refresh(applicationContext, now); main.post { look(); offer() } }
                }
            } else if (beat++ % 5 == 0 || home == null && onAdmin) look()
            else if (home != null && !onAdmin) toAdmin()
            main.postDelayed(this, 2000)
        }
    }

    /** At the first launch, before logging in. After two refusals Android doesn't show it any more. */
    private fun ask() {
        if (Build.VERSION.SDK_INT >= 33 && checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED)
            requestPermissions(arrayOf(Manifest.permission.POST_NOTIFICATIONS), 1)
    }

    private fun look() {
        if (isDestroyed) return
        // never cut one off for the next: an address that doesn't answer takes seconds, and then none would finish
        if (looking) { lookAgain = true; return }
        looking = true
        lookAgain = false
        val here = networks
        scout.execute {
            val search = Home.find(applicationContext, adminLoaded)
            val found = search.address
            main.post {
                looking = false
                if (isDestroyed) return@post
                if (here != networks) { look(); return@post }
                home = found
                problems = search.problems
                if (found == null && lookAgain) look()
                misses = if (found != null) 0 else misses + 1
                settle()
            }
        }
    }

    /** Shows what fits what is known now. */
    private fun settle() {
        val there = home
        if (there != null) {
            missing.visibility = View.GONE
            if (wantAdmin) {
                wantAdmin = false
                adminPage(there, wantPart)
                show(true)
            } else if (onAdmin) adminPage(there)
            else toAdmin()
        } else if (misses >= 2) {           // one miss can be a hiccup
            missing.visibility = if (problems.isEmpty()) View.GONE else View.VISIBLE
            if (wantAdmin) toast(R.string.away) else if (onAdmin) toast(R.string.admin_gone)
            wantAdmin = false
            show(false)
            pages.visibility = View.VISIBLE
        }
    }

    /** Not while someone is typing, has a title open or just touched the screen: then a moment later. */
    private fun toAdmin() {
        val now = SystemClock.elapsedRealtime()
        if (now < stay || touched > now - 4000) return
        if (fresh || pages.visibility != View.VISIBLE) return show(true)
        friends.evaluateJavascript("$BUSY(${touched > now - 30_000})") { if (it != "true" && home != null && !onAdmin) show(true) }
    }

    private fun adminPage(address: String, part: String? = null) {
        val page = admin ?: web(false).also { admin = it; it.id = R.id.admin_page; pages.addView(it, 0, FrameLayout.LayoutParams(MATCH_PARENT, MATCH_PARENT)) }
        if (adminLoaded != address || part != null) {
            val spot = part ?: page.url?.let { Uri.parse(it).encodedFragment }?.let { "#$it" } ?: ""
            Home.carry(this, address)
            adminLoaded = address
            page.loadUrl("$address/$spot")
        }
    }

    private fun show(wanted: Boolean) {
        val there = home
        onAdmin = wanted && there != null
        if (onAdmin) {
            adminPage(there!!)
            fresh = false
            pages.visibility = View.VISIBLE
        }
        admin?.visibility = if (onAdmin) View.VISIBLE else View.GONE
        friends.visibility = if (onAdmin) View.GONE else View.VISIBLE
        fitHeader()
        problem.visibility = if (failed[if (onAdmin) admin else friends] == true) View.VISIBLE else View.GONE
    }

    private fun fitHeader() {
        val page = if (onAdmin) admin else friends
        heading.visibility = if (page in covered && failed[page] != true) View.GONE else View.VISIBLE
    }

    private fun offer() {
        val name = Home.newer(this)
        update.visibility = if (name == null) View.GONE else View.VISIBLE
        update.text = when (Update.state) {
            Update.State.NONE -> getString(R.string.update, name)
            Update.State.LOADING -> getString(R.string.update_loading, name)
            Update.State.INSTALLING -> getString(R.string.update_installing)
            Update.State.FAILED -> getString(R.string.update_failed)
        }
    }

    /** Which address was tried, and what happened there. */
    private fun explain() {
        val text = problems.joinToString("\n\n") { (address, why) -> address + "\n" + getString(why) }
        android.app.AlertDialog.Builder(this).setTitle(R.string.missing).setMessage(text + "\n\n" + getString(R.string.away))
            .setPositiveButton(R.string.retry) { _, _ -> login = null; look() }.setNegativeButton(R.string.close, null).show()
    }

    // the screen
    private val failed = HashMap<WebView?, Boolean>()
    private fun dp(n: Int) = (n * resources.displayMetrics.density).toInt()
    private fun toast(text: Int) = Toast.makeText(this, text, Toast.LENGTH_LONG).show()

    private fun build() {
        fun strip(color: Int, tapped: () -> Unit) = TextView(this).apply {
            visibility = View.GONE
            gravity = Gravity.CENTER
            textSize = 13f
            minHeight = dp(48)
            setPadding(dp(16), dp(6), dp(16), dp(6))
            setTextColor(getColor(color))
            setBackgroundColor(getColor(R.color.wall))
            setOnClickListener { tapped() }
        }
        missing = strip(R.color.dim) { explain() }.apply { setText(R.string.missing_why) }
        update = strip(R.color.ticket) { Update.ask(this) }
        friends = web(true)
        problem = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            gravity = Gravity.CENTER
            visibility = View.GONE
            isClickable = true
            setBackgroundColor(getColor(R.color.night))
            setPadding(dp(32), 0, dp(32), 0)
            addView(TextView(context).apply { setText(R.string.offline); textSize = 17f; gravity = Gravity.CENTER; setTextColor(getColor(R.color.screen)) })
            addView(Button(context).apply {
                setText(R.string.retry)
                setOnClickListener { val page = if (onAdmin) admin else friends; if (page === friends && page.url == null) page.loadUrl(BuildConfig.SERVER) else page?.reload() }
            }, LinearLayout.LayoutParams(WRAP_CONTENT, WRAP_CONTENT).apply { topMargin = dp(16) })
        }
        pages = FrameLayout(this).apply {
            for (v in listOf(friends, problem)) addView(v, FrameLayout.LayoutParams(MATCH_PARENT, MATCH_PARENT))
        }
        val header = FrameLayout(this).apply {
            addView(ImageView(context).apply { setImageResource(R.drawable.logo); contentDescription = getString(R.string.app_name) },
                FrameLayout.LayoutParams(WRAP_CONTENT, WRAP_CONTENT, Gravity.CENTER_VERTICAL or Gravity.START).apply { marginStart = dp(16) })
        }
        heading = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            addView(header, LinearLayout.LayoutParams(MATCH_PARENT, dp(60)))
            addView(update, LinearLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT))
            addView(missing, LinearLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT))
        }
        val root = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setBackgroundColor(getColor(R.color.night))
            addView(heading, LinearLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT))
            addView(pages, LinearLayout.LayoutParams(MATCH_PARENT, 0, 1f))
        }
        if (Build.VERSION.SDK_INT >= 30) {
            window.setDecorFitsSystemWindows(false)
            root.setOnApplyWindowInsetsListener { v, all ->
                val i = all.getInsets(WindowInsets.Type.systemBars() or WindowInsets.Type.displayCutout() or WindowInsets.Type.ime())
                v.setPadding(i.left, i.top, i.right, i.bottom)
                WindowInsets.CONSUMED
            }
        }
        setContentView(root)
        show(false)
    }

    @SuppressLint("SetJavaScriptEnabled")
    private fun web(forFriends: Boolean) = WebView(this).apply {
        setBackgroundColor(getColor(R.color.night))
        overScrollMode = View.OVER_SCROLL_NEVER
        settings.javaScriptEnabled = true
        settings.userAgentString += " Thuisbios/" + BuildConfig.VERSION_NAME        // so the pages leave out their own header
        settings.domStorageEnabled = true
        settings.allowFileAccess = false
        settings.allowContentAccess = false
        CookieManager.getInstance().setAcceptThirdPartyCookies(this, false)
        addJavascriptInterface(Language(!forFriends), "ThuisbiosApp")
        if (!forFriends) {
            addJavascriptInterface(Saver(), "ThuisbiosSave")
            setDownloadListener { url, _, _, _, _ ->
                if (url.startsWith("blob:")) evaluateJavascript("window.thuisbiosSave?.(${org.json.JSONObject.quote(url)})", null)
            }
        }
        webViewClient = object : WebViewClient() {
            private var broken = false
            override fun shouldOverrideUrlLoading(v: WebView, r: WebResourceRequest): Boolean {
                val own = if (forFriends) BuildConfig.SERVER else home ?: return true
                if (Home.sameSite(r.url.toString(), own)) return false
                if (r.hasGesture()) try {
                    startActivity(Intent(Intent.ACTION_VIEW, r.url).addCategory(Intent.CATEGORY_BROWSABLE))
                } catch (e: ActivityNotFoundException) { toast(R.string.no_app) }
                return true
            }

            override fun shouldInterceptRequest(v: WebView, r: WebResourceRequest): WebResourceResponse? {
                if (forFriends || r.url.scheme == "data" || r.url.scheme == "blob") return null
                val url = r.url.toString()
                // posters come from the internet; everything private only goes to the server that proved itself
                if (r.url.scheme == "https" && !Home.isPrivate(url)) return null
                // back from another app, such as a password manager, or on a new network: wait for that proof
                val end = System.nanoTime() + 6_000_000_000
                while (home == null && adminLoaded?.let { Home.sameSite(url, it) } == true && System.nanoTime() < end) Thread.sleep(50)
                if (home?.let { Home.sameSite(url, it) } == true) return null
                return WebResourceResponse("text/plain", "utf-8", 503, "Not at home", emptyMap(), "".byteInputStream())
            }

            override fun onPageStarted(v: WebView, url: String, icon: Bitmap?) { broken = false; covered.remove(v); fitHeader() }
            override fun onReceivedError(v: WebView, r: WebResourceRequest, e: WebResourceError) { if (r.isForMainFrame) broken = true }
            override fun onReceivedHttpError(v: WebView, r: WebResourceRequest, e: WebResourceResponse) { if (r.isForMainFrame && e.statusCode >= 500) broken = true }
            override fun onPageFinished(v: WebView, url: String) {
                failed[v] = broken
                if (!forFriends && !broken) v.evaluateJavascript(KEEP_FILES, null)
                show(onAdmin)
            }
            override fun onRenderProcessGone(v: WebView, d: RenderProcessGoneDetail): Boolean { recreate(); return true }
        }
        webChromeClient = object : WebChromeClient() {
            override fun onShowFileChooser(v: WebView, done: ValueCallback<Array<Uri>>, p: FileChooserParams): Boolean {
                choosing?.onReceiveValue(null)
                choosing = done
                // torrent and nzb files often have no known type on a phone, so everything can be chosen
                val pick = Intent(Intent.ACTION_OPEN_DOCUMENT).addCategory(Intent.CATEGORY_OPENABLE).setType("*/*")
                    .putExtra(Intent.EXTRA_ALLOW_MULTIPLE, p.mode == FileChooserParams.MODE_OPEN_MULTIPLE)
                return try { startActivityForResult(pick, CHOOSE); true } catch (e: ActivityNotFoundException) { choosing = null; false }
            }
        }
    }

    /** One choice for both parts of the app, its own texts and the notifications. See follow() in ui.js. */
    inner class Language(private val forAdmin: Boolean) {
        @JavascriptInterface
        fun lang(): String = Home.language(applicationContext)

        @JavascriptInterface
        fun use(code: String) {
            if (code !in listOf("", "en", "nl") || code == lang()) return
            Home.choose(applicationContext, code, forAdmin)
            main.post { recreate() }
        }

        /** Something opened that needs the whole screen, such as searching, or it closed again. */
        @JavascriptInterface
        fun cover(open: Boolean) {
            main.post {
                val page = (if (forAdmin) admin else friends) ?: return@post
                if (open) covered.add(page) else covered.remove(page)
                fitHeader()
            }
        }

        /** What was chosen in the other part and this account doesn't have yet. */
        @JavascriptInterface
        fun other(): String? = Home.owed(applicationContext, forAdmin)

        @JavascriptInterface
        fun done() = Home.paid(applicationContext, forAdmin)
    }

    /** What the admin page asks of the app. */
    inner class Saver {
        /** Logging out there logs out of the whole app: you'd be sent back to the admin part otherwise. */
        @JavascriptInterface
        fun leave() { main.post { friends.evaluateJavascript(LEAVE, null) } }

        /** "Save the log": a page in an app can't save a file by itself. */
        @JavascriptInterface
        fun file(name: String, base64: String) {
            val bytes = Base64.decode(base64, Base64.DEFAULT)
            main.post {
                saving = bytes
                try {
                    startActivityForResult(Intent(Intent.ACTION_CREATE_DOCUMENT).addCategory(Intent.CATEGORY_OPENABLE).setType("text/plain")
                        .putExtra(Intent.EXTRA_TITLE, name), SAVE)
                } catch (e: ActivityNotFoundException) { toast(R.string.no_app) }
            }
        }
    }

    @Deprecated("The newer way needs a library")
    override fun onActivityResult(request: Int, result: Int, data: Intent?) {
        if (request == CHOOSE) {
            val many = data?.clipData
            choosing?.onReceiveValue(if (result != RESULT_OK) null
                else if (many != null) Array(many.itemCount) { many.getItemAt(it).uri } else data?.data?.let { arrayOf(it) })
            choosing = null
        } else if (request == SAVE) {
            val bytes = saving
            val to = data?.data
            saving = null
            if (result == RESULT_OK && to != null && bytes != null) work.execute {
                val ok = try { contentResolver.openOutputStream(to)!!.use { it.write(bytes) }; true } catch (e: Exception) { false }
                main.post { toast(if (ok) R.string.saved else R.string.not_saved) }
            }
        }
    }

    @SuppressLint("GestureBackNavigation")
    @Deprecated("Before Android 13")
    override fun onBackPressed() = back()

    /** Closes what is open first: a window, a search, a page. Then the app. */
    private fun back() {
        val page = if (onAdmin) admin!! else friends
        page.evaluateJavascript(BACK) { closed ->
            if (closed == "true") return@evaluateJavascript
            if (page.canGoBack()) page.goBack() else moveTaskToBack(true)
        }
    }

    private companion object {
        const val CHOOSE = 2
        const val SAVE = 3
        const val BACK = """(() => {
            const d = [...document.querySelectorAll("dialog[open]")].pop();
            if (d) { d.close(); return true; }
            const i = document.querySelector(".find input");
            if (i && i.value) { i.value = ""; i.dispatchEvent(new Event("input")); return true; }
            return false; })()"""
        const val BUSY = """(typing => !!document.querySelector("dialog[open]") || !!document.querySelector(".find input")?.value
            || typing && /INPUT|SELECT|TEXTAREA/.test(document.activeElement?.tagName))"""
        const val LEAVE = """fetch("/api/logout", { method: "POST", headers: { "x-app": "huisbios" } }).finally(() => location.replace("/"))"""
        const val KEEP_FILES = """(() => {
            if (window.thuisbiosSave) return;
            const files = new Map(), make = URL.createObjectURL.bind(URL);
            URL.createObjectURL = f => { const u = make(f); files.clear(); files.set(u, f); return u; };
            window.thuisbiosSave = u => { const f = files.get(u); if (!f) return; const r = new FileReader();
              r.onload = () => ThuisbiosSave.file("thuisbios-log.txt", r.result.split(",")[1]); r.readAsDataURL(f); };
          })()"""
    }
}
