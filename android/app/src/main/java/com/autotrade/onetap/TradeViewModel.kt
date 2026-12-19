package com.autotrade.onetap

import android.app.Application
import androidx.lifecycle.AndroidViewModel
import androidx.lifecycle.viewModelScope
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch

data class UiState(
    val configured: Boolean = false,
    val serverUrl: String = "",
    val state: TradeState? = null,
    val connected: Boolean = false,
    val error: String? = null,
    val busy: Set<String> = emptySet(),   // buttons whose request is running
    val toast: String? = null,
    val toastOk: Boolean = true,
)

class TradeViewModel(app: Application) : AndroidViewModel(app) {
    private val store = TokenStore(app)
    private val alerts = Alerts(app)
    private var api: Api? = null
    private var poller: Job? = null

    private val _ui = MutableStateFlow(UiState())
    val ui: StateFlow<UiState> = _ui.asStateFlow()

    init { loadApi() }

    private fun loadApi() {
        val token = store.token
        api = if (store.serverUrl.isNotBlank() && token != null) Api(store.serverUrl, token) else null
        _ui.update { it.copy(configured = api != null, serverUrl = store.serverUrl) }
    }

    /** Test the address and token, then save them. Returns an error message or null. */
    suspend fun saveSettings(url: String, token: String): String? {
        Api.checkUrl(url)?.let { return it }
        if (token.isBlank()) return "Paste the phone token from the server's .env"
        return try {
            Api(url, token.trim()).ping()
            store.serverUrl = url.trim().trimEnd('/')
            store.token = token.trim()
            loadApi()
            null
        } catch (e: Exception) {
            "Could not connect: ${e.message ?: e.javaClass.simpleName}"
        }
    }

    fun forgetSettings() {
        store.token = null
        stopPolling()
        loadApi()
        _ui.update { it.copy(state = null, connected = false) }
    }

    fun startPolling() {
        if (poller?.isActive == true) return
        poller = viewModelScope.launch {
            while (isActive) {
                refresh()
                delay(1000)
            }
        }
    }

    fun stopPolling() { poller?.cancel(); poller = null }

    private suspend fun refresh() {
        val a = api ?: return
        try {
            val s = a.state()
            alerts.onEvents(s.events)
            _ui.update { it.copy(state = s, connected = true, error = null) }
        } catch (e: Exception) {
            _ui.update { it.copy(connected = false, error = e.message ?: "No connection") }
        }
    }

    fun tap(action: String, opt: String) = run("$action-$opt") { a ->
        val r = a.tap(action, opt)
        if (r.optBoolean("ok")) "Sent: ${action.uppercase()} ${if (opt == "ce") "CALL" else "PUT"}" to true
        else (r.optString("error").ifBlank { "Refused" }) to false
    }

    fun kill() = run("kill") { a ->
        a.kill()
        alerts.vibrate(longArrayOf(0, 300))
        "Kill switch sent: exiting everything" to true
    }

    fun loginUrl(onUrl: (String) -> Unit) = run("login") { a ->
        onUrl(a.loginUrl())
        "Opening Kite login in your browser" to true
    }

    fun clearToast() = _ui.update { it.copy(toast = null) }

    private fun run(key: String, block: suspend (Api) -> Pair<String, Boolean>) {
        val a = api ?: return
        if (key in _ui.value.busy) return
        _ui.update { it.copy(busy = it.busy + key) }
        viewModelScope.launch {
            val (msg, ok) = try { block(a) } catch (e: Exception) { (e.message ?: "Failed") to false }
            _ui.update { it.copy(busy = it.busy - key, toast = msg, toastOk = ok) }
            refresh()
        }
    }
}
