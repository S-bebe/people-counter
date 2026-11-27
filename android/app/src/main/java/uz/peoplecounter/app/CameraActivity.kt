package uz.peoplecounter.app

import android.Manifest
import android.annotation.SuppressLint
import android.content.Intent
import android.content.pm.PackageManager
import android.graphics.Bitmap
import android.graphics.Matrix
import android.location.Location
import android.location.LocationListener
import android.location.LocationManager
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import android.util.Size
import android.view.View
import android.view.WindowManager
import android.widget.TextView
import android.widget.Toast
import androidx.activity.result.contract.ActivityResultContracts
import androidx.appcompat.app.AppCompatActivity
import androidx.camera.core.CameraSelector
import androidx.camera.core.ImageAnalysis
import androidx.camera.core.ImageProxy
import androidx.camera.core.Preview
import androidx.camera.core.resolutionselector.AspectRatioStrategy
import androidx.camera.core.resolutionselector.ResolutionSelector
import androidx.camera.core.resolutionselector.ResolutionStrategy
import androidx.camera.lifecycle.ProcessCameraProvider
import androidx.camera.view.PreviewView
import androidx.core.content.ContextCompat
import androidx.lifecycle.lifecycleScope
import com.google.android.material.button.MaterialButton
import kotlinx.coroutines.launch
import okhttp3.Request
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import okio.ByteString.Companion.toByteString
import org.json.JSONArray
import org.json.JSONObject
import java.io.ByteArrayOutputStream
import java.util.concurrent.ConcurrentSkipListSet
import java.util.concurrent.ExecutorService
import java.util.concurrent.Executors
import java.util.concurrent.atomic.AtomicInteger
import kotlin.math.roundToInt

/**
 * Phone camera -> JPEG frames over WSS to the laptop; draws the returned tracks / counters.
 * The phone never sends more than `max_in_flight` unanswered frames, so latency cannot build up.
 */
class CameraActivity : AppCompatActivity() {

    private lateinit var cfg: ServerConfig
    private lateinit var previewView: PreviewView
    private lateinit var overlay: OverlayView
    private lateinit var status: TextView
    private lateinit var gpsText: TextView
    private lateinit var lineHint: TextView
    private lateinit var kpiNow: TextView
    private lateinit var kpiUnique: TextView
    private lateinit var kpiIn: TextView
    private lateinit var kpiOut: TextView

    private val main = Handler(Looper.getMainLooper())
    private lateinit var analysisExecutor: ExecutorService

    // Settings from /client-config (defaults match config.yaml)
    @Volatile private var sendFps = 15.0
    @Volatile private var sendWidth = 640
    @Volatile private var jpegQuality = 70
    @Volatile private var maxInFlight = 2
    @Volatile private var gpsIntervalMs = 10_000L

    @Volatile private var ws: WebSocket? = null
    @Volatile private var wsOpen = false
    @Volatile private var stopped = false
    private val unacked = AtomicInteger(0)
    private val pending = ConcurrentSkipListSet<Int>()
    @Volatile private var lastSendMs = 0L
    @Volatile private var lastResultMs = 0L

    private var locationManager: LocationManager? = null
    @Volatile private var lastFix: Location? = null
    @Volatile private var lastGpsSentMs = 0L
    // All methods overridden explicitly: on Android 8-10 they are abstract in the framework
    // interface and a SAM lambda would crash with AbstractMethodError when a provider toggles.
    private val locationListener = object : LocationListener {
        override fun onLocationChanged(location: Location) {
            lastFix = location
            gpsText.text = getString(R.string.gps_acc, location.accuracy.roundToInt())
        }

        override fun onProviderEnabled(provider: String) {}

        override fun onProviderDisabled(provider: String) {}

        @Deprecated("Deprecated in Java")
        override fun onStatusChanged(provider: String?, status: Int, extras: Bundle?) {}
    }

    private val permissions = registerForActivityResult(ActivityResultContracts.RequestMultiplePermissions()) { granted ->
        if (granted[Manifest.permission.CAMERA] == true) startCamera() else {
            Toast.makeText(this, R.string.need_camera, Toast.LENGTH_LONG).show()
            finish()
        }
        startGps()
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        cfg = Prefs.load(this) ?: run {
            startActivity(Intent(this, MainActivity::class.java))
            finish()
            return
        }
        setContentView(R.layout.activity_camera)
        window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        previewView = findViewById(R.id.preview)
        overlay = findViewById(R.id.overlay)
        status = findViewById(R.id.status)
        gpsText = findViewById(R.id.gps)
        lineHint = findViewById(R.id.lineHint)
        kpiNow = findViewById(R.id.kpiNow)
        kpiUnique = findViewById(R.id.kpiUnique)
        kpiIn = findViewById(R.id.kpiIn)
        kpiOut = findViewById(R.id.kpiOut)
        previewView.scaleType = PreviewView.ScaleType.FIT_CENTER
        analysisExecutor = Executors.newSingleThreadExecutor()
        gpsText.text = getString(R.string.gps_off)
        status.text = getString(R.string.connecting)

        findViewById<MaterialButton>(R.id.btnLine).setOnClickListener {
            overlay.editingLine = !overlay.editingLine
            lineHint.visibility = if (overlay.editingLine) View.VISIBLE else View.GONE
        }
        findViewById<MaterialButton>(R.id.btnStats).setOnClickListener {
            startActivity(Intent(this, WebActivity::class.java))
        }
        overlay.onLinePicked = { pts ->
            lineHint.visibility = View.GONE
            val arr = JSONArray()
            pts.forEach { p -> arr.put(JSONArray().put(p[0].toDouble()).put(p[1].toDouble())) }
            ws?.send(JSONObject().put("type", "line").put("points", arr).toString())
        }

        lifecycleScope.launch {
            try {
                val c = Net.getJson(cfg, "/client-config")
                sendFps = c.optDouble("send_fps", sendFps)
                sendWidth = c.optInt("send_width", sendWidth)
                jpegQuality = (c.optDouble("jpeg_quality", 0.7) * 100).roundToInt().coerceIn(30, 95)
                maxInFlight = c.optInt("max_in_flight", maxInFlight)
                gpsIntervalMs = (c.optDouble("gps_interval_s", 10.0) * 1000).toLong()
            } catch (_: Exception) {
                // defaults are fine; connection problems are shown by the WebSocket status
            }
            connect()
        }

        val needed = arrayOf(
            Manifest.permission.CAMERA,
            Manifest.permission.ACCESS_FINE_LOCATION,
            Manifest.permission.ACCESS_COARSE_LOCATION,
        )
        if (ContextCompat.checkSelfPermission(this, Manifest.permission.CAMERA) == PackageManager.PERMISSION_GRANTED) {
            startCamera()
            startGps()
        } else {
            permissions.launch(needed)
        }
    }

    override fun onDestroy() {
        stopped = true
        ws?.close(1000, "bye")
        locationManager?.removeUpdates(locationListener)
        if (::analysisExecutor.isInitialized) analysisExecutor.shutdown()
        super.onDestroy()
    }

    // ---------------- camera ----------------
    private fun startCamera() {
        val future = ProcessCameraProvider.getInstance(this)
        future.addListener({
            val provider = future.get()
            val aspect = AspectRatioStrategy.RATIO_4_3_FALLBACK_AUTO_STRATEGY
            val preview = Preview.Builder()
                .setResolutionSelector(ResolutionSelector.Builder().setAspectRatioStrategy(aspect).build())
                .build()
                .also { it.setSurfaceProvider(previewView.surfaceProvider) }
            val analysis = ImageAnalysis.Builder()
                .setResolutionSelector(
                    ResolutionSelector.Builder()
                        .setAspectRatioStrategy(aspect)
                        .setResolutionStrategy(
                            ResolutionStrategy(Size(640, 480), ResolutionStrategy.FALLBACK_RULE_CLOSEST_HIGHER_THEN_LOWER)
                        )
                        .build()
                )
                .setBackpressureStrategy(ImageAnalysis.STRATEGY_KEEP_ONLY_LATEST)
                .setOutputImageFormat(ImageAnalysis.OUTPUT_IMAGE_FORMAT_RGBA_8888)
                .build()
            analysis.setAnalyzer(analysisExecutor) { image -> onFrame(image) }
            provider.unbindAll()
            provider.bindToLifecycle(this, CameraSelector.DEFAULT_BACK_CAMERA, preview, analysis)
        }, ContextCompat.getMainExecutor(this))
    }

    private fun onFrame(image: ImageProxy) {
        try {
            val now = SystemClock.elapsedRealtime()
            val socket = ws
            if (!wsOpen || socket == null) return
            if (now - lastSendMs < (1000.0 / sendFps).toLong()) return
            if (pending.size + unacked.get() >= maxInFlight) {
                // Lost answers (e.g. reconnect): do not stall forever.
                if (now - lastResultMs > 3000) {
                    pending.clear()
                    unacked.set(0)
                }
                return
            }
            val jpeg = encode(image)
            lastSendMs = now
            unacked.incrementAndGet()
            if (!socket.send(jpeg.toByteString())) unacked.decrementAndGet()
            maybeSendGps(socket, now)
        } finally {
            image.close()
        }
    }

    /** Upright (rotated) frame scaled to send_width, JPEG-encoded. */
    private fun encode(image: ImageProxy): ByteArray {
        val src = image.toBitmap()
        val rot = image.imageInfo.rotationDegrees
        val rw = if (rot % 180 == 0) src.width else src.height
        val scale = minOf(1f, sendWidth.toFloat() / rw)
        val m = Matrix().apply {
            postRotate(rot.toFloat())
            postScale(scale, scale)
        }
        val out = Bitmap.createBitmap(src, 0, 0, src.width, src.height, m, true)
        val bos = ByteArrayOutputStream(64 * 1024)
        out.compress(Bitmap.CompressFormat.JPEG, jpegQuality, bos)
        if (out !== src) out.recycle()
        src.recycle()
        return bos.toByteArray()
    }

    // ---------------- websocket ----------------
    private fun connect() {
        if (stopped) return
        val req = Request.Builder().url(cfg.wsUrl).build()
        ws = Net.client(cfg).newWebSocket(req, object : WebSocketListener() {
            override fun onOpen(webSocket: WebSocket, response: Response) {
                wsOpen = true
                pending.clear()
                unacked.set(0)
                lastResultMs = SystemClock.elapsedRealtime()
            }

            override fun onMessage(webSocket: WebSocket, text: String) {
                val m = try { JSONObject(text) } catch (_: Exception) { return }
                when (m.optString("type")) {
                    "ack" -> {
                        unacked.updateAndGet { maxOf(0, it - 1) }
                        pending.add(m.getInt("seq"))
                    }
                    "result" -> {
                        val seq = m.getInt("seq")
                        pending.headSet(seq, true).clear()
                        lastResultMs = SystemClock.elapsedRealtime()
                        main.post { showResult(m) }
                    }
                    "hello" -> main.post { m.optJSONObject("geometry")?.let { applyGeometry(it) } }
                }
            }

            override fun onClosing(webSocket: WebSocket, code: Int, reason: String) {
                webSocket.close(1000, null)
                onDisconnected(code)
            }

            override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
                onDisconnected(if (response?.code == 401 || response?.code == 403) 4401 else 0)
            }
        })
    }

    private fun onDisconnected(code: Int) {
        wsOpen = false
        ws = null
        val fatal = when (code) {
            4401 -> R.string.status_unauthorized
            4409 -> R.string.status_wrong_source
            4429 -> R.string.status_busy
            else -> null
        }
        main.post {
            status.text = getString(fatal ?: R.string.status_offline)
            status.setTextColor(getColor(R.color.critical))
        }
        if (fatal == null && !stopped) main.postDelayed({ connect() }, 2000)
    }

    private fun showResult(m: JSONObject) {
        status.text = getString(R.string.status_online, m.optDouble("fps", 0.0))
        status.setTextColor(getColor(R.color.good))
        m.optJSONObject("counters")?.let { c ->
            kpiNow.text = c.optInt("current_in_frame").toString()
            kpiUnique.text = c.optInt("unique_people").toString()
            kpiIn.text = c.optInt("ins").toString()
            kpiOut.text = c.optInt("outs").toString()
        }
        m.optJSONObject("geometry")?.let { if (!overlay.editingLine) applyGeometry(it) }
        val arr = m.optJSONArray("tracks") ?: JSONArray()
        val list = ArrayList<TrackBox>(arr.length())
        for (i in 0 until arr.length()) {
            val t = arr.getJSONObject(i)
            val b = t.getJSONArray("box")
            list.add(
                TrackBox(
                    id = t.getInt("id"),
                    box = floatArrayOf(b.getDouble(0).toFloat(), b.getDouble(1).toFloat(), b.getDouble(2).toFloat(), b.getDouble(3).toFloat()),
                    age = if (t.isNull("age")) null else t.getInt("age"),
                    group = if (t.isNull("group")) null else t.getString("group"),
                    confirmed = t.optBoolean("confirmed"),
                    counted = t.optBoolean("counted"),
                    gender = if (t.isNull("gender")) null else t.optString("gender"),
                )
            )
        }
        overlay.frameW = m.optInt("w")
        overlay.frameH = m.optInt("h")
        overlay.tracks = list
        overlay.invalidate()
    }

    private fun applyGeometry(g: JSONObject) {
        val pts = g.optJSONArray("points") ?: return
        overlay.geometryMode = g.optString("mode", "line")
        overlay.geometry = (0 until pts.length()).map { i ->
            val p = pts.getJSONArray(i)
            floatArrayOf(p.getDouble(0).toFloat(), p.getDouble(1).toFloat())
        }
        overlay.invalidate()
    }

    // ---------------- GPS (camera location) ----------------
    @SuppressLint("MissingPermission")
    private fun startGps() {
        val fine = ContextCompat.checkSelfPermission(this, Manifest.permission.ACCESS_FINE_LOCATION)
        val coarse = ContextCompat.checkSelfPermission(this, Manifest.permission.ACCESS_COARSE_LOCATION)
        if (fine != PackageManager.PERMISSION_GRANTED && coarse != PackageManager.PERMISSION_GRANTED) return
        val lm = getSystemService(LOCATION_SERVICE) as LocationManager
        locationManager = lm
        for (p in listOf(LocationManager.GPS_PROVIDER, LocationManager.NETWORK_PROVIDER)) {
            if (lm.isProviderEnabled(p)) {
                lm.requestLocationUpdates(p, gpsIntervalMs, 0f, locationListener, Looper.getMainLooper())
                lm.getLastKnownLocation(p)?.let { if (lastFix == null) lastFix = it }
            }
        }
    }

    private fun maybeSendGps(socket: WebSocket, now: Long) {
        val fix = lastFix ?: return
        if (now - lastGpsSentMs < gpsIntervalMs) return
        lastGpsSentMs = now
        socket.send(
            JSONObject()
                .put("type", "gps")
                .put("lat", fix.latitude)
                .put("lon", fix.longitude)
                .put("acc", fix.accuracy.toDouble())
                .toString()
        )
    }
}
