package uz.peoplecounter.app

import android.content.Intent
import android.os.Bundle
import android.view.View
import android.widget.TextView
import android.widget.Toast
import androidx.appcompat.app.AppCompatActivity
import androidx.lifecycle.lifecycleScope
import com.google.android.material.button.MaterialButton
import com.journeyapps.barcodescanner.ScanContract
import com.journeyapps.barcodescanner.ScanOptions
import kotlinx.coroutines.launch

/** Connection screen: scan the invite QR on the laptop once, then open the camera. */
class MainActivity : AppCompatActivity() {

    private lateinit var status: TextView
    private lateinit var btnScan: MaterialButton
    private lateinit var btnCamera: MaterialButton
    private lateinit var btnStats: MaterialButton
    private lateinit var btnForget: MaterialButton

    private val scanner = registerForActivityResult(ScanContract()) { result ->
        result.contents?.let { onScanned(it) }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContentView(R.layout.activity_main)
        status = findViewById(R.id.status)
        btnScan = findViewById(R.id.btnScan)
        btnCamera = findViewById(R.id.btnCamera)
        btnStats = findViewById(R.id.btnStats)
        btnForget = findViewById(R.id.btnForget)

        btnScan.setOnClickListener {
            scanner.launch(
                ScanOptions()
                    .setDesiredBarcodeFormats(ScanOptions.QR_CODE)
                    .setPrompt(getString(R.string.scan_prompt))
                    .setBeepEnabled(false)
                    .setOrientationLocked(false)
            )
        }
        btnCamera.setOnClickListener { startActivity(Intent(this, CameraActivity::class.java)) }
        btnStats.setOnClickListener { startActivity(Intent(this, WebActivity::class.java)) }
        btnForget.setOnClickListener {
            Prefs.clear(this)
            refresh()
        }
        refresh()
    }

    private fun refresh() {
        val cfg = Prefs.load(this)
        val connected = cfg != null
        status.text = if (cfg != null) getString(R.string.connected_to, "${cfg.host}:${cfg.port}") else ""
        btnCamera.visibility = if (connected) View.VISIBLE else View.GONE
        btnStats.visibility = if (connected) View.VISIBLE else View.GONE
        btnForget.visibility = if (connected) View.VISIBLE else View.GONE
    }

    private fun onScanned(text: String) {
        val inv = ServerConfig.parseInvite(text)
        if (inv == null) {
            toast(getString(R.string.bad_qr))
            return
        }
        if (inv.fp == null) {
            toast(getString(R.string.old_qr))
            return
        }
        status.text = getString(R.string.connecting)
        btnScan.isEnabled = false
        lifecycleScope.launch {
            try {
                val pem = Net.fetchVerifiedCa(inv)
                val cfg = ServerConfig(inv.host, inv.port, inv.caPort, inv.token, inv.fp, pem)
                Net.getJson(cfg, "/client-config") // checks HTTPS + token end to end
                Prefs.save(this@MainActivity, cfg)
                refresh()
                startActivity(Intent(this@MainActivity, WebActivity::class.java))
            } catch (e: CaMismatchException) {
                status.text = getString(R.string.ca_mismatch)
            } catch (e: Exception) {
                status.text = getString(R.string.net_error, e.message ?: e.javaClass.simpleName)
            } finally {
                btnScan.isEnabled = true
            }
        }
    }

    private fun toast(msg: String) = Toast.makeText(this, msg, Toast.LENGTH_LONG).show()
}
