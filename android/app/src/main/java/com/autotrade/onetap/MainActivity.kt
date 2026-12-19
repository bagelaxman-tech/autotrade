package com.autotrade.onetap

import android.Manifest
import android.content.Intent
import android.net.Uri
import android.os.Build
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.result.contract.ActivityResultContracts
import androidx.activity.viewModels
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.lightColorScheme
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue

class MainActivity : ComponentActivity() {
    private val vm: TradeViewModel by viewModels()
    private val askNotify = registerForActivityResult(ActivityResultContracts.RequestPermission()) {}

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        if (Build.VERSION.SDK_INT >= 33) askNotify.launch(Manifest.permission.POST_NOTIFICATIONS)
        setContent {
            MaterialTheme(colorScheme = lightColorScheme()) {
                val ui by vm.ui.collectAsState()
                var editing by remember { mutableStateOf(false) }
                if (!ui.configured || editing) {
                    SettingsScreen(
                        initialUrl = ui.serverUrl,
                        canCancel = ui.configured,
                        onSave = { url, token -> vm.saveSettings(url, token).also { if (it == null) { editing = false; vm.startPolling() } } },
                        onCancel = { editing = false },
                        onForget = { vm.forgetSettings(); editing = false },
                    )
                } else {
                    TradeScreen(
                        ui = ui,
                        onTap = vm::tap,
                        onKill = vm::kill,
                        onLogin = { vm.loginUrl { url -> startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(url))) } },
                        onSettings = { editing = true },
                        onToastShown = vm::clearToast,
                    )
                }
            }
        }
    }

    // Poll the server only while the app is on screen. Stop-loss, target and
    // the loss limit run on the server, so they keep working when the phone sleeps.
    override fun onStart() { super.onStart(); vm.startPolling() }
    override fun onStop() { vm.stopPolling(); super.onStop() }
}
