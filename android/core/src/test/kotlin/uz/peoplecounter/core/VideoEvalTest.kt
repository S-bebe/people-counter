package uz.peoplecounter.core

import org.junit.Assume.assumeTrue
import java.io.File
import javax.imageio.ImageIO
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertTrue

/**
 * The phone pipeline on real video (Intel sample videos, CC BY 4.0), with the same manual annotation as the
 * laptop version (the eval folder, *.gt.json files). CI extracts the frames with ffmpeg and sets EVAL_FRAMES_DIR.
 */
class VideoEvalTest {
    private val assets = File(System.getProperty("assets.dir") ?: "../app/src/main/assets")
    private val framesRoot = System.getenv("EVAL_FRAMES_DIR")?.let { File(it) }

    private fun models() = ModelBytes(
        File(assets, "yolo11n_416.onnx").readBytes(),
        File(assets, "yunet_dynamic.onnx").readBytes(),
        File(assets, "genderage.onnx").readBytes(),
    )

    private class Run(val unique: Int, val ins: Int, val outs: Int, val records: List<TrackRecord>, val msPerFrame: Double)

    private fun run(name: String, fps: Double, step: Int, line: Pair<NPoint, NPoint>): Run {
        val dir = File(framesRoot, name)
        val files = dir.listFiles { f -> f.name.endsWith(".jpg") }!!.sortedBy { it.name }
        val records = LinkedHashMap<Int, TrackRecord>()
        var last: FrameResult? = null
        var totalMs = 0L
        var n = 0
        Engine(models(), Settings(anchorBottom = false), threads = 4, line = line).use { e ->
            for ((i, f) in files.withIndex()) {
                if (i % step != 0) continue
                val bi = ImageIO.read(f)
                val px = bi.getRGB(0, 0, bi.width, bi.height, null, 0, bi.width)
                last = e.process(RgbImage(bi.width, bi.height, px), i / fps)
                totalMs += last!!.procMs
                n++
                e.drain().first.forEach { records[it.trackId] = it }
            }
            e.drain(final = true).first.forEach { records[it.trackId] = it }
        }
        val c = last!!.counters
        val r = Run(c.unique, c.ins, c.outs, records.values.toList(), totalMs.toDouble() / n)
        println("== $name step=$step: unique=${r.unique} in=${r.ins} out=${r.outs} ms/frame=${"%.1f".format(r.msPerFrame)}")
        r.records.sortedBy { it.trackId }.forEach {
            println("   #${it.trackId} dir=${it.direction} age=${it.age?.let { a -> "%.1f".format(a) }} group=${it.ageGroup} " +
                "n=${it.nAgeSamples} confirmed=${it.confirmed} gender=${it.gender} pMale=${it.maleProb?.let { p -> "%.2f".format(p) }}")
        }
        return r
    }

    @Test
    fun oneByOneCountsSixPeopleLeaving() {
        assumeTrue("EVAL_FRAMES_DIR not set", framesRoot?.isDirectory == true)
        val line = NPoint(0.8f, 0f) to NPoint(0.8f, 1f)
        val r = run("one-by-one", fps = 10.0, step = 1, line = line)
        assertEquals(6, r.unique, "unique people")
        assertEquals(6, r.outs, "people leaving through the line")
        assertEquals(0, r.ins)
        // Slower phone: every 2nd frame (5 FPS) must still give the same counts.
        val slow = run("one-by-one", fps = 10.0, step = 2, line = line)
        assertEquals(6, slow.unique, "unique people at 5 FPS")
        assertEquals(6, slow.outs, "outs at 5 FPS")
    }

    @Test
    fun faceVideoCountsSevenAndEstimatesAgeAndGender() {
        assumeTrue("EVAL_FRAMES_DIR not set", framesRoot?.isDirectory == true)
        val r = run("face-demographics", fps = 12.0, step = 1, line = NPoint(0f, 0.5f) to NPoint(1f, 0.5f))
        assertEquals(7, r.unique, "unique people")
        val confirmed = r.records.count { it.confirmed }
        assertTrue(confirmed >= 5, "age confirmed for $confirmed of 7 (laptop: 7)")
        val withGender = r.records.count { it.gender != null }
        assertTrue(withGender >= 4, "gender for $withGender of 7 (laptop: 6)")
    }
}
