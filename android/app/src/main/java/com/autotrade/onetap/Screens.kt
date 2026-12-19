package com.autotrade.onetap

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.safeDrawingPadding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.hapticfeedback.HapticFeedbackType
import androidx.compose.ui.platform.LocalHapticFeedback
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import java.text.NumberFormat
import java.util.Locale

val CallBlue = Color(0xFF1565C0)
val CallBg = Color(0xFFE3EFFC)
val PutOrange = Color(0xFFC2410C)
val PutBg = Color(0xFFFDEEE6)
val Danger = Color(0xFFB00020)
val Ok = Color(0xFF1B7F3B)
val Warn = Color(0xFFA15C00)
val Muted = Color(0xFF5F6B76)
val Page = Color(0xFFF6F7F9)

private val inr = NumberFormat.getNumberInstance(Locale("en", "IN")).apply { maximumFractionDigits = 0 }
fun rupees(v: Double): String = (if (v < 0) "−₹" else "₹") + inr.format(kotlin.math.abs(v))
fun px(v: Double?): String = v?.let { String.format(Locale.US, "%.2f", it) } ?: "–"

@Composable
fun SettingsScreen(
    initialUrl: String,
    canCancel: Boolean,
    onSave: suspend (String, String) -> String?,
    onCancel: () -> Unit,
    onForget: () -> Unit,
) {
    var url by remember { mutableStateOf(initialUrl.ifBlank { "https://" }) }
    var token by remember { mutableStateOf("") }
    var error by remember { mutableStateOf<String?>(null) }
    var saving by remember { mutableStateOf(false) }
    val scope = rememberCoroutineScope()
    Column(
        Modifier.fillMaxSize().background(Page).safeDrawingPadding().padding(20.dp).verticalScroll(rememberScrollState()),
        verticalArrangement = Arrangement.spacedBy(14.dp),
    ) {
        Text("Connect to your server", fontSize = 24.sp, fontWeight = FontWeight.Bold)
        Text(
            "The phone talks only to your autotrade server on the Mumbai VPS. That server " +
                "talks to Kite from its registered static IP. Your Kite key, secret and password " +
                "are never entered or stored here.",
            color = Muted,
        )
        OutlinedTextField(
            value = url, onValueChange = { url = it }, singleLine = true,
            label = { Text("Server address") },
            placeholder = { Text("https://autotrade.your-tailnet.ts.net") },
            keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Uri),
            modifier = Modifier.fillMaxWidth(),
        )
        OutlinedTextField(
            value = token, onValueChange = { token = it }, singleLine = true,
            label = { Text("Phone token (AUTOTRADE_PHONE_TOKEN)") },
            visualTransformation = PasswordVisualTransformation(),
            keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Password),
            modifier = Modifier.fillMaxWidth(),
        )
        error?.let { Text(it, color = Danger) }
        Button(
            enabled = !saving,
            onClick = {
                saving = true; error = null
                scope.launch { error = onSave(url, token); saving = false }
            },
            modifier = Modifier.fillMaxWidth().height(52.dp),
        ) { Text(if (saving) "Testing connection…" else "Test and save") }
        if (canCancel) {
            Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                OutlinedButton(onClick = onCancel) { Text("Back") }
                TextButton(onClick = onForget) { Text("Forget token", color = Danger) }
            }
        }
    }
}

@Composable
fun TradeScreen(
    ui: UiState,
    onTap: (String, String) -> Unit,
    onKill: () -> Unit,
    onLogin: () -> Unit,
    onSettings: () -> Unit,
    onToastShown: () -> Unit,
) {
    val s = ui.state
    Box(Modifier.fillMaxSize().background(Page).safeDrawingPadding()) {
        Column(
            Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(12.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            Header(ui, onSettings)
            if (!ui.connected && ui.error != null) Banner("Not connected: ${ui.error}", danger = true)
            when {
                s == null -> Text("Connecting to ${ui.serverUrl}…", color = Muted)
                !s.loggedIn -> LoginCard(ui, onLogin)
                else -> Trading(s, ui, onTap, onKill)
            }
        }
        Toast(ui, onToastShown, Modifier.align(Alignment.BottomCenter))
    }
}

@Composable
private fun Header(ui: UiState, onSettings: () -> Unit) {
    val s = ui.state
    Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(10.dp)) {
        val live = s?.mode == "LIVE"
        Text(
            s?.mode ?: "PRACTICE",
            fontWeight = FontWeight.Bold,
            color = if (live) Color.White else Color(0xFF6B4F00),
            modifier = Modifier.clip(RoundedCornerShape(4.dp))
                .background(if (live) Danger else Color(0xFFFFF4CC)).padding(horizontal = 8.dp, vertical = 3.dp),
        )
        Column(Modifier.weight(1f)) {
            Text("Nifty 50  ${s?.spot?.let { px(it) } ?: "–"}", fontWeight = FontWeight.Bold, fontSize = 17.sp)
            Text(
                listOfNotNull(s?.expiry?.let { "Expiry $it" }, s?.priceAge?.let { "prices ${it}s old" }).joinToString(" · "),
                color = Muted, fontSize = 12.sp,
            )
        }
        Box(Modifier.size(12.dp).clip(CircleShape).background(if (ui.connected) Ok else Danger))
        TextButton(onClick = onSettings) { Text("Settings") }
    }
}

@Composable
private fun Banner(text: String, danger: Boolean = false) {
    Text(
        text,
        color = if (danger) Danger else Color(0xFF3D2E00),
        fontWeight = if (danger) FontWeight.SemiBold else FontWeight.Normal,
        modifier = Modifier.fillMaxWidth().clip(RoundedCornerShape(6.dp))
            .background(if (danger) Color(0xFFFDE7EA) else Color(0xFFFFF4CC)).padding(10.dp),
    )
}

@Composable
private fun LoginCard(ui: UiState, onLogin: () -> Unit) {
    Card {
        Text("The server is not logged in to Kite yet.", fontWeight = FontWeight.Bold)
        Text(
            "Log in each trading morning (Kite tokens expire at 6 AM). Kite's own login page opens in your browser.",
            color = Muted,
        )
        Spacer(Modifier.height(10.dp))
        Button(onClick = onLogin, enabled = "login" !in ui.busy, modifier = Modifier.fillMaxWidth().height(52.dp)) {
            Text("Log in to Kite")
        }
    }
}

@Composable
private fun Trading(s: TradeState, ui: UiState, onTap: (String, String) -> Unit, onKill: () -> Unit) {
    s.banners.forEach { Banner(it) }
    s.entriesBlocked?.let { Banner("New entries blocked: $it", danger = true) }
    PnlCard(s)
    Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
        Side("CE", "CALL", s.atm["CE"], CallBlue, CallBg, ui, onTap, Modifier.weight(1f))
        Side("PE", "PUT", s.atm["PE"], PutOrange, PutBg, ui, onTap, Modifier.weight(1f))
    }
    val haptic = LocalHapticFeedback.current
    Button(
        onClick = { haptic.performHapticFeedback(HapticFeedbackType.LongPress); onKill() },
        enabled = "kill" !in ui.busy,
        colors = ButtonDefaults.buttonColors(containerColor = Danger, contentColor = Color.White),
        shape = RoundedCornerShape(10.dp),
        modifier = Modifier.fillMaxWidth().height(68.dp),
    ) {
        Column(horizontalAlignment = Alignment.CenterHorizontally) {
            Text("KILL SWITCH", fontWeight = FontWeight.Black, fontSize = 22.sp)
            Text("Cancel open buys and exit everything", fontSize = 12.sp)
        }
    }
    Positions(s)
    if (s.openOrders.isNotEmpty()) Card {
        Text("Working orders", fontWeight = FontWeight.Bold)
        s.openOrders.forEach { Text("${it.side} ${it.label} ×${it.qty} @ ${px(it.limit)}  ${it.reason}", fontSize = 14.sp) }
    }
    Events(s)
    s.user?.let { Text(it, color = Muted, fontSize = 12.sp) }
    Spacer(Modifier.height(60.dp))
}

@Composable
private fun PnlCard(s: TradeState) {
    Card {
        Row(verticalAlignment = Alignment.Bottom) {
            Column(Modifier.weight(1f)) {
                Text("Today", color = Muted, fontSize = 13.sp)
                Text(rupees(s.total), fontSize = 30.sp, fontWeight = FontWeight.Bold, color = if (s.total >= 0) Ok else Danger)
            }
            Column(horizontalAlignment = Alignment.End) {
                Text("Booked ${rupees(s.realized)}", fontSize = 14.sp)
                Text("Open ${rupees(s.unrealized)}", fontSize = 14.sp)
            }
        }
        Spacer(Modifier.height(8.dp))
        val frac = (s.dayLoss / s.dailyLossLimit).coerceIn(0.0, 1.0).toFloat()
        LinearProgressIndicator(
            progress = { frac },
            color = if (frac >= 0.75f) Danger else Warn,
            trackColor = Color(0xFFECEFF2),
            modifier = Modifier.fillMaxWidth().height(10.dp).clip(RoundedCornerShape(5.dp)),
        )
        Text("Loss ${rupees(s.dayLoss)} of ${rupees(s.dailyLossLimit)} limit${if (s.halted) " · STOPPED FOR THE DAY" else ""}",
            color = if (s.halted) Danger else Muted, fontSize = 12.sp)
    }
}

@Composable
private fun Side(
    opt: String, name: String, q: Quote?, color: Color, bg: Color,
    ui: UiState, onTap: (String, String) -> Unit, modifier: Modifier,
) {
    val haptic = LocalHapticFeedback.current
    val code = opt.lowercase()
    Column(
        modifier.clip(RoundedCornerShape(10.dp)).background(Color.White)
            .border(2.dp, color, RoundedCornerShape(10.dp)).padding(10.dp),
        verticalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        Text(name, color = color, fontWeight = FontWeight.Black, fontSize = 20.sp)
        Text(q?.label ?: "–", fontWeight = FontWeight.SemiBold, fontSize = 13.sp)
        Text("bid ${px(q?.bid)}  ask ${px(q?.ask)}", color = Muted, fontSize = 12.sp)
        Button(
            onClick = { haptic.performHapticFeedback(HapticFeedbackType.LongPress); onTap("buy", code) },
            enabled = "buy-$code" !in ui.busy,
            colors = ButtonDefaults.buttonColors(containerColor = color, contentColor = Color.White),
            shape = RoundedCornerShape(8.dp),
            modifier = Modifier.fillMaxWidth().height(96.dp),
        ) { Text("BUY\n$name", fontSize = 22.sp, fontWeight = FontWeight.Black, lineHeight = 26.sp, textAlign = TextAlign.Center) }
        OutlinedButton(
            onClick = { haptic.performHapticFeedback(HapticFeedbackType.LongPress); onTap("sell", code) },
            enabled = "sell-$code" !in ui.busy,
            colors = ButtonDefaults.outlinedButtonColors(containerColor = bg, contentColor = color),
            border = androidx.compose.foundation.BorderStroke(2.dp, color),
            shape = RoundedCornerShape(8.dp),
            modifier = Modifier.fillMaxWidth().height(72.dp),
        ) { Text("SELL $name", fontSize = 18.sp, fontWeight = FontWeight.Bold) }
    }
}

@Composable
private fun Positions(s: TradeState) {
    Card {
        Text("Positions", fontWeight = FontWeight.Bold)
        if (s.positions.isEmpty()) Text("None open", color = Muted)
        s.positions.forEach { p ->
            Row(Modifier.fillMaxWidth().padding(vertical = 4.dp), verticalAlignment = Alignment.CenterVertically) {
                Box(Modifier.width(6.dp).height(34.dp).background(if (p.type == "CE") CallBlue else PutOrange))
                Spacer(Modifier.width(8.dp))
                Column(Modifier.weight(1f)) {
                    Text("${p.label} · ${p.lots} lot", fontWeight = FontWeight.SemiBold, fontSize = 14.sp)
                    Text("avg ${px(p.avg)}  now ${px(p.mark)}  SL ${px(p.stop)}  T ${px(p.target)}", color = Muted, fontSize = 12.sp)
                }
                val pnl = p.pnl ?: 0.0
                Text(p.pnl?.let { rupees(it) } ?: "–", fontWeight = FontWeight.Bold, color = if (pnl >= 0) Ok else Danger)
            }
        }
    }
}

@Composable
private fun Events(s: TradeState) {
    Card {
        Text("Activity", fontWeight = FontWeight.Bold)
        s.events.take(15).forEach { e ->
            val c = when (e.level) { "danger", "refused" -> Danger; "warn" -> Warn; "fill" -> Ok; else -> Color.Unspecified }
            Text("${e.t}  ${e.msg}", color = c, fontSize = 13.sp, modifier = Modifier.padding(vertical = 2.dp))
        }
    }
}

@Composable
private fun Card(content: @Composable () -> Unit) {
    Column(
        Modifier.fillMaxWidth().clip(RoundedCornerShape(10.dp)).background(Color.White)
            .border(1.dp, Color(0xFFD8DDE3), RoundedCornerShape(10.dp)).padding(12.dp),
    ) { content() }
}

@Composable
private fun Toast(ui: UiState, onShown: () -> Unit, modifier: Modifier) {
    val msg = ui.toast ?: return
    LaunchedEffect(msg) { delay(3000); onShown() }
    Text(
        msg, color = Color.White, fontWeight = FontWeight.SemiBold,
        modifier = modifier.padding(16.dp).clip(RoundedCornerShape(8.dp))
            .background(if (ui.toastOk) Color(0xFF222222) else Danger).padding(14.dp),
    )
}
