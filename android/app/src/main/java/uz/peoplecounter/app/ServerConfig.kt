package uz.peoplecounter.app

import android.content.Context
import android.net.Uri
import java.net.URLEncoder

/** Parsed invite QR: https://<ip>:<port>/?t=<token>&ca=<ca_http_port>&fp=<sha256 of CA>. */
data class Invite(val host: String, val port: Int, val caPort: Int, val token: String, val fp: String?)

/** Saved connection to the laptop; caPem is the laptop's local CA, verified by fingerprint. */
data class ServerConfig(
    val host: String,
    val port: Int,
    val caPort: Int,
    val token: String,
    val fp: String,
    val caPem: String,
) {
    val baseUrl: String get() = "https://$host:$port"
    val wsUrl: String get() = "wss://$host:$port/ws/camera?t=" + URLEncoder.encode(token, "UTF-8")

    companion object {
        fun parseInvite(text: String): Invite? {
            val uri = try {
                Uri.parse(text.trim())
            } catch (e: Exception) {
                return null
            }
            if (uri.scheme != "https") return null
            val host = uri.host?.takeIf { it.isNotEmpty() } ?: return null
            val token = uri.getQueryParameter("t")?.takeIf { it.isNotEmpty() } ?: return null
            val caPort = uri.getQueryParameter("ca")?.toIntOrNull() ?: 8080
            val fp = uri.getQueryParameter("fp")?.lowercase()
            return Invite(host, if (uri.port > 0) uri.port else 443, caPort, token, fp)
        }
    }
}

object Prefs {
    private const val NAME = "server"

    fun load(ctx: Context): ServerConfig? {
        val p = ctx.getSharedPreferences(NAME, Context.MODE_PRIVATE)
        val host = p.getString("host", null) ?: return null
        return ServerConfig(
            host = host,
            port = p.getInt("port", 8443),
            caPort = p.getInt("caPort", 8080),
            token = p.getString("token", null) ?: return null,
            fp = p.getString("fp", null) ?: return null,
            caPem = p.getString("caPem", null) ?: return null,
        )
    }

    fun save(ctx: Context, c: ServerConfig) {
        ctx.getSharedPreferences(NAME, Context.MODE_PRIVATE).edit()
            .putString("host", c.host)
            .putInt("port", c.port)
            .putInt("caPort", c.caPort)
            .putString("token", c.token)
            .putString("fp", c.fp)
            .putString("caPem", c.caPem)
            .apply()
    }

    fun clear(ctx: Context) {
        ctx.getSharedPreferences(NAME, Context.MODE_PRIVATE).edit().clear().apply()
    }
}
