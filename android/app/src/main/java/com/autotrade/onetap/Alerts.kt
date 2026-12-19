package com.autotrade.onetap

import android.Manifest
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Build
import android.os.VibrationEffect
import android.os.Vibrator
import android.os.VibratorManager
import androidx.core.app.NotificationCompat
import androidx.core.app.NotificationManagerCompat
import androidx.core.content.ContextCompat

/** Phone alerts for server events: stop-loss, target, loss warnings, kill switch, fills. */
class Alerts(private val ctx: Context) {
    private val seen = LinkedHashSet<String>()
    private var primed = false
    private var nextId = 1

    init {
        val nm = ctx.getSystemService(NotificationManager::class.java)
        nm.createNotificationChannel(
            NotificationChannel(CHANNEL, "Trading alerts", NotificationManager.IMPORTANCE_HIGH).apply {
                description = "Stop-loss, target, loss limit and kill switch"
                enableVibration(true)
            }
        )
    }

    /** Call with each new state. Alerts only on events not seen before. */
    fun onEvents(events: List<Event>) {
        val fresh = events.filter { it.key !in seen }.reversed() // server sends newest first
        fresh.forEach { seen += it.key }
        while (seen.size > 500) seen.remove(seen.first())
        if (!primed) { primed = true; return } // don't alert on history when the app opens
        for (e in fresh) {
            when (e.level) {
                "danger" -> { vibrate(longArrayOf(0, 400, 150, 400, 150, 400)); notify("LOSS LIMIT", e.msg) }
                "warn" -> { vibrate(longArrayOf(0, 250, 120, 250)); notify("Alert", e.msg) }
                "info" -> { vibrate(longArrayOf(0, 120)); notify("Info", e.msg) }
                "fill" -> vibrate(longArrayOf(0, 60))
                "refused" -> vibrate(longArrayOf(0, 60, 80, 60))
            }
        }
    }

    fun vibrate(pattern: LongArray) {
        val v: Vibrator = if (Build.VERSION.SDK_INT >= 31)
            ctx.getSystemService(VibratorManager::class.java).defaultVibrator
        else @Suppress("DEPRECATION") ctx.getSystemService(Vibrator::class.java)
        v.vibrate(VibrationEffect.createWaveform(pattern, -1))
    }

    private fun notify(title: String, text: String) {
        if (Build.VERSION.SDK_INT >= 33 &&
            ContextCompat.checkSelfPermission(ctx, Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED
        ) return
        val open = PendingIntent.getActivity(
            ctx, 0, Intent(ctx, MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP),
            PendingIntent.FLAG_IMMUTABLE
        )
        val n = NotificationCompat.Builder(ctx, CHANNEL)
            .setSmallIcon(R.drawable.ic_launcher)
            .setContentTitle(title)
            .setContentText(text)
            .setStyle(NotificationCompat.BigTextStyle().bigText(text))
            .setPriority(NotificationCompat.PRIORITY_HIGH)
            .setContentIntent(open)
            .setAutoCancel(true)
            .build()
        NotificationManagerCompat.from(ctx).notify(nextId++, n)
    }

    companion object { const val CHANNEL = "alerts" }
}
