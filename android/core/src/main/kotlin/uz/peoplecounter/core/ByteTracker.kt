package uz.peoplecounter.core

/**
 * ByteTrack (Zhang et al. 2022), following the Ultralytics implementation:
 *  1. high-score detections are matched to tracked + lost tracks (IoU fused with score);
 *  2. low-score detections continue the remaining tracked ones (keeps people through blur / occlusion);
 *  3. unconfirmed (one-frame) tracks get one more chance with the leftover high detections;
 *  4. new tracks start only from detections with score >= newTrackThresh.
 * Motion: Kalman filter on (cx, cy, aspect, h) with constant velocity. Its matrices are block-diagonal,
 * so each coordinate is an independent 2-state (position, velocity) filter — the same maths as the
 * 8-dimensional filter, without the matrix code. Assignment is greedy by cost, enough for small crowds.
 */
class ByteTracker(private val s: Settings) {

    enum class State { New, Tracked, Lost, Removed }

    class Track internal constructor(det: Detection, val id: Int, startFrame: Int, ts: Double) {
        internal val kf = Kalman(det.box)
        var score: Float = det.score
            internal set
        var state = State.New
            internal set
        var activated = false
            internal set
        internal val startFrame = startFrame
        internal var frame = startFrame
        internal var lastTs = ts
        val box: Box get() = kf.box()
    }

    data class Output(val id: Int, val box: Box, val score: Float)

    private var frameId = 0
    private var nextId = 1
    private val tracked = mutableListOf<Track>()
    private val lost = mutableListOf<Track>()

    fun update(dets: List<Detection>, ts: Double): List<Output> {
        frameId++
        val high = dets.filter { it.score >= s.trackHighThresh }
        val low = dets.filter { it.score > s.trackLowThresh && it.score < s.trackHighThresh }

        val activatedNow = mutableListOf<Track>()
        val refound = mutableListOf<Track>()
        val lostNow = mutableListOf<Track>()
        val removed = mutableListOf<Track>()

        val unconfirmed = tracked.filter { !it.activated }
        val confirmed = tracked.filter { it.activated }
        val pool = (confirmed + lost).distinct()
        for (t in pool) t.kf.predict(t.state != State.Tracked)

        // 1) high detections vs tracked + lost
        val (m1, uTrack1, uDet1) = associate(pool, high, s.matchThresh, s.fuseScore)
        for ((ti, di) in m1) {
            val t = pool[ti]
            val d = high[di]
            if (t.state == State.Tracked) {
                t.update(d, frameId, ts)
                activatedNow += t
            } else {
                t.update(d, frameId, ts)
                refound += t
            }
        }

        // 2) low detections vs remaining *tracked* tracks
        val rTracked = uTrack1.map { pool[it] }.filter { it.state == State.Tracked }
        val (m2, uTrack2, _) = associate(rTracked, low, 0.5f, fuse = false)
        for ((ti, di) in m2) {
            rTracked[ti].update(low[di], frameId, ts)
            activatedNow += rTracked[ti]
        }
        for (ti in uTrack2) {
            val t = rTracked[ti]
            if (t.state != State.Lost) {
                t.state = State.Lost
                lostNow += t
            }
        }

        // 3) unconfirmed tracks vs leftover high detections
        val leftHigh = uDet1.map { high[it] }
        val (m3, uUnconf, uDet3) = associate(unconfirmed, leftHigh, 0.7f, s.fuseScore)
        for ((ti, di) in m3) {
            unconfirmed[ti].update(leftHigh[di], frameId, ts)
            activatedNow += unconfirmed[ti]
        }
        for (ti in uUnconf) {
            unconfirmed[ti].state = State.Removed
            removed += unconfirmed[ti]
        }

        // 4) new tracks
        for (di in uDet3) {
            val d = leftHigh[di]
            if (d.score < s.newTrackThresh) continue
            val t = Track(d, nextId++, frameId, ts)
            t.state = State.Tracked
            t.activated = frameId == 1 // like ByteTrack: confirmed only after a second match
            activatedNow += t
        }

        // lost too long -> removed
        for (t in lost) {
            if (ts - t.lastTs > s.lostTimeoutS) {
                t.state = State.Removed
                removed += t
            }
        }

        // bookkeeping (same order as the reference implementation)
        val newTracked = (tracked.filter { it.state == State.Tracked } + activatedNow + refound)
            .distinct().toMutableList()
        val newLost = (lost + lostNow).filter { it.state == State.Lost && it !in newTracked }.distinct()
            .filter { it !in removed }.toMutableList()
        removeDuplicates(newTracked, newLost)
        tracked.clear()
        tracked += newTracked
        lost.clear()
        lost += newLost

        return tracked.filter { it.activated && it.state == State.Tracked }.map { Output(it.id, it.box, it.score) }
    }

    private fun Track.update(d: Detection, frame: Int, ts: Double) {
        kf.update(d.box)
        score = d.score
        state = State.Tracked
        activated = true
        this.frame = frame
        lastTs = ts
    }

    /** Tracked and lost tracks that overlap > 0.85 IoU: keep the one that has existed longer. */
    private fun removeDuplicates(a: MutableList<Track>, b: MutableList<Track>) {
        val dropA = HashSet<Track>()
        val dropB = HashSet<Track>()
        for (ta in a) for (tb in b) {
            if (1f - ta.box.iou(tb.box) < 0.15f) {
                val ageA = ta.frame - ta.startFrame
                val ageB = tb.frame - tb.startFrame
                if (ageA > ageB) dropB += tb else dropA += ta
            }
        }
        a.removeAll(dropA)
        b.removeAll(dropB)
    }

    private data class Assoc(val matches: List<Pair<Int, Int>>, val uTracks: List<Int>, val uDets: List<Int>)

    private fun associate(tracks: List<Track>, dets: List<Detection>, thresh: Float, fuse: Boolean): Assoc {
        if (tracks.isEmpty() || dets.isEmpty()) return Assoc(emptyList(), tracks.indices.toList(), dets.indices.toList())
        val pairs = ArrayList<Triple<Float, Int, Int>>()
        for (i in tracks.indices) {
            val tb = tracks[i].box
            for (j in dets.indices) {
                val iou = tb.iou(dets[j].box)
                if (iou <= 0f) continue
                val cost = 1f - if (fuse) iou * dets[j].score else iou
                if (cost < thresh) pairs += Triple(cost, i, j)
            }
        }
        pairs.sortBy { it.first }
        val usedT = BooleanArray(tracks.size)
        val usedD = BooleanArray(dets.size)
        val matches = ArrayList<Pair<Int, Int>>()
        for ((_, i, j) in pairs) {
            if (usedT[i] || usedD[j]) continue
            usedT[i] = true
            usedD[j] = true
            matches += i to j
        }
        return Assoc(matches, tracks.indices.filter { !usedT[it] }, dets.indices.filter { !usedD[it] })
    }
}

/** Constant-velocity Kalman filter on (cx, cy, aspect = w/h, h); noise scaled by height as in ByteTrack. */
internal class Kalman(b: Box) {
    private val pos = FloatArray(4)
    private val vel = FloatArray(4)
    private val pa = FloatArray(4) // var(pos)
    private val pb = FloatArray(4) // cov(pos, vel)
    private val pc = FloatArray(4) // var(vel)

    init {
        val z = measure(b)
        val h = z[3]
        val sp = floatArrayOf(2 * WP * h, 2 * WP * h, 1e-2f, 2 * WP * h)
        val sv = floatArrayOf(10 * WV * h, 10 * WV * h, 1e-5f, 10 * WV * h)
        for (i in 0 until 4) {
            pos[i] = z[i]
            pa[i] = sp[i] * sp[i]
            pc[i] = sv[i] * sv[i]
        }
    }

    fun predict(notTracked: Boolean) {
        if (notTracked) vel[3] = 0f
        val h = pos[3]
        val qp = floatArrayOf(WP * h, WP * h, 1e-2f, WP * h)
        val qv = floatArrayOf(WV * h, WV * h, 1e-5f, WV * h)
        for (i in 0 until 4) {
            pos[i] += vel[i]
            val a = pa[i] + 2 * pb[i] + pc[i] + qp[i] * qp[i]
            val b = pb[i] + pc[i]
            pa[i] = a
            pb[i] = b
            pc[i] += qv[i] * qv[i]
        }
    }

    fun update(b: Box) {
        val z = measure(b)
        val h = pos[3]
        val r = floatArrayOf(WP * h, WP * h, 1e-1f, WP * h)
        for (i in 0 until 4) {
            val sVar = pa[i] + r[i] * r[i]
            val k1 = pa[i] / sVar
            val k2 = pb[i] / sVar
            val innov = z[i] - pos[i]
            pos[i] += k1 * innov
            vel[i] += k2 * innov
            val a = (1 - k1) * pa[i]
            val bb = (1 - k1) * pb[i]
            val c = pc[i] - k2 * pb[i]
            pa[i] = a
            pb[i] = bb
            pc[i] = c
        }
    }

    fun box(): Box {
        val h = pos[3]
        val w = pos[2] * h
        return Box(pos[0] - w / 2, pos[1] - h / 2, pos[0] + w / 2, pos[1] + h / 2)
    }

    private fun measure(b: Box) = floatArrayOf(b.cx, b.cy, b.w / maxOf(b.h, 1e-3f), b.h)

    private companion object {
        const val WP = 1f / 20f
        const val WV = 1f / 160f
    }
}
