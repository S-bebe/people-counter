package uz.peoplecounter.core

/** All tunables in one place. Defaults mirror config.yaml of the laptop version. */
data class Settings(
    // detection (YOLO11n, COCO class 0 = person)
    val detConf: Float = 0.3f,
    val nmsIou: Float = 0.5f,
    val minBoxHeightPx: Float = 40f,
    val minAspectRatio: Float = 0.9f, // height / width; wide boxes (cars) are dropped
    val maxAspectRatio: Float = 5.0f,

    // tracker (ByteTrack)
    val trackHighThresh: Float = 0.5f,
    val trackLowThresh: Float = 0.1f,
    val newTrackThresh: Float = 0.65f,
    val lostTimeoutS: Double = 3.0, // a lost track is kept this long (time based: phone FPS varies)
    val matchThresh: Float = 0.8f,
    val fuseScore: Boolean = true,
    val minHitsToCount: Int = 5,
    val minMeanConfToCount: Float = 0.55f,
    val removeAfterS: Double = 4.0, // > lostTimeoutS, so a re-found track is never a new person

    // counting line
    val anchorBottom: Boolean = true,
    val inNegToPos: Boolean = true, // for a left-to-right line: moving down = "in"
    val hysteresisPx: Float = 8f,
    val cooldownS: Double = 1.0,

    // face (YuNet) inside the upper part of the person box
    val searchTopFraction: Float = 0.45f,
    val minPersonHeightPx: Float = 100f,
    val faceScoreThreshold: Float = 0.75f,
    val minFaceSizePx: Float = 24f,
    val goodFaceSizePx: Float = 64f,
    val minFrontal: Float = 0.2f,
    val minSharpness: Float = 10f,
    val faceInputMax: Int = 192, // the face search crop is scaled to at most this size (multiple of 32)

    // age / gender (InsightFace genderage)
    val ageMinConfidence: Float = 0.25f,
    val ageConfirmK: Int = 5,
    val ageMaxSamples: Int = 15,
    val ageIntervalS: Double = 0.3,
    val maxFacesPerFrame: Int = 1,
    val flipTta: Boolean = true,
    val ageGroups: List<Int> = listOf(0, 13, 18, 30, 45, 60),
    val genderEnabled: Boolean = true,
    val genderMinMargin: Float = 0.2f,
)

fun ageGroupLabels(bounds: List<Int>): List<String> = bounds.indices.map { i ->
    if (i + 1 < bounds.size) "${bounds[i]}-${bounds[i + 1] - 1}" else "${bounds[i]}+"
}

fun ageGroupFor(age: Float, bounds: List<Int>): String {
    val labels = ageGroupLabels(bounds)
    for (i in bounds.indices.reversed()) if (age >= bounds[i]) return labels[i]
    return labels[0]
}
