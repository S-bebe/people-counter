package uz.peoplecounter.app

import android.Manifest
import android.annotation.SuppressLint
import android.content.pm.PackageManager
import android.net.http.SslCertificate
import android.net.http.SslError
import android.os.Bundle
import android.webkit.GeolocationPermissions
import android.webkit.PermissionRequest
import android.webkit.SslErrorHandler
import android.webkit.WebChromeClient
import android.webkit.WebSettings
import android.webkit.WebView
import android.webkit.WebViewClient
import androidx.activity.OnBackPressedCallback
import androidx.activity.result.contract.ActivityResultContracts
import androidx.appcompat.app.AppCompatActivity
import androidx.core.content.ContextCompat
import java.io.ByteArrayInputStream
import java.net.URLEncoder
import java.security.cert.CertificateFactory
import java.security.cert.X509Certificate

/**
 * The whole laptop website (dashboard, charts, map, web camera) inside the app.
 * TLS: the laptop's certificate is accepted only if it is signed by the CA pinned at QR scan time.
 */
class WebActivity : AppCompatActivity() {

    private lateinit var web: WebView
    private lateinit var cfg: ServerConfig
    private lateinit var ca: X509Certificate

    private var pendingWebPermission: PermissionRequest? = null
    private var pendingGeo: Pair<String, GeolocationPermissions.Callback>? = null

    private val askPermissions =
        registerForActivityResult(ActivityResultContracts.RequestMultiplePermissions()) { granted ->
            pendingWebPermission?.let { req ->
                val ok = req.resources.filter { r ->
                    r != PermissionRequest.RESOURCE_VIDEO_CAPTURE || granted[Manifest.permission.CAMERA] == true ||
                        has(Manifest.permission.CAMERA)
                }
                if (ok.isEmpty()) req.deny() else req.grant(ok.toTypedArray())
            }
            pendingWebPermission = null
            pendingGeo?.let { (origin, cb) -> cb.invoke(origin, has(Manifest.permission.ACCESS_FINE_LOCATION) ||
                has(Manifest.permission.ACCESS_COARSE_LOCATION), false) }
            pendingGeo = null
        }

    @SuppressLint("SetJavaScriptEnabled")
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val saved = Prefs.load(this)
        if (saved == null) {
            finish()
            return
        }
        cfg = saved
        ca = CertificateFactory.getInstance("X.509")
            .generateCertificate(cfg.caPem.byteInputStream()) as X509Certificate

        web = WebView(this)
        setContentView(web)
        web.settings.apply {
            javaScriptEnabled = true
            domStorageEnabled = true          // localStorage + IndexedDB (offline copy of stats)
            databaseEnabled = true
            mediaPlaybackRequiresUserGesture = false
            setGeolocationEnabled(true)
            cacheMode = WebSettings.LOAD_DEFAULT
            mixedContentMode = WebSettings.MIXED_CONTENT_NEVER_ALLOW
        }
        web.webViewClient = object : WebViewClient() {
            override fun onReceivedSslError(view: WebView, handler: SslErrorHandler, error: SslError) {
                if (isOurServer(error)) handler.proceed() else handler.cancel()
            }
        }
        web.webChromeClient = object : WebChromeClient() {
            override fun onPermissionRequest(request: PermissionRequest) {
                if (!request.origin.toString().startsWith(cfg.baseUrl)) {
                    request.deny()
                    return
                }
                runOnUiThread {
                    if (has(Manifest.permission.CAMERA)) {
                        request.grant(request.resources)
                    } else {
                        pendingWebPermission = request
                        askPermissions.launch(arrayOf(Manifest.permission.CAMERA))
                    }
                }
            }

            override fun onGeolocationPermissionsShowPrompt(origin: String, callback: GeolocationPermissions.Callback) {
                if (!cfg.baseUrl.startsWith(origin.trimEnd('/'))) {
                    callback.invoke(origin, false, false)
                    return
                }
                if (has(Manifest.permission.ACCESS_FINE_LOCATION)) {
                    callback.invoke(origin, true, false)
                } else {
                    pendingGeo = origin to callback
                    askPermissions.launch(
                        arrayOf(Manifest.permission.ACCESS_FINE_LOCATION, Manifest.permission.ACCESS_COARSE_LOCATION)
                    )
                }
            }
        }

        onBackPressedDispatcher.addCallback(this, object : OnBackPressedCallback(true) {
            override fun handleOnBackPressed() {
                if (web.canGoBack()) web.goBack() else finish()
            }
        })

        if (savedInstanceState != null) {
            web.restoreState(savedInstanceState)
        } else {
            web.loadUrl(cfg.baseUrl + "/?t=" + URLEncoder.encode(cfg.token, "UTF-8"))
        }
    }

    override fun onSaveInstanceState(outState: Bundle) {
        super.onSaveInstanceState(outState)
        if (::web.isInitialized) web.saveState(outState)
    }

    override fun onDestroy() {
        if (::web.isInitialized) web.destroy()
        super.onDestroy()
    }

    private fun has(p: String) = ContextCompat.checkSelfPermission(this, p) == PackageManager.PERMISSION_GRANTED

    /** True only for our laptop's address and a certificate signed by the pinned CA. */
    private fun isOurServer(error: SslError): Boolean {
        if (!error.url.startsWith(cfg.baseUrl)) return false
        val cert = x509(error.certificate) ?: return false
        return try {
            cert.checkValidity()
            cert.verify(ca.publicKey)
            true
        } catch (e: Exception) {
            false
        }
    }

    private fun x509(c: SslCertificate): X509Certificate? {
        // "x509-certificate" holds the DER bytes on every Android version (public getter only on API 29+).
        val der = SslCertificate.saveState(c).getByteArray("x509-certificate") ?: return null
        return try {
            CertificateFactory.getInstance("X.509").generateCertificate(ByteArrayInputStream(der)) as X509Certificate
        } catch (e: Exception) {
            null
        }
    }
}
