package uz.peoplecounter.core

import kotlin.math.floor
import kotlin.math.min
import kotlin.math.roundToInt

/** Pixel operations on RgbImage (bilinear, like cv2.resize INTER_LINEAR / warpAffine). */
object ImageOps {

    class Letterbox(val data: FloatArray, val scale: Float, val left: Int, val top: Int)

    /** YOLO input: RGB, /255, NCHW, padded with 114 to a size x size square (Ultralytics letterbox). */
    fun letterbox(img: RgbImage, size: Int): Letterbox {
        val r = min(size.toFloat() / img.height, size.toFloat() / img.width)
        val nw = (img.width * r).roundToInt()
        val nh = (img.height * r).roundToInt()
        val left = (size - nw) / 2
        val top = (size - nh) / 2
        val plane = size * size
        val out = FloatArray(3 * plane) { 114f / 255f }
        val sx = img.width.toFloat() / nw
        val sy = img.height.toFloat() / nh
        for (y in 0 until nh) {
            val fy = (y + 0.5f) * sy - 0.5f
            for (x in 0 until nw) {
                val fx = (x + 0.5f) * sx - 0.5f
                val p = sample(img, fx, fy)
                val o = (y + top) * size + (x + left)
                out[o] = ((p shr 16) and 0xFF) / 255f
                out[plane + o] = ((p shr 8) and 0xFF) / 255f
                out[2 * plane + o] = (p and 0xFF) / 255f
            }
        }
        return Letterbox(out, r, left, top)
    }

    /**
     * Samples the source rectangle starting at (x0, y0) with `scale` output pixels per source pixel into a
     * W x H NCHW float tensor (0..255). Pixels outside the image or beyond (srcW, srcH) are 0.
     * bgr = channel order; flip = mirror horizontally (for test-time augmentation).
     */
    fun cropScaled(
        img: RgbImage, x0: Float, y0: Float, srcW: Float, srcH: Float, scale: Float,
        outW: Int, outH: Int, bgr: Boolean, flip: Boolean = false,
        dst: FloatArray = FloatArray(3 * outW * outH), dstOffset: Int = 0,
    ): FloatArray {
        val plane = outW * outH
        for (v in 0 until outH) {
            val sy = (v + 0.5f) / scale - 0.5f
            for (u in 0 until outW) {
                val o = dstOffset + v * outW + u
                val su = if (flip) outW - 1 - u else u
                val sx = (su + 0.5f) / scale - 0.5f
                if (sx > srcW - 0.5f || sy > srcH - 0.5f) {
                    dst[o] = 0f; dst[plane + o] = 0f; dst[2 * plane + o] = 0f
                    continue
                }
                val p = sample(img, x0 + sx, y0 + sy, border = true)
                val r = ((p shr 16) and 0xFF).toFloat()
                val g = ((p shr 8) and 0xFF).toFloat()
                val b = (p and 0xFF).toFloat()
                dst[o] = if (bgr) b else r
                dst[plane + o] = g
                dst[2 * plane + o] = if (bgr) r else b
            }
        }
        return dst
    }

    /** Variance of the 3x3 Laplacian on a 64x64 area-resized grayscale crop (= the laptop's focus measure). */
    fun sharpness(img: RgbImage, box: Box): Float {
        val x1 = box.x1.coerceIn(0f, img.width.toFloat())
        val y1 = box.y1.coerceIn(0f, img.height.toFloat())
        val x2 = box.x2.coerceIn(0f, img.width.toFloat())
        val y2 = box.y2.coerceIn(0f, img.height.toFloat())
        if (x2 - x1 < 2 || y2 - y1 < 2) return 0f
        val n = 64
        val g = FloatArray(n * n)
        val cw = (x2 - x1) / n
        val ch = (y2 - y1) / n
        for (j in 0 until n) {
            val ya = (y1 + j * ch).toInt()
            val yb = maxOf(ya + 1, (y1 + (j + 1) * ch).toInt()).coerceAtMost(img.height)
            for (i in 0 until n) {
                val xa = (x1 + i * cw).toInt()
                val xb = maxOf(xa + 1, (x1 + (i + 1) * cw).toInt()).coerceAtMost(img.width)
                var sum = 0f
                var cnt = 0
                for (y in ya until yb) for (x in xa until xb) {
                    val p = img.pixels[y * img.width + x]
                    sum += 0.299f * ((p shr 16) and 0xFF) + 0.587f * ((p shr 8) and 0xFF) + 0.114f * (p and 0xFF)
                    cnt++
                }
                g[j * n + i] = if (cnt > 0) (sum / cnt).roundToInt().toFloat() else 0f
            }
        }
        // cv2.Laplacian ksize=1 with BORDER_REFLECT_101
        var mean = 0.0
        var sq = 0.0
        fun at(x: Int, y: Int): Float {
            val xx = if (x < 0) -x else if (x >= n) 2 * n - 2 - x else x
            val yy = if (y < 0) -y else if (y >= n) 2 * n - 2 - y else y
            return g[yy * n + xx]
        }
        for (y in 0 until n) for (x in 0 until n) {
            val l = (at(x - 1, y) + at(x + 1, y) + at(x, y - 1) + at(x, y + 1) - 4 * at(x, y)).toDouble()
            mean += l
            sq += l * l
        }
        val cnt = (n * n).toDouble()
        mean /= cnt
        return (sq / cnt - mean * mean).toFloat()
    }

    /** Bilinear sample; out-of-image reads clamp to the edge, or are 0 (black) when border = true. */
    private fun sample(img: RgbImage, fx: Float, fy: Float, border: Boolean = false): Int {
        val x0 = floor(fx).toInt()
        val y0 = floor(fy).toInt()
        val ax = fx - x0
        val ay = fy - y0
        val p00 = px(img, x0, y0, border)
        val p10 = px(img, x0 + 1, y0, border)
        val p01 = px(img, x0, y0 + 1, border)
        val p11 = px(img, x0 + 1, y0 + 1, border)
        var out = 0
        for (sh in intArrayOf(16, 8, 0)) {
            val c00 = (p00 shr sh) and 0xFF
            val c10 = (p10 shr sh) and 0xFF
            val c01 = (p01 shr sh) and 0xFF
            val c11 = (p11 shr sh) and 0xFF
            val top = c00 + (c10 - c00) * ax
            val bot = c01 + (c11 - c01) * ax
            val v = (top + (bot - top) * ay).roundToInt().coerceIn(0, 255)
            out = out or (v shl sh)
        }
        return out
    }

    private fun px(img: RgbImage, x: Int, y: Int, border: Boolean): Int {
        if (x < 0 || y < 0 || x >= img.width || y >= img.height) {
            if (border) return 0
            return img.pixels[y.coerceIn(0, img.height - 1) * img.width + x.coerceIn(0, img.width - 1)]
        }
        return img.pixels[y * img.width + x]
    }
}
