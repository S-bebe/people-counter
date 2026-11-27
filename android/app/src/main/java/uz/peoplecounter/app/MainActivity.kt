package uz.peoplecounter.app

import android.content.Intent
import android.os.Bundle
import android.widget.TextView
import androidx.appcompat.app.AppCompatActivity
import com.google.android.material.button.MaterialButton
import java.util.Calendar
import java.util.concurrent.Executors

/** Home: start counting, open statistics. Everything runs on this phone. */
class MainActivity : AppCompatActivity() {

    private val io = Executors.newSingleThreadExecutor()
    private lateinit var today: TextView

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContentView(R.layout.activity_main)
        today = findViewById(R.id.today)
        findViewById<MaterialButton>(R.id.btnStart).setOnClickListener {
            startActivity(Intent(this, CameraActivity::class.java))
        }
        findViewById<MaterialButton>(R.id.btnStats).setOnClickListener {
            startActivity(Intent(this, StatsActivity::class.java))
        }
    }

    override fun onResume() {
        super.onResume()
        io.execute {
            val t = Db.get(this).totals(startOfToday())
            runOnUiThread { today.text = getString(R.string.today_summary, t.unique, t.ins, t.outs, t.male, t.female) }
        }
    }

    override fun onDestroy() {
        io.shutdown()
        super.onDestroy()
    }

    companion object {
        fun startOfToday(): Long = Calendar.getInstance().apply {
            set(Calendar.HOUR_OF_DAY, 0); set(Calendar.MINUTE, 0); set(Calendar.SECOND, 0); set(Calendar.MILLISECOND, 0)
        }.timeInMillis
    }
}
