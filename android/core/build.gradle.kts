// Pure Kotlin/JVM engine: detection, tracking, counting, age/gender. No Android classes, so the whole
// pipeline is tested on the JVM in CI (on real video frames) before it goes into the APK.
plugins {
    id("org.jetbrains.kotlin.jvm")
}

kotlin {
    jvmToolchain(17)
}

val ort = "1.20.0"

dependencies {
    // Same ai.onnxruntime API as onnxruntime-android, which the app module ships at runtime.
    compileOnly("com.microsoft.onnxruntime:onnxruntime:$ort")
    testImplementation("com.microsoft.onnxruntime:onnxruntime:$ort")
    testImplementation("junit:junit:4.13.2")
    testImplementation("org.jetbrains.kotlin:kotlin-test-junit:2.0.21")
}

tasks.test {
    useJUnit()
    maxHeapSize = "2g"
    testLogging {
        events("passed", "failed", "skipped")
        showStandardStreams = true
        exceptionFormat = org.gradle.api.tasks.testing.logging.TestExceptionFormat.FULL
    }
    // Frames of the evaluation videos, extracted by CI (see .github/workflows/android.yml).
    System.getenv("EVAL_FRAMES_DIR")?.let { environment("EVAL_FRAMES_DIR", it) }
    systemProperty("assets.dir", rootProject.file("app/src/main/assets").absolutePath)
}
