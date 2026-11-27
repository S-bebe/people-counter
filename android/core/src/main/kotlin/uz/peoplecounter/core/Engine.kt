package uz.peoplecounter.core

import ai.onnxruntime.OrtEnvironment

/** What the UI draws for one track. */
data class TrackView(
    val id: Int,
    val box: Box,
    val age: Int?,
    val group: String?,
    val confirmed: Boolean,
    val counted: Boolean,
    val gender: String?,
)

data class Counters(val inFrame: Int, val unique: Int, val ins: Int, val outs: Int, val male: Int, val female: Int)

class FrameResult(val width: Int, val height: Int, val tracks: List<TrackView>, val counters: Counters, val procMs: Long)

/** Anonymous per-track record for storage (one row per person per session). */
data class TrackRecord(
    val trackId: Int,
    val firstSeen: Double,
    val lastSeen: Double,
    val direction: String?,
    val age: Float?,
    val ageConfidence: Float?,
    val ageGroup: String?,
    val nAgeSamples: Int,
    val confirmed: Boolean,
    val gender: String?,
    val maleProb: Float?,
)

data class CrossingEvent(val trackId: Int, val ts: Double, val direction: String)

class ModelBytes(val detector: ByteArray, val face: ByteArray, val genderAge: ByteArray)

/**
 * Whole pipeline for one camera: detect -> track -> count -> face -> age/gender.
 * Not thread-safe: call [process] from one thread (the camera analyzer); [drain] may be called from it too.
 */
class Engine(models: ModelBytes, private val s: Settings = Settings(), threads: Int = 4, line: Pair<NPoint, NPoint>) :
    AutoCloseable {
    private val env = OrtEnvironment.getEnvironment()
    private val detector = PersonDetector(env, models.detector, threads, s)
    private val faces = FaceFinder(env, models.face, maxOf(1, threads / 2), s)
    private val genderAge = GenderAge(env, models.genderAge, maxOf(1, threads / 2), s)
    private val tracker = ByteTracker(s)
    private val registry = TrackRegistry(s)
    val counter = LineCounter(s, line.first, line.second)

    private var unique = 0
    private var ins = 0
    private var outs = 0
    private val genders = HashMap<Int, String>() // counted track -> confirmed gender
    private val pendingRecords = ArrayList<TrackRecord>()
    private val pendingCrossings = ArrayList<CrossingEvent>()
    private var lastFlushTs = Double.NEGATIVE_INFINITY

    fun process(img: RgbImage, ts: Double): FrameResult {
        val t0 = System.nanoTime()
        val dets = detector.detect(img)
        val people = tracker.update(dets, ts)
        val newly = registry.update(people, ts)
        unique += newly.size
        for (p in people) {
            val info = registry.visible().firstOrNull { it.trackId == p.id } ?: continue
            val dir = counter.update(p.id, p.box, ts, img.width, img.height) ?: continue
            if (!info.counted) continue // weak / short tracks never produce in/out events
            info.direction = dir
            info.dirty = true
            if (dir == "in") ins++ else outs++
            pendingCrossings += CrossingEvent(p.id, ts, dir)
        }
        estimateAges(img, ts)
        for (t in registry.expire(ts)) {
            counter.forget(t.trackId)
            if (t.counted) pendingRecords += record(t)
        }
        if (ts - lastFlushTs >= 2.0) {
            lastFlushTs = ts
            for (t in registry.all()) if (t.counted && t.dirty) {
                t.dirty = false
                pendingRecords += record(t)
            }
        }
        val views = registry.visible().map { t ->
            val e = t.age.estimate()
            TrackView(t.trackId, t.box, e?.age?.toInt(), e?.group, e?.confirmed == true, t.counted, e?.gender)
        }
        val male = genders.values.count { it == "M" }
        val ms = (System.nanoTime() - t0) / 1_000_000
        return FrameResult(
            img.width, img.height, views,
            Counters(views.size, unique, ins, outs, male, genders.size - male), ms,
        )
    }

    private fun estimateAges(img: RgbImage, ts: Double) {
        val cands = registry.visible()
            .filter { it.age.wantsMore && ts - it.lastAgeAttempt >= s.ageIntervalS }
            .sortedBy { it.age.n } // tracks with the fewest samples first
        for (t in cands.take(s.maxFacesPerFrame)) {
            t.lastAgeAttempt = ts
            val face = faces.find(img, t.box) ?: continue
            val pred = genderAge.predict(img, face) ?: continue
            if (!t.age.add(pred.age, pred.confidence, ts, pred.maleProb)) continue
            t.dirty = true
            val e = t.age.estimate()
            if (t.counted && e?.gender != null) genders[t.trackId] = e.gender
        }
    }

    private fun record(t: TrackInfo): TrackRecord {
        val e = t.age.estimate()
        if (t.counted && e?.gender != null) genders[t.trackId] = e.gender
        return TrackRecord(
            t.trackId, t.firstSeen, t.lastSeen, t.direction,
            e?.age, e?.confidence, if (e?.confirmed == true) e.group else null,
            t.age.n, e?.confirmed == true, e?.gender, e?.maleProb,
        )
    }

    /** Records and crossings to write since the last call (also flushes every live track). */
    fun drain(final: Boolean = false): Pair<List<TrackRecord>, List<CrossingEvent>> {
        if (final) for (t in registry.all()) if (t.counted) pendingRecords += record(t)
        val r = pendingRecords.toList()
        val c = pendingCrossings.toList()
        pendingRecords.clear()
        pendingCrossings.clear()
        return r to c
    }

    fun setLine(a: NPoint, b: NPoint) = counter.setLine(a, b)

    override fun close() {
        detector.close()
        faces.close()
        genderAge.close()
    }
}
