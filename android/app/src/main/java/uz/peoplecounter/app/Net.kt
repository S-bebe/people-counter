package uz.peoplecounter.app

import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import okhttp3.OkHttpClient
import okhttp3.Request
import org.json.JSONObject
import java.io.IOException
import java.security.KeyStore
import java.security.MessageDigest
import java.security.cert.CertificateFactory
import java.security.cert.X509Certificate
import java.util.concurrent.TimeUnit
import javax.net.ssl.SSLContext
import javax.net.ssl.TrustManagerFactory
import javax.net.ssl.X509TrustManager

class CaMismatchException : SecurityException("CA fingerprint mismatch")

object Net {
    private var cached: Pair<ServerConfig, OkHttpClient>? = null

    fun sha256Hex(bytes: ByteArray): String =
        MessageDigest.getInstance("SHA-256").digest(bytes).joinToString("") { "%02x".format(it) }

    private fun parseCert(pem: String): X509Certificate =
        CertificateFactory.getInstance("X.509").generateCertificate(pem.byteInputStream()) as X509Certificate

    /**
     * Downloads the laptop's root CA over plain HTTP (local network) and accepts it only if its
     * SHA-256 matches the fingerprint from the QR code — so a fake server cannot slip in its own CA.
     */
    suspend fun fetchVerifiedCa(inv: Invite): String = withContext(Dispatchers.IO) {
        val fp = inv.fp ?: throw CaMismatchException()
        val plain = OkHttpClient.Builder()
            .connectTimeout(5, TimeUnit.SECONDS)
            .readTimeout(10, TimeUnit.SECONDS)
            .build()
        val req = Request.Builder().url("http://${inv.host}:${inv.caPort}/ca.crt").build()
        plain.newCall(req).execute().use { resp ->
            if (!resp.isSuccessful) throw IOException("HTTP ${resp.code}")
            val pem = resp.body?.string() ?: throw IOException("empty body")
            if (sha256Hex(parseCert(pem).encoded) != fp) throw CaMismatchException()
            pem
        }
    }

    /** HTTPS/WSS client that trusts ONLY the laptop's CA (pinned). */
    fun client(cfg: ServerConfig): OkHttpClient {
        cached?.let { (c, client) -> if (c == cfg) return client }
        val ks = KeyStore.getInstance(KeyStore.getDefaultType()).apply {
            load(null, null)
            setCertificateEntry("people-counter-ca", parseCert(cfg.caPem))
        }
        val tmf = TrustManagerFactory.getInstance(TrustManagerFactory.getDefaultAlgorithm()).apply { init(ks) }
        val tm = tmf.trustManagers.first { it is X509TrustManager } as X509TrustManager
        val ssl = SSLContext.getInstance("TLS").apply { init(null, arrayOf(tm), null) }
        val client = OkHttpClient.Builder()
            .sslSocketFactory(ssl.socketFactory, tm)
            .connectTimeout(5, TimeUnit.SECONDS)
            .readTimeout(15, TimeUnit.SECONDS)
            .pingInterval(15, TimeUnit.SECONDS)
            .build()
        cached = cfg to client
        return client
    }

    suspend fun getJson(cfg: ServerConfig, path: String): JSONObject = withContext(Dispatchers.IO) {
        val req = Request.Builder().url(cfg.baseUrl + path).header("X-Token", cfg.token).build()
        client(cfg).newCall(req).execute().use { resp ->
            if (!resp.isSuccessful) throw IOException("HTTP ${resp.code}")
            JSONObject(resp.body?.string() ?: "{}")
        }
    }
}
