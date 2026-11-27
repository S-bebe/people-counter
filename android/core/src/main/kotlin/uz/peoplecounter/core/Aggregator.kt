package uz.peoplecounter.core

import kotlin.math.abs

fun weightedMedian(values: List<Float>, weights: List<Float>): Float {
    require(values.isNotEmpty() && values.size == weights.size)
    val pairs = values.zip(weights).sortedBy { it.first }
    val total = pairs.sumOf { it.second.toDouble() }
    require(total > 0) { "weights must sum to a positive number" }
    val half = total / 2
    var acc = 0.0
    for ((i, p) in pairs.withIndex()) {
        acc += p.second
        if (acc > half) return p.first
        if (acc == half) return if (i + 1 < pairs.size) (p.first + pairs[i + 1].first) / 2 else p.first
    }
    return pairs.last().first
}

data class AgeEstimate(
    val age: Float,
    val confidence: Float,
    val nSamples: Int,
    val confirmed: Boolean,
    val group: String,
    val maleProb: Float?, // confidence-weighted mean P(male)
    val gender: String?, // "M" / "F" only when confirmed and the model is sure enough
)

/** Per-track estimates; age = confidence-weighted median, gender = weighted mean P(male) with a margin. */
class TrackAgeAggregator(private val s: Settings) {
    private val ages = ArrayList<Float>()
    private val confs = ArrayList<Float>()
    private val male = ArrayList<Pair<Float, Float>>()
    var lastTs = Double.NEGATIVE_INFINITY
        private set

    val n: Int get() = ages.size
    val wantsMore: Boolean get() = n < s.ageMaxSamples
    val confirmed: Boolean get() = n >= s.ageConfirmK

    fun add(age: Float, confidence: Float, ts: Double, maleProb: Float?): Boolean {
        if (confidence < s.ageMinConfidence || !wantsMore) return false
        ages += age
        confs += confidence
        if (maleProb != null) male += maleProb.coerceIn(0f, 1f) to confidence
        lastTs = ts
        return true
    }

    fun estimate(): AgeEstimate? {
        if (ages.isEmpty()) return null
        val age = weightedMedian(ages, confs)
        val conf = confs.sum() / confs.size
        var maleProb: Float? = null
        var gender: String? = null
        val wsum = male.sumOf { it.second.toDouble() }
        if (wsum > 0) {
            val p = (male.sumOf { (it.first * it.second).toDouble() } / wsum).toFloat()
            maleProb = p
            if (s.genderEnabled && confirmed && abs(2 * p - 1) >= s.genderMinMargin) gender = if (p > 0.5f) "M" else "F"
        }
        return AgeEstimate(age, conf, n, confirmed, ageGroupFor(age, s.ageGroups), maleProb, gender)
    }
}

class TrackInfo(
    val trackId: Int,
    val firstSeen: Double,
    var lastSeen: Double,
    var box: Box,
    val age: TrackAgeAggregator,
) {
    var hits = 0
    var confSum = 0f
    var counted = false
    var direction: String? = null
    var dirty = true
    var visible = true
    var lastAgeAttempt = Double.NEGATIVE_INFINITY
}

/**
 * A track becomes a unique person after `minHitsToCount` detections with mean confidence
 * >= `minMeanConfToCount` — short-lived or consistently weak tracks (shadows, clutter) are not counted.
 */
class TrackRegistry(private val s: Settings) {
    private val tracks = LinkedHashMap<Int, TrackInfo>()

    /** @return tracks that just became counted. */
    fun update(people: List<ByteTracker.Output>, ts: Double): List<TrackInfo> {
        val newly = ArrayList<TrackInfo>()
        val seen = HashSet<Int>()
        for (p in people) {
            seen += p.id
            val t = tracks.getOrPut(p.id) { TrackInfo(p.id, ts, ts, p.box, TrackAgeAggregator(s)) }
            t.lastSeen = ts
            t.box = p.box
            t.visible = true
            t.dirty = true
            t.hits++
            t.confSum += p.score
            if (!t.counted && t.hits >= s.minHitsToCount && t.confSum / t.hits >= s.minMeanConfToCount) {
                t.counted = true
                newly += t
            }
        }
        for ((id, t) in tracks) if (id !in seen) t.visible = false
        return newly
    }

    fun expire(ts: Double): List<TrackInfo> {
        val gone = tracks.values.filter { ts - it.lastSeen > s.removeAfterS }
        gone.forEach { tracks.remove(it.trackId) }
        return gone
    }

    fun visible(): List<TrackInfo> = tracks.values.filter { it.visible }

    fun all(): List<TrackInfo> = tracks.values.toList()
}
