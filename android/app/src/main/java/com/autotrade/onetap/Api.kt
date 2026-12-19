package com.autotrade.onetap

import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import org.json.JSONObject
import java.net.HttpURLConnection
import java.net.URI
import java.net.URL

class ApiError(message: String) : Exception(message)

/** Talks to the autotrade server's /api/v1. Never to Kite. */
class Api(baseUrl: String, private val token: String) {
    val base: String = baseUrl.trim().trimEnd('/')

    suspend fun ping(): JSONObject = call("GET", "/api/v1/ping")
    suspend fun state(): TradeState = TradeState.from(call("GET", "/api/v1/state"))
    suspend fun tap(action: String, opt: String): JSONObject = call("POST", "/api/v1/tap/$action/$opt")
    suspend fun kill(): JSONObject = call("POST", "/api/v1/kill")
    suspend fun loginUrl(): String = base + call("POST", "/api/v1/login-link").getString("path")

    private suspend fun call(method: String, path: String): JSONObject = withContext(Dispatchers.IO) {
        val conn = URL(base + path).openConnection() as HttpURLConnection
        try {
            conn.requestMethod = method
            conn.connectTimeout = 4000
            conn.readTimeout = 6000
            conn.useCaches = false
            conn.setRequestProperty("Authorization", "Bearer $token")
            conn.setRequestProperty("Accept", "application/json")
            if (method == "POST") {
                conn.doOutput = true
                conn.setFixedLengthStreamingMode(0)
            }
            val code = conn.responseCode
            val body = (if (code >= 400) conn.errorStream else conn.inputStream)
                ?.bufferedReader()?.use { it.readText() } ?: ""
            val json = runCatching { JSONObject(body) }.getOrNull()
            if (code >= 400) {
                val msg = json?.optString("detail")?.takeIf { it.isNotBlank() }
                    ?: json?.optString("error")?.takeIf { it.isNotBlank() }
                    ?: "Server answered $code"
                throw ApiError(if (code == 401) "Phone token not accepted. Check Settings." else msg)
            }
            json ?: throw ApiError("Server sent something that is not JSON. Is the address right?")
        } finally {
            conn.disconnect()
        }
    }

    companion object {
        /** Returns an error message, or null if the address is acceptable. */
        fun checkUrl(url: String): String? {
            val u = runCatching { URI(url.trim()) }.getOrNull() ?: return "Not a valid address"
            val host = u.host ?: return "Address needs a host name"
            return when {
                u.scheme == "https" -> null
                u.scheme == "http" && host in setOf("127.0.0.1", "localhost") -> null
                else -> "Use https:// (plain http only for 127.0.0.1 testing)"
            }
        }
    }
}
