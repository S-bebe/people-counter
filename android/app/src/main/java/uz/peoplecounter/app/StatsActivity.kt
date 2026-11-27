package uz.peoplecounter.app

import android.content.Intent
import android.os.Bundle
import android.view.Gravity
import android.view.View
import android.widget.LinearLayout
import android.widget.TextView
import androidx.appcompat.app.AlertDialog
import androidx.appcompat.app.AppCompatActivity
import com.google.android.material.button.MaterialButton
import com.google.android.material.button.MaterialButtonToggleGroup
import uz.peoplecounter.core.Settings
import uz.peoplecounter.core.ageGroupLabels
import java.util.concurrent.Executors
import kotlin.math.roundToInt

/** Statistics from the phone's own database: totals, gender, age groups, hours; CSV export. */
class StatsActivity : AppCompatActivity() {

    private val io = Executors.newSingleThreadExecutor()
    private lateinit var kpis: TextView
    private lateinit var gender: TextView
    private lateinit var ages: LinearLayout
    private lateinit var hours: LinearLayout
    private var fromMs = 0L

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContentView(R.layout.activity_stats)
        kpis = findViewById(R.id.kpis)
        gender = findViewById(R.id.gender)
        ages = findViewById(R.id.ages)
        hours = findViewById(R.id.hours)
        val group = findViewById<MaterialButtonToggleGroup>(R.id.period)
        group.addOnButtonCheckedListener { _, id, checked ->
            if (!checked) return@addOnButtonCheckedListener
            fromMs = when (id) {
                R.id.pToday -> MainActivity.startOfToday()
                R.id.pWeek -> MainActivity.startOfToday() - 6 * 24 * 3600_000L
                else -> 0L
            }
            load()
        }
        group.check(R.id.pToday)
        findViewById<MaterialButton>(R.id.btnShare).setOnClickListener { share() }
        findViewById<MaterialButton>(R.id.btnClear).setOnClickListener {
            AlertDialog.Builder(this)
                .setMessage(R.string.clear_confirm)
                .setPositiveButton(R.string.clear) { _, _ -> io.execute { Db.get(this).clearAll(); runOnUiThread { load() } } }
                .setNegativeButton(android.R.string.cancel, null)
                .show()
        }
    }

    override fun onResume() {
        super.onResume()
        load()
    }

    override fun onDestroy() {
        io.shutdown()
        super.onDestroy()
    }

    private fun load() {
        val from = fromMs
        io.execute {
            val db = Db.get(this)
            val t = db.totals(from)
            val h = db.hourly(from)
            runOnUiThread { render(t, h) }
        }
    }

    private fun render(t: Db.Totals, h: List<Db.Hour>) {
        kpis.text = getString(
            R.string.stats_kpis, t.unique, t.ins, t.outs, t.confirmed,
            t.meanAge?.roundToInt()?.toString() ?: "—", t.sessions,
        )
        val g = t.male + t.female
        gender.text = if (g == 0) getString(R.string.gender_none) else getString(
            R.string.gender_line, t.male, (100.0 * t.male / g).roundToInt(), t.female, (100.0 * t.female / g).roundToInt(),
        )

        ages.removeAllViews()
        val labels = ageGroupLabels(Settings().ageGroups)
        val max = maxOf(1, labels.maxOf { t.ageGroups[it] ?: 0 })
        for (l in labels) ages.addView(barRow(l, t.ageGroups[l] ?: 0, max))

        hours.removeAllViews()
        hours.addView(hourRow(getString(R.string.h_hour), getString(R.string.h_unique), getString(R.string.h_in),
            getString(R.string.h_out), getString(R.string.h_mf), header = true))
        for (r in h.takeLast(48).reversed()) {
            hours.addView(hourRow(r.label.substring(5), "${r.unique}", "${r.ins}", "${r.outs}", "${r.male}/${r.female}"))
        }
        if (h.isEmpty()) hours.addView(text(getString(R.string.no_data), muted = true))
    }

    private fun barRow(label: String, n: Int, max: Int): View {
        val d = resources.displayMetrics.density
        val row = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            setPadding(0, (4 * d).toInt(), 0, (4 * d).toInt())
        }
        row.addView(text(label).apply { width = (64 * d).toInt() })
        val track = LinearLayout(this).apply { layoutParams = LinearLayout.LayoutParams(0, (18 * d).toInt(), 1f) }
        val bar = View(this).apply {
            setBackgroundColor(getColor(R.color.accent))
            layoutParams = LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.MATCH_PARENT, n.toFloat() / max)
        }
        val rest = View(this).apply {
            layoutParams = LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.MATCH_PARENT, 1f - n.toFloat() / max)
        }
        track.addView(bar)
        track.addView(rest)
        row.addView(track)
        row.addView(text("  $n").apply { width = (48 * d).toInt(); gravity = Gravity.END })
        return row
    }

    private fun hourRow(vararg cells: String, header: Boolean = false): View {
        val row = LinearLayout(this).apply { orientation = LinearLayout.HORIZONTAL }
        cells.forEachIndexed { i, c ->
            row.addView(text(c, muted = header).apply {
                layoutParams = LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, if (i == 0) 1.6f else 1f)
                gravity = if (i == 0) Gravity.START else Gravity.END
                setPadding(0, 6, 0, 6)
            })
        }
        return row
    }

    private fun text(s: String, muted: Boolean = false) = TextView(this).apply {
        text = s
        textSize = 14f
        setTextColor(getColor(if (muted) R.color.muted else R.color.ink))
    }

    private fun share() {
        val from = fromMs
        io.execute {
            val csv = Db.get(this).exportCsv(from)
            runOnUiThread {
                val send = Intent(Intent.ACTION_SEND).apply {
                    type = "text/plain"
                    putExtra(Intent.EXTRA_SUBJECT, "people_counter.csv")
                    putExtra(Intent.EXTRA_TEXT, csv)
                }
                startActivity(Intent.createChooser(send, getString(R.string.share)))
            }
        }
    }
}
