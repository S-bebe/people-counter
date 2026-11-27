package uz.peoplecounter.core

import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertNull
import kotlin.test.assertTrue

class CoreTest {
    private val s = Settings()

    @Test
    fun weightedMedianLikeLaptop() {
        assertEquals(20f, weightedMedian(listOf(10f, 20f, 30f), listOf(1f, 1f, 1f)))
        assertEquals(15f, weightedMedian(listOf(10f, 20f), listOf(1f, 1f)))
        assertEquals(30f, weightedMedian(listOf(10f, 20f, 30f), listOf(1f, 1f, 5f)))
    }

    @Test
    fun ageGroups() {
        assertEquals(listOf("0-12", "13-17", "18-29", "30-44", "45-59", "60+"), ageGroupLabels(s.ageGroups))
        assertEquals("0-12", ageGroupFor(12.9f, s.ageGroups))
        assertEquals("13-17", ageGroupFor(13f, s.ageGroups))
        assertEquals("60+", ageGroupFor(91f, s.ageGroups))
    }

    @Test
    fun lineCrossingInOutAndBounce() {
        val c = LineCounter(s.copy(anchorBottom = false), NPoint(0f, 0.5f), NPoint(1f, 0.5f))
        fun at(y: Float) = Box(90f, y - 20f, 110f, y + 20f)
        assertNull(c.update(1, at(30f), 0.0, 200, 200))
        assertEquals("in", c.update(1, at(170f), 0.5, 200, 200)) // top -> bottom = in
        assertNull(c.update(1, at(30f), 0.8, 200, 200)) // bounce inside the cooldown is ignored
        assertNull(c.update(1, at(170f), 1.0, 200, 200))
        assertEquals("out", c.update(1, at(30f), 3.0, 200, 200))
        assertNull(c.update(2, at(101f), 0.0, 200, 200)) // jitter on the line: hysteresis
        assertEquals(1, c.ins)
        assertEquals(1, c.outs)
    }

    @Test
    fun genderVoteNeedsConfirmationAndMargin() {
        val a = TrackAgeAggregator(s.copy(ageMinConfidence = 0f, ageConfirmK = 3))
        a.add(30f, 1f, 0.0, 0.9f)
        a.add(31f, 1f, 1.0, 0.8f)
        assertNull(a.estimate()!!.gender)
        a.add(32f, 0.2f, 2.0, 0.0f)
        val e = a.estimate()!!
        assertEquals((0.9f + 0.8f) / 2.2f, e.maleProb!!, 1e-4f)
        assertEquals("M", e.gender)

        val unsure = TrackAgeAggregator(s.copy(ageMinConfidence = 0f, ageConfirmK = 2))
        unsure.add(30f, 1f, 0.0, 0.55f)
        unsure.add(30f, 1f, 1.0, 0.5f)
        assertNull(unsure.estimate()!!.gender)
    }

    @Test
    fun maleProbabilityProbsAndLogits() {
        assertEquals(0.7f, GenderAge.maleProbability(floatArrayOf(0.2f, 0.8f, 0.4f, 0.6f)), 1e-5f)
        assertEquals((1 / (1 + kotlin.math.exp(-2.0))).toFloat(), GenderAge.maleProbability(floatArrayOf(0f, 2f)), 1e-5f)
    }

    @Test
    fun frontalFactor() {
        assertEquals(1f, FaceFinder.frontalFactor(floatArrayOf(10f, 0f, 30f, 0f, 20f, 10f, 0f, 0f, 0f, 0f)), 1e-5f)
        assertEquals(0f, FaceFinder.frontalFactor(floatArrayOf(10f, 0f, 30f, 0f, 35f, 10f, 0f, 0f, 0f, 0f)))
    }

    @Test
    fun trackerKeepsIdForAWalkingPersonAndThroughAShortGap() {
        val t = ByteTracker(s)
        val ids = HashSet<Int>()
        var ts = 0.0
        for (i in 0 until 40) {
            ts = i * 0.1
            if (i in 20..24) { // occluded for 0.5 s
                t.update(emptyList(), ts)
                continue
            }
            val x = 50f + i * 6f
            val out = t.update(listOf(Detection(Box(x, 100f, x + 60f, 260f), 0.9f)), ts)
            out.forEach { ids += it.id }
        }
        assertEquals(1, ids.size, "one person must keep one id, got $ids")
    }

    @Test
    fun trackerSeparatesTwoPeopleAndIgnoresWeakNewDetections() {
        val t = ByteTracker(s)
        val ids = HashSet<Int>()
        for (i in 0 until 20) {
            val out = t.update(
                listOf(
                    Detection(Box(10f + i, 50f, 70f + i, 210f), 0.9f),
                    Detection(Box(300f - i, 60f, 360f - i, 220f), 0.85f),
                    Detection(Box(500f, 300f, 540f, 380f), 0.4f), // never strong enough to start a track
                ),
                i * 0.1,
            )
            out.forEach { ids += it.id }
        }
        assertEquals(2, ids.size)
    }

    @Test
    fun registryCountsOnlyAfterEnoughConfidentHits() {
        val r = TrackRegistry(s)
        var counted = 0
        for (i in 0 until 10) {
            counted += r.update(listOf(ByteTracker.Output(1, Box(0f, 0f, 10f, 30f), 0.9f)), i * 0.1).size
            counted += r.update(listOf(ByteTracker.Output(2, Box(50f, 0f, 60f, 30f), 0.4f)), i * 0.1).size
        }
        assertEquals(1, counted)
        assertTrue(r.expire(100.0).size == 2)
    }

    @Test
    fun letterboxShapeAndPadding() {
        val img = RgbImage(4, 2, IntArray(8) { 0xFF0000FF.toInt() }) // blue
        val lb = ImageOps.letterbox(img, 8)
        assertEquals(3 * 64, lb.data.size)
        assertEquals(2, lb.top) // 8x4 content centred vertically
        val plane = 64
        val inside = 3 * 8 + 3
        assertEquals(0f, lb.data[inside], 1e-6f) // R
        assertEquals(1f, lb.data[2 * plane + inside], 1e-6f) // B
        assertEquals(114f / 255f, lb.data[0], 1e-6f) // padding
    }
}
