package uz.peoplecounter.core

import kotlin.math.abs
import kotlin.math.hypot

/**
 * Counts crossings of the segment A-B (normalized coordinates). Side of point P = sign((B-A) x (P-A)).
 * A crossing is counted when the stable side flips (|distance| > hysteresis), the point projects onto the
 * segment and the track's cooldown has passed. Per-track state, so a re-acquired track id is not counted
 * twice for the same pass.
 */
class LineCounter(private val s: Settings, a: NPoint, b: NPoint) {

    private class St(var side: Int = 0, var lastCrossTs: Double = Double.NEGATIVE_INFINITY)

    var a: NPoint = a
        private set
    var b: NPoint = b
        private set
    private val states = HashMap<Int, St>()
    var ins = 0
        private set
    var outs = 0
        private set

    @Synchronized
    fun setLine(a: NPoint, b: NPoint) {
        this.a = a
        this.b = b
        states.clear() // sides relative to the old line are meaningless
    }

    /** @return "in", "out" or null. */
    @Synchronized
    fun update(trackId: Int, box: Box, ts: Double, w: Int, h: Int): String? {
        val px = box.cx
        val py = if (s.anchorBottom) box.y2 else box.cy
        val ax = a.x * w
        val ay = a.y * h
        val dx = b.x * w - ax
        val dy = b.y * h - ay
        val len = hypot(dx, dy).takeIf { it > 0f } ?: 1f
        val dist = (dx * (py - ay) - dy * (px - ax)) / len
        val t = ((px - ax) * dx + (py - ay) * dy) / (len * len)
        val st = states.getOrPut(trackId) { St() }
        if (abs(dist) <= s.hysteresisPx) return null
        val side = if (dist > 0) 1 else -1
        if (st.side == 0) {
            st.side = side
            return null
        }
        if (side == st.side) return null
        // bounce right after a counted crossing: keep that side, so the next real pass is not doubled
        if (ts - st.lastCrossTs < s.cooldownS) return null
        val prev = st.side
        st.side = side
        if (t < 0f || t > 1f) return null // passed beside the segment
        st.lastCrossTs = ts
        val negToPos = prev < 0 && side > 0
        val isIn = if (s.inNegToPos) negToPos else !negToPos
        if (isIn) ins++ else outs++
        return if (isIn) "in" else "out"
    }

    @Synchronized
    fun forget(trackId: Int) {
        states.remove(trackId)
    }
}
