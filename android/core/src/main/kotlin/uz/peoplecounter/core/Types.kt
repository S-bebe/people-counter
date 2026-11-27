package uz.peoplecounter.core

import kotlin.math.max
import kotlin.math.min

/** Axis-aligned box in frame pixels. */
data class Box(val x1: Float, val y1: Float, val x2: Float, val y2: Float) {
    val w: Float get() = x2 - x1
    val h: Float get() = y2 - y1
    val cx: Float get() = (x1 + x2) / 2
    val cy: Float get() = (y1 + y2) / 2

    fun iou(o: Box): Float {
        val iw = min(x2, o.x2) - max(x1, o.x1)
        val ih = min(y2, o.y2) - max(y1, o.y1)
        if (iw <= 0f || ih <= 0f) return 0f
        val inter = iw * ih
        val union = w * h + o.w * o.h - inter
        return if (union <= 0f) 0f else inter / union
    }
}

data class Detection(val box: Box, val score: Float)

/** ARGB_8888 pixels, row-major — the layout of android.graphics.Bitmap.getPixels / BufferedImage.getRGB. */
class RgbImage(val width: Int, val height: Int, val pixels: IntArray) {
    init {
        require(pixels.size >= width * height) { "pixels too short" }
    }
}

/** Point in normalized frame coordinates (0..1). */
data class NPoint(val x: Float, val y: Float)
