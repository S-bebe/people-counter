package uz.peoplecounter.app

import android.Manifest
import android.annotation.SuppressLint
import android.content.Intent
import android.content.pm.PackageManager
import android.location.Location
import android.location.LocationListener
import android.location.LocationManager
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import android.util.Log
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
import com.google.android.material.button.MaterialButton
import uz.peoplecounter.core.Engine
import uz.peoplecounter.core.FrameResult
import uz.peoplecounter.core.ModelBytes
import uz.peoplecounter.core.NPoint
import uz.peoplecounter.core.RgbImage
import java.util.concurrent.ExecutorService
import java.util.concurrent.Executors
import kotlin.math.min
import kotlin.math.roundToInt

/**
 * Counting screen: the whole pipeline runs on this phone (ONNX Runtime, CPU). Camera frames stay in memory;
 * only anonymous numbers go into the local database.
 */
class CameraActivity : AppCompatActivity() {

    private lateinit var previewView: PreviewView
    private lateinit var overlay: OverlayView
    private lateinit var status: TextView
    private lateinit var gpsText: TextView
    private lateinit var lineHint: TextView
    private lateinit var blackout: View
    private lateinit var kpiNow: TextView
    private lateinit var kpiUnique: TextView
    private lateinit var kpiIn: TextView
    private lateinit var kpiOut: TextView
    private lateinit var kpiGender: TextView

    private val main = Handler(Looper.getMainLooper())
    private lateinit var analysisExecutor: ExecutorService
    private val dbExecutor: ExecutorService = Executors.newSingleThreadExecutor()
    private lateinit var db: Db

    @Volatile private var engine: Engine? = null
    @Volatile private var sessionId = -1L
    @Volatile private var finished = false
    private var fpsCount = 0
    private var fpsT0 = SystemClock.elapsedRealtime()
    @Volatile private var fps = 0.0

    private var locationManager: LocationManager? = null
    @Volatile private var lastFix: Location? = null
    // All methods overridden explicitly: on Android 8-10 they are abstract in the framework interface.
    private val locationListener = object : LocationListener {
        override fun onLocationChanged(location: Location) {
            lastFix = location
            gpsText.text = getString(R.string.gps_acc, location.accuracy.roundToInt())
            val sid = sessionId
            if (sid > 0) dbExecutor.execute { db.setSessionLocation(sid, location.latitude, location.longitude) }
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
        setContentView(R.layout.activity_camera)
        window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        db = Db.get(this)
        previewView = findViewById(R.id.preview)
        overlay = findViewById(R.id.overlay)
        status = findViewById(R.id.status)
        gpsText = findViewById(R.id.gps)
        lineHint = findViewById(R.id.lineHint)
        blackout = findViewById(R.id.blackout)
        kpiNow = findViewById(R.id.kpiNow)
        kpiUnique = findViewById(R.id.kpiUnique)
        kpiIn = findViewById(R.id.kpiIn)
        kpiOut = findViewById(R.id.kpiOut)
        kpiGender = findViewById(R.id.kpiGender)
        previewView.scaleType = PreviewView.ScaleType.FIT_CENTER
        analysisExecutor = Executors.newSingleThreadExecutor()
        gpsText.text = getString(R.string.gps_off)
        status.text = getString(R.string.loading_models)

        val (a, b) = LinePrefs.load(this)
        overlay.geometry = listOf(floatArrayOf(a.x, a.y), floatArrayOf(b.x, b.y))

        findViewById<MaterialButton>(R.id.btnLine).setOnClickListener {
            overlay.editingLine = !overlay.editingLine
            lineHint.visibility = if (overlay.editingLine) View.VISIBLE else View.GONE
        }
        findViewById<MaterialButton>(R.id.btnSwap).setOnClickListener {
            val (p, q) = LinePrefs.load(this)
            applyLine(q, p) // reversed segment = "in" and "out" swap
            Toast.makeText(this, R.string.swapped, Toast.LENGTH_SHORT).show()
        }
        findViewById<MaterialButton>(R.id.btnDark).setOnClickListener { setBlackout(true) }
        blackout.setOnClickListener { setBlackout(false) }
        findViewById<MaterialButton>(R.id.btnStats).setOnClickListener {
            startActivity(Intent(this, StatsActivity::class.java))
        }
        overlay.onLinePicked = { pts ->
            lineHint.visibility = View.GONE
            applyLine(NPoint(pts[0][0], pts[0][1]), NPoint(pts[1][0], pts[1][1]))
        }

        // Models (~12 MB) load off the UI thread; frames are ignored until the engine is ready.
        analysisExecutor.execute {
            try {
                val models = ModelBytes(asset("yolo11n_416.onnx"), asset("yunet_dynamic.onnx"), asset("genderage.onnx"))
                val threads = min(4, Runtime.getRuntime().availableProcessors())
                val (la, lb) = LinePrefs.load(this)
                engine = Engine(models, threads = threads, line = la to lb)
                db.closeOpenSessions()
                sessionId = db.startSession(System.currentTimeMillis())
                main.post { status.text = getString(R.string.status_running, 0.0) }
            } catch (e: Throwable) {
                Log.e(TAG, "engine init failed", e)
                main.post { status.text = getString(R.string.model_error, e.message ?: e.javaClass.simpleName) }
            }
        }

        if (ContextCompat.checkSelfPermission(this, Manifest.permission.CAMERA) == PackageManager.PERMISSION_GRANTED) {
            startCamera()
            startGps()
        } else {
            permissions.launch(
                arrayOf(Manifest.permission.CAMERA, Manifest.permission.ACCESS_FINE_LOCATION, Manifest.permission.ACCESS_COARSE_LOCATION)
            )
        }
    }

    private fun asset(name: String): ByteArray = assets.open(name).use { it.readBytes() }

    private fun applyLine(a: NPoint, b: NPoint) {
        LinePrefs.save(this, a, b)
        overlay.geometry = listOf(floatArrayOf(a.x, a.y), floatArrayOf(b.x, b.y))
        overlay.invalidate()
        analysisExecutor.execute { engine?.setLine(a, b) }
    }

    private fun setBlackout(on: Boolean) {
        blackout.visibility = if (on) View.VISIBLE else View.GONE
        window.attributes = window.attributes.apply {
            screenBrightness = if (on) 0.01f else WindowManager.LayoutParams.BRIGHTNESS_OVERRIDE_NONE
        }
    }

    override fun onStop() {
        super.onStop()
        analysisExecutor.execute { flush(final = false) }
    }

    override fun onDestroy() {
        finished = true
        locationManager?.removeUpdates(locationListener)
        if (::analysisExecutor.isInitialized) {
            // Final save runs after any frame in progress; the DB thread is shut down only after it.
            analysisExecutor.execute {
                flush(final = true)
                val sid = sessionId
                if (sid > 0) dbExecutor.execute { db.endSession(sid, System.currentTimeMillis()) }
                dbExecutor.shutdown()
                engine?.close()
                engine = null
            }
            analysisExecutor.shutdown()
        } else {
            dbExecutor.shutdown()
        }
        super.onDestroy()
    }

    /** Runs on the analysis thread; the write itself goes to the DB thread. */
    private fun flush(final: Boolean) {
        val e = engine ?: return
        val sid = sessionId
        if (sid <= 0) return
        val (records, crossings) = e.drain(final)
        val fix = lastFix
        if (records.isNotEmpty() || crossings.isNotEmpty()) {
            dbExecutor.execute {
                try {
                    db.write(sid, records, crossings, fix?.latitude, fix?.longitude)
                } catch (t: Throwable) {
                    Log.e(TAG, "db write failed", t)
                }
            }
        }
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
                            ResolutionStrategy(Size(960, 720), ResolutionStrategy.FALLBACK_RULE_CLOSEST_HIGHER_THEN_LOWER)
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
            val e = engine ?: return
            if (finished) return
            val img = image.toUprightRgb()
            val res = e.process(img, System.currentTimeMillis() / 1000.0)
            flush(final = false)
            fpsCount++
            val now = SystemClock.elapsedRealtime()
            if (now - fpsT0 >= 2000) {
                fps = fpsCount * 1000.0 / (now - fpsT0)
                fpsCount = 0
                fpsT0 = now
            }
            main.post { show(res) }
        } catch (t: Throwable) {
            Log.e(TAG, "frame failed", t)
        } finally {
            image.close()
        }
    }

    private fun show(r: FrameResult) {
        if (finished) return
        status.text = getString(R.string.status_running, fps)
        val c = r.counters
        kpiNow.text = c.inFrame.toString()
        kpiUnique.text = c.unique.toString()
        kpiIn.text = c.ins.toString()
        kpiOut.text = c.outs.toString()
        kpiGender.text = getString(R.string.gender_pair, c.male, c.female)
        overlay.frameW = r.width
        overlay.frameH = r.height
        overlay.tracks = r.tracks.map {
            TrackBox(it.id, floatArrayOf(it.box.x1, it.box.y1, it.box.x2, it.box.y2), it.age, it.group, it.confirmed, it.counted, it.gender)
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
            try {
                if (lm.isProviderEnabled(p)) {
                    lm.requestLocationUpdates(p, 30_000L, 10f, locationListener, Looper.getMainLooper())
                    lm.getLastKnownLocation(p)?.let { if (lastFix == null) lastFix = it }
                }
            } catch (_: Exception) {
                // provider missing on this device
            }
        }
    }

    private companion object {
        const val TAG = "PeopleCounter"
    }
}

/** RGBA_8888 ImageProxy -> upright ARGB pixels (rotated by the sensor orientation). */
fun ImageProxy.toUprightRgb(): RgbImage {
    val w = width
    val h = height
    val rot = imageInfo.rotationDegrees
    val plane = planes[0]
    val buf = plane.buffer
    val rowStride = plane.rowStride
    val pixStride = plane.pixelStride
    val ow = if (rot % 180 == 0) w else h
    val oh = if (rot % 180 == 0) h else w
    val out = IntArray(ow * oh)
    val row = ByteArray(rowStride)
    for (y in 0 until h) {
        buf.position(y * rowStride)
        buf.get(row, 0, min(rowStride, buf.remaining()))
        for (x in 0 until w) {
            val i = x * pixStride
            val p = (0xFF shl 24) or ((row[i].toInt() and 0xFF) shl 16) or
                ((row[i + 1].toInt() and 0xFF) shl 8) or (row[i + 2].toInt() and 0xFF)
            val idx = when (rot) {
                90 -> x * ow + (h - 1 - y)
                180 -> (h - 1 - y) * ow + (w - 1 - x)
                270 -> (w - 1 - x) * ow + y
                else -> y * ow + x
            }
            out[idx] = p
        }
    }
    buf.rewind()
    return RgbImage(ow, oh, out)
}

/** Counting line, normalized, remembered between runs. Default: horizontal through the middle. */
object LinePrefs {
    fun load(ctx: android.content.Context): Pair<NPoint, NPoint> {
        val p = ctx.getSharedPreferences("line", android.content.Context.MODE_PRIVATE)
        return NPoint(p.getFloat("ax", 0f), p.getFloat("ay", 0.5f)) to NPoint(p.getFloat("bx", 1f), p.getFloat("by", 0.5f))
    }

    fun save(ctx: android.content.Context, a: NPoint, b: NPoint) {
        ctx.getSharedPreferences("line", android.content.Context.MODE_PRIVATE).edit()
            .putFloat("ax", a.x).putFloat("ay", a.y).putFloat("bx", b.x).putFloat("by", b.y).apply()
    }
}
