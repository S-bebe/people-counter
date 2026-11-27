package uz.peoplecounter.app

import android.content.Context
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.Paint
import android.graphics.RectF
import android.util.AttributeSet
import android.view.MotionEvent
import android.view.View
import kotlin.math.min

data class TrackBox(
    val id: Int,
    val box: FloatArray, // x1, y1, x2, y2 in frame pixels
    val age: Int?,
    val group: String?,
    val confirmed: Boolean,
    val counted: Boolean,
    val gender: String? = null, // "M" / "F"
)

/**
 * Draws tracks and the counting line over the camera preview. The preview uses FIT_CENTER and the
 * frames sent to the laptop have the same aspect ratio, so frame -> view mapping is a letterbox fit.
 */
class OverlayView @JvmOverloads constructor(ctx: Context, attrs: AttributeSet? = null) : View(ctx, attrs) {

    var frameW = 0
    var frameH = 0
    var tracks: List<TrackBox> = emptyList()
    var geometryMode: String = "line"
    var geometry: List<FloatArray> = emptyList() // normalized points

    var editingLine = false
        set(value) {
            field = value
            taps.clear()
            invalidate()
        }
    var onLinePicked: ((List<FloatArray>) -> Unit)? = null
    private val taps = mutableListOf<FloatArray>()

    private val density = resources.displayMetrics.density
    private val boxPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply { style = Paint.Style.STROKE; strokeWidth = 2.5f * density }
    private val linePaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        style = Paint.Style.STROKE; strokeWidth = 3f * density; color = Color.rgb(255, 212, 0)
    }
    private val dotPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply { color = Color.rgb(255, 212, 0) }
    private val labelBg = Paint().apply { color = Color.argb(180, 0, 0, 0) }
    private val textPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        textSize = 13f * density; isFakeBoldText = true
    }

    /** Displayed frame rectangle inside the view. */
    private fun frameRect(): RectF {
        val fw = if (frameW > 0) frameW.toFloat() else width.toFloat()
        val fh = if (frameH > 0) frameH.toFloat() else height.toFloat()
        val s = min(width / fw, height / fh)
        val w = fw * s
        val h = fh * s
        val x = (width - w) / 2
        val y = (height - h) / 2
        return RectF(x, y, x + w, y + h)
    }

    override fun onDraw(canvas: Canvas) {
        super.onDraw(canvas)
        val r = frameRect()
        val pts = if (editingLine) taps else geometry
        if (pts.isNotEmpty()) {
            for (i in 1 until pts.size) {
                canvas.drawLine(
                    r.left + pts[i - 1][0] * r.width(), r.top + pts[i - 1][1] * r.height(),
                    r.left + pts[i][0] * r.width(), r.top + pts[i][1] * r.height(), linePaint,
                )
            }
            if (geometryMode == "zone" && !editingLine && pts.size > 2) {
                val a = pts.last()
                val b = pts.first()
                canvas.drawLine(
                    r.left + a[0] * r.width(), r.top + a[1] * r.height(),
                    r.left + b[0] * r.width(), r.top + b[1] * r.height(), linePaint,
                )
            }
            pts.forEach { canvas.drawCircle(r.left + it[0] * r.width(), r.top + it[1] * r.height(), 5f * density, dotPaint) }
        }
        if (frameW <= 0 || frameH <= 0) return
        val sx = r.width() / frameW
        val sy = r.height() / frameH
        for (t in tracks) {
            val color = if (t.counted) Color.rgb(47, 212, 122) else Color.rgb(187, 187, 187)
            boxPaint.color = color
            val left = r.left + t.box[0] * sx
            val top = r.top + t.box[1] * sy
            canvas.drawRect(left, top, r.left + t.box[2] * sx, r.top + t.box[3] * sy, boxPaint)
            val label = when {
                t.age == null -> "#${t.id} yosh ?"
                t.confirmed -> "#${t.id} ~${t.age} (${t.group})" + when (t.gender) {
                    "M" -> " E"
                    "F" -> " A"
                    else -> ""
                }
                else -> "#${t.id} ~${t.age}?"
            }
            val tw = textPaint.measureText(label) + 8 * density
            val th = textPaint.textSize + 6 * density
            val ly = maxOf(0f, top - th)
            canvas.drawRect(left, ly, left + tw, ly + th, labelBg)
            textPaint.color = color
            canvas.drawText(label, left + 4 * density, ly + th - 5 * density, textPaint)
        }
    }

    override fun onTouchEvent(event: MotionEvent): Boolean {
        if (!editingLine) return false
        if (event.action != MotionEvent.ACTION_UP) return true
        val r = frameRect()
        val x = (event.x - r.left) / r.width()
        val y = (event.y - r.top) / r.height()
        if (x !in 0f..1f || y !in 0f..1f) return true
        taps.add(floatArrayOf(x, y))
        if (taps.size == 2) {
            val picked = taps.map { it.copyOf() }
            geometry = picked
            geometryMode = "line"
            editingLine = false
            onLinePicked?.invoke(picked)
        }
        invalidate()
        performClick()
        return true
    }

    override fun performClick(): Boolean {
        super.performClick()
        return true
    }
}
