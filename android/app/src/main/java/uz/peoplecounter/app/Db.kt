package uz.peoplecounter.app

import android.content.ContentValues
import android.content.Context
import android.database.sqlite.SQLiteDatabase
import android.database.sqlite.SQLiteOpenHelper
import uz.peoplecounter.core.CrossingEvent
import uz.peoplecounter.core.TrackRecord
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

/**
 * On-phone SQLite. Only anonymous numbers: per-session track ids, times, age/gender estimates, direction and
 * the camera's location. No images, no faces, no identity. Nothing leaves the phone (no INTERNET permission).
 */
class Db private constructor(ctx: Context) : SQLiteOpenHelper(ctx, "people_counter.db", null, 1) {

    override fun onCreate(db: SQLiteDatabase) {
        db.execSQL(
            """CREATE TABLE sessions(id INTEGER PRIMARY KEY, started_at INTEGER NOT NULL, ended_at INTEGER,
               lat REAL, lon REAL)"""
        )
        db.execSQL(
            """CREATE TABLE track_events(id INTEGER PRIMARY KEY, session_id INTEGER NOT NULL, track_id INTEGER NOT NULL,
               first_seen INTEGER NOT NULL, last_seen INTEGER NOT NULL, direction TEXT, age REAL, age_confidence REAL,
               age_group TEXT, n_age_samples INTEGER NOT NULL DEFAULT 0, confirmed INTEGER NOT NULL DEFAULT 0,
               gender TEXT, male_prob REAL, lat REAL, lon REAL, UNIQUE(session_id, track_id))"""
        )
        db.execSQL("CREATE INDEX ix_events_first_seen ON track_events(first_seen)")
        db.execSQL(
            """CREATE TABLE crossings(id INTEGER PRIMARY KEY, session_id INTEGER NOT NULL, track_id INTEGER NOT NULL,
               ts INTEGER NOT NULL, direction TEXT NOT NULL)"""
        )
        db.execSQL("CREATE INDEX ix_crossings_ts ON crossings(ts)")
    }

    override fun onUpgrade(db: SQLiteDatabase, oldVersion: Int, newVersion: Int) {}

    override fun onConfigure(db: SQLiteDatabase) {
        db.enableWriteAheadLogging()
    }

    fun startSession(nowMs: Long): Long = writableDatabase.insert(
        "sessions", null, ContentValues().apply { put("started_at", nowMs) }
    )

    fun endSession(id: Long, nowMs: Long) {
        writableDatabase.update("sessions", ContentValues().apply { put("ended_at", nowMs) }, "id=?", arrayOf("$id"))
    }

    fun setSessionLocation(id: Long, lat: Double, lon: Double) {
        writableDatabase.update(
            "sessions", ContentValues().apply { put("lat", lat); put("lon", lon) }, "id=? AND lat IS NULL", arrayOf("$id")
        )
    }

    /** Sessions left open by a crash / dead battery: close them at their last activity. */
    fun closeOpenSessions() {
        writableDatabase.execSQL(
            """UPDATE sessions SET ended_at = COALESCE(
                 (SELECT MAX(last_seen) FROM track_events WHERE session_id = sessions.id), started_at)
               WHERE ended_at IS NULL"""
        )
    }

    fun write(session: Long, records: List<TrackRecord>, crossings: List<CrossingEvent>, lat: Double?, lon: Double?) {
        if (records.isEmpty() && crossings.isEmpty()) return
        val db = writableDatabase
        db.beginTransaction()
        try {
            for (r in records) {
                val v = ContentValues().apply {
                    put("last_seen", (r.lastSeen * 1000).toLong())
                    put("age", r.age?.toDouble())
                    put("age_confidence", r.ageConfidence?.toDouble())
                    put("age_group", r.ageGroup)
                    put("n_age_samples", r.nAgeSamples)
                    put("confirmed", if (r.confirmed) 1 else 0)
                    put("gender", r.gender)
                    put("male_prob", r.maleProb?.toDouble())
                    if (r.direction != null) put("direction", r.direction)
                }
                val n = db.update("track_events", v, "session_id=? AND track_id=?", arrayOf("$session", "${r.trackId}"))
                if (n == 0) {
                    v.put("session_id", session)
                    v.put("track_id", r.trackId)
                    v.put("first_seen", (r.firstSeen * 1000).toLong())
                    v.put("lat", lat)
                    v.put("lon", lon)
                    db.insert("track_events", null, v)
                }
            }
            for (c in crossings) {
                db.insert("crossings", null, ContentValues().apply {
                    put("session_id", session)
                    put("track_id", c.trackId)
                    put("ts", (c.ts * 1000).toLong())
                    put("direction", c.direction)
                })
            }
            db.setTransactionSuccessful()
        } finally {
            db.endTransaction()
        }
    }

    class Totals(
        val unique: Int, val ins: Int, val outs: Int, val confirmed: Int, val meanAge: Double?,
        val male: Int, val female: Int, val ageGroups: Map<String, Int>, val sessions: Int,
    )

    class Hour(val label: String, var unique: Int = 0, var ins: Int = 0, var outs: Int = 0, var male: Int = 0, var female: Int = 0)

    fun totals(fromMs: Long): Totals {
        val db = readableDatabase
        val a = arrayOf("$fromMs")
        fun int(sql: String) = db.rawQuery(sql, a).use { if (it.moveToFirst()) it.getInt(0) else 0 }
        val unique = int("SELECT COUNT(*) FROM track_events WHERE first_seen >= ?")
        val ins = int("SELECT COUNT(*) FROM crossings WHERE ts >= ? AND direction='in'")
        val outs = int("SELECT COUNT(*) FROM crossings WHERE ts >= ? AND direction='out'")
        val male = int("SELECT COUNT(*) FROM track_events WHERE first_seen >= ? AND gender='M'")
        val female = int("SELECT COUNT(*) FROM track_events WHERE first_seen >= ? AND gender='F'")
        val sessions = int("SELECT COUNT(*) FROM sessions WHERE started_at >= ?")
        var confirmed = 0
        var mean: Double? = null
        db.rawQuery("SELECT COUNT(*), AVG(age) FROM track_events WHERE first_seen >= ? AND confirmed=1", a).use {
            if (it.moveToFirst()) {
                confirmed = it.getInt(0)
                mean = if (it.isNull(1)) null else it.getDouble(1)
            }
        }
        val groups = LinkedHashMap<String, Int>()
        db.rawQuery(
            "SELECT age_group, COUNT(*) FROM track_events WHERE first_seen >= ? AND confirmed=1 AND age_group IS NOT NULL GROUP BY age_group",
            a,
        ).use { while (it.moveToNext()) groups[it.getString(0)] = it.getInt(1) }
        return Totals(unique, ins, outs, confirmed, mean, male, female, groups, sessions)
    }

    fun hourly(fromMs: Long): List<Hour> {
        val db = readableDatabase
        val a = arrayOf("$fromMs")
        val hours = sortedMapOf<String, Hour>()
        fun hourOf(col: String) = "strftime('%Y-%m-%d %H:00', $col / 1000, 'unixepoch', 'localtime')"
        db.rawQuery(
            "SELECT ${hourOf("first_seen")} hr, COUNT(*), SUM(gender='M'), SUM(gender='F') FROM track_events " +
                "WHERE first_seen >= ? GROUP BY hr",
            a,
        ).use {
            while (it.moveToNext()) hours.getOrPut(it.getString(0)) { Hour(it.getString(0)) }.apply {
                unique = it.getInt(1); male = it.getInt(2); female = it.getInt(3)
            }
        }
        db.rawQuery(
            "SELECT ${hourOf("ts")} hr, SUM(direction='in'), SUM(direction='out') FROM crossings WHERE ts >= ? GROUP BY hr",
            a,
        ).use {
            while (it.moveToNext()) hours.getOrPut(it.getString(0)) { Hour(it.getString(0)) }.apply {
                ins = it.getInt(1); outs = it.getInt(2)
            }
        }
        return hours.values.toList()
    }

    /** All rows as CSV (for sharing to the laptop / Telegram). */
    fun exportCsv(fromMs: Long): String {
        val fmt = SimpleDateFormat("yyyy-MM-dd HH:mm:ss", Locale.US)
        val sb = StringBuilder("session,track,first_seen,last_seen,direction,age,age_group,confirmed,gender,male_prob,lat,lon\n")
        readableDatabase.rawQuery(
            "SELECT session_id, track_id, first_seen, last_seen, direction, age, age_group, confirmed, gender, male_prob, lat, lon " +
                "FROM track_events WHERE first_seen >= ? ORDER BY first_seen",
            arrayOf("$fromMs"),
        ).use { c ->
            while (c.moveToNext()) {
                fun s(i: Int) = if (c.isNull(i)) "" else c.getString(i)
                sb.append(c.getLong(0)).append(',').append(c.getInt(1)).append(',')
                    .append(fmt.format(Date(c.getLong(2)))).append(',').append(fmt.format(Date(c.getLong(3)))).append(',')
                    .append(s(4)).append(',').append(if (c.isNull(5)) "" else "%.1f".format(Locale.US, c.getDouble(5))).append(',')
                    .append(s(6)).append(',').append(c.getInt(7)).append(',').append(s(8)).append(',')
                    .append(if (c.isNull(9)) "" else "%.2f".format(Locale.US, c.getDouble(9))).append(',')
                    .append(s(10)).append(',').append(s(11)).append('\n')
            }
        }
        return sb.toString()
    }

    fun clearAll() {
        val db = writableDatabase
        db.delete("crossings", null, null)
        db.delete("track_events", null, null)
        db.delete("sessions", null, null)
    }

    companion object {
        @Volatile private var inst: Db? = null
        fun get(ctx: Context): Db = inst ?: synchronized(this) { inst ?: Db(ctx.applicationContext).also { inst = it } }
    }
}
