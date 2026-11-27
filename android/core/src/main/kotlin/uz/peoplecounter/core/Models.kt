package uz.peoplecounter.core

import ai.onnxruntime.OnnxTensor
import ai.onnxruntime.OrtEnvironment
import ai.onnxruntime.OrtSession
import ai.onnxruntime.TensorInfo
import java.nio.FloatBuffer
import kotlin.math.abs
import kotlin.math.ceil
import kotlin.math.exp
import kotlin.math.max
import kotlin.math.min
import kotlin.math.sqrt

internal fun session(env: OrtEnvironment, model: ByteArray, threads: Int): OrtSession {
    val opts = OrtSession.SessionOptions().apply {
        setIntraOpNumThreads(threads)
        setOptimizationLevel(OrtSession.SessionOptions.OptLevel.ALL_OPT)
    }
    return env.createSession(model, opts)
}

/** Greedy NMS, highest score first. */
fun nms(dets: List<Detection>, iou: Float): List<Detection> {
    val sorted = dets.sortedByDescending { it.score }
    val keep = ArrayList<Detection>()
    for (d in sorted) if (keep.none { it.box.iou(d.box) > iou }) keep += d
    return keep
}

/** YOLO11n (COCO) person detector: letterbox -> [1, 84, N] -> person boxes -> NMS -> shape filters. */
class PersonDetector(private val env: OrtEnvironment, model: ByteArray, threads: Int, private val s: Settings) :
    AutoCloseable {
    private val sess = session(env, model, threads)
    private val input = sess.inputNames.first()
    val size: Int = ((sess.inputInfo[input]!!.info as TensorInfo).shape[2]).toInt()

    fun detect(img: RgbImage): List<Detection> {
        val lb = ImageOps.letterbox(img, size)
        val raw = OnnxTensor.createTensor(env, FloatBuffer.wrap(lb.data), longArrayOf(1, 3, size.toLong(), size.toLong()))
            .use { t ->
                sess.run(mapOf(input to t)).use { r ->
                    val o = r.get(0) as OnnxTensor
                    val n = (o.info as TensorInfo).shape[2].toInt()
                    val fb = o.floatBuffer
                    val arr = FloatArray(fb.remaining()).also { fb.get(it) }
                    arr to n
                }
            }
        val (out, n) = raw
        val score0 = 4 * n // channel 4 = class 0 (person)
        val dets = ArrayList<Detection>()
        for (i in 0 until n) {
            val sc = out[score0 + i]
            if (sc < s.detConf) continue
            val cx = out[i]
            val cy = out[n + i]
            val bw = out[2 * n + i]
            val bh = out[3 * n + i]
            val x1 = ((cx - bw / 2 - lb.left) / lb.scale).coerceIn(0f, img.width.toFloat())
            val y1 = ((cy - bh / 2 - lb.top) / lb.scale).coerceIn(0f, img.height.toFloat())
            val x2 = ((cx + bw / 2 - lb.left) / lb.scale).coerceIn(0f, img.width.toFloat())
            val y2 = ((cy + bh / 2 - lb.top) / lb.scale).coerceIn(0f, img.height.toFloat())
            dets += Detection(Box(x1, y1, x2, y2), sc)
        }
        return nms(dets, s.nmsIou).filter { d ->
            val ratio = d.box.h / max(d.box.w, 1f)
            d.box.h >= s.minBoxHeightPx && ratio >= s.minAspectRatio && ratio <= s.maxAspectRatio
        }
    }

    override fun close() = sess.close()
}

class Face(val box: Box, val landmarks: FloatArray, val score: Float, val quality: Float)

/** OpenCV YuNet (2023mar, made input-size dynamic) on the upper part of a person box; decoded like FaceDetectorYN. */
class FaceFinder(private val env: OrtEnvironment, model: ByteArray, threads: Int, private val s: Settings) :
    AutoCloseable {
    private val sess = session(env, model, threads)
    private val input = sess.inputNames.first()

    fun find(img: RgbImage, person: Box): Face? {
        val x1 = max(0f, person.x1)
        val y1 = max(0f, person.y1)
        val x2 = min(img.width.toFloat(), person.x2)
        val y2 = min(img.height.toFloat(), person.y2)
        if (y2 - y1 < s.minPersonHeightPx || x2 - x1 < s.minFaceSizePx) return null
        val sy2 = min(y2, y1 + max(s.minFaceSizePx, (y2 - y1) * s.searchTopFraction))
        val cw = x2 - x1
        val ch = sy2 - y1
        if (cw < s.minFaceSizePx || ch < s.minFaceSizePx) return null
        val scale = min(1f, s.faceInputMax / max(cw, ch))
        val w = (ceil(cw * scale / 32f) * 32).toInt()
        val h = (ceil(ch * scale / 32f) * 32).toInt()
        val data = ImageOps.cropScaled(img, x1, y1, cw, ch, scale, w, h, bgr = true)
        val best = OnnxTensor.createTensor(env, FloatBuffer.wrap(data), longArrayOf(1, 3, h.toLong(), w.toLong())).use { t ->
            sess.run(mapOf(input to t)).use { r -> decodeBest(r, w, h) }
        } ?: return null
        val (score, fb, lm) = best
        // back to frame pixels
        val box = Box(x1 + fb.x1 / scale, y1 + fb.y1 / scale, x1 + fb.x2 / scale, y1 + fb.y2 / scale)
        val lmFull = FloatArray(10) { i -> if (i % 2 == 0) x1 + lm[i] / scale else y1 + lm[i] / scale }
        val size = min(box.w, box.h)
        if (score < s.faceScoreThreshold || size < s.minFaceSizePx) return null
        val frontal = frontalFactor(lmFull)
        if (frontal < s.minFrontal) return null
        if (ImageOps.sharpness(img, box) < s.minSharpness) return null // motion blur: age unreliable
        val sizeFactor = min(1f, size / s.goodFaceSizePx)
        return Face(box, lmFull, score, score * sizeFactor * sqrt(frontal))
    }

    private fun decodeBest(r: OrtSession.Result, w: Int, h: Int): Triple<Float, Box, FloatArray>? {
        var best: Triple<Float, Box, FloatArray>? = null
        for (stride in intArrayOf(8, 16, 32)) {
            val cls = r.floats("cls_$stride")
            val obj = r.floats("obj_$stride")
            val bb = r.floats("bbox_$stride")
            val kp = r.floats("kps_$stride")
            val cols = w / stride
            val rows = h / stride
            for (idx in 0 until rows * cols) {
                val sc = sqrt(cls[idx].coerceIn(0f, 1f) * obj[idx].coerceIn(0f, 1f))
                if (sc < s.faceScoreThreshold || (best != null && sc <= best.first)) continue
                val row = idx / cols
                val col = idx % cols
                val cx = (col + bb[idx * 4]) * stride
                val cy = (row + bb[idx * 4 + 1]) * stride
                val bw = exp(bb[idx * 4 + 2]) * stride
                val bh = exp(bb[idx * 4 + 3]) * stride
                val lm = FloatArray(10) { i ->
                    if (i % 2 == 0) (kp[idx * 10 + i] + col) * stride else (kp[idx * 10 + i] + row) * stride
                }
                best = Triple(sc, Box(cx - bw / 2, cy - bh / 2, cx + bw / 2, cy + bh / 2), lm)
            }
        }
        return best
    }

    override fun close() = sess.close()

    companion object {
        /** 1.0 for a frontal face; drops as the nose moves towards one eye (head turned). */
        fun frontalFactor(lm: FloatArray): Float {
            val re = lm[0]
            val le = lm[2]
            val nose = lm[4]
            val d1 = abs(nose - re)
            val d2 = abs(le - nose)
            if (d1 + d2 <= 1e-6f) return 0f
            if (nose < min(re, le) || nose > max(re, le)) return 0f // strong profile
            return 1f - abs(d1 - d2) / (d1 + d2)
        }
    }
}

private fun OrtSession.Result.floats(name: String): FloatArray {
    val t = get(name).get() as OnnxTensor
    val fb = t.floatBuffer
    return FloatArray(fb.remaining()).also { fb.get(it) }
}

class GenderAgePrediction(val age: Float, val confidence: Float, val maleProb: Float?)

/** InsightFace genderage.onnx (96x96, raw RGB 0..255): outputs [female, male, age/100]. */
class GenderAge(private val env: OrtEnvironment, model: ByteArray, threads: Int, private val s: Settings) :
    AutoCloseable {
    private val sess = session(env, model, threads)
    private val input = sess.inputNames.first()
    private val size = 96

    fun predict(img: RgbImage, face: Face): GenderAgePrediction? {
        val b = face.box
        if (b.w <= 1 || b.h <= 1) return null
        // Same crop as the laptop: square 1.5x the face, centred, scaled to 96x96, black outside the frame.
        val scale = size / (max(b.w, b.h) * 1.5f)
        val x0 = b.cx - size / 2f / scale
        val y0 = b.cy - size / 2f / scale
        val n = if (s.flipTta) 2 else 1
        val plane = 3 * size * size
        val data = FloatArray(n * plane)
        val big = Float.MAX_VALUE
        ImageOps.cropScaled(img, x0, y0, big, big, scale, size, size, bgr = false, dst = data)
        if (n == 2) {
            // mirrored face as the second batch item (test-time augmentation)
            ImageOps.cropScaled(img, x0, y0, big, big, scale, size, size, bgr = false, flip = true, dst = data, dstOffset = plane)
        }
        val out = OnnxTensor.createTensor(env, FloatBuffer.wrap(data), longArrayOf(n.toLong(), 3, size.toLong(), size.toLong()))
            .use { t ->
                sess.run(mapOf(input to t)).use { r ->
                    val fb = (r.get(0) as OnnxTensor).floatBuffer
                    FloatArray(fb.remaining()).also { fb.get(it) }
                }
            }
        val rows = out.size / 3
        if (rows < 1) return null
        var age = 0f
        val g = FloatArray(rows * 2)
        for (i in 0 until rows) {
            age += out[i * 3 + 2]
            g[i * 2] = out[i * 3]
            g[i * 2 + 1] = out[i * 3 + 1]
        }
        age = age / rows * 100f
        if (age < 0f || age > 110f) return null
        return GenderAgePrediction(age, face.quality, if (s.genderEnabled) maleProbability(g) else null)
    }

    override fun close() = sess.close()

    companion object {
        /** Mean P(male) over rows of [female, male]; softmax first if the outputs are raw logits. */
        fun maleProbability(g: FloatArray): Float {
            val rows = g.size / 2
            val isProb = (0 until rows).all { i ->
                val a = g[2 * i]
                val b = g[2 * i + 1]
                a in 0f..1f && b in 0f..1f && abs(a + b - 1f) <= 1e-3f
            }
            var sum = 0.0
            for (i in 0 until rows) {
                val a = g[2 * i]
                val b = g[2 * i + 1]
                sum += if (isProb) b.toDouble() else {
                    val m = max(a, b)
                    val ea = exp((a - m).toDouble())
                    val eb = exp((b - m).toDouble())
                    eb / (ea + eb)
                }
            }
            return (sum / rows).toFloat()
        }
    }
}
