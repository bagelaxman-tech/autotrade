package com.autotrade.onetap

import org.json.JSONArray
import org.json.JSONObject

data class Quote(val label: String, val ltp: Double?, val bid: Double?, val ask: Double?)

data class Position(
    val type: String, val label: String, val lots: Int, val avg: Double,
    val mark: Double?, val stop: Double?, val target: Double?, val pnl: Double?,
)

data class OpenOrder(val side: String, val label: String, val qty: Int, val limit: Double, val reason: String)

data class Event(val t: String, val level: String, val msg: String) {
    val key get() = "$t|$level|$msg"
}

data class TradeState(
    val loggedIn: Boolean,
    val sim: Boolean,
    val mode: String,
    val user: String?,
    val now: String?,
    val marketOpen: Boolean,
    val spot: Double?,
    val priceAge: Double?,
    val expiry: String?,
    val lotSize: Int?,
    val lotsPerTap: Int?,
    val atm: Map<String, Quote>,
    val positions: List<Position>,
    val realized: Double,
    val unrealized: Double,
    val dayLoss: Double,
    val dailyLossLimit: Double,
    val entriesBlocked: String?,
    val halted: Boolean,
    val banners: List<String>,
    val events: List<Event>,
    val openOrders: List<OpenOrder>,
) {
    val total get() = realized + unrealized

    companion object {
        private fun JSONObject.dbl(k: String): Double? = if (isNull(k) || !has(k)) null else optDouble(k)
        private fun JSONObject.str(k: String): String? = if (isNull(k) || !has(k)) null else optString(k)
        private inline fun <T> JSONArray?.map(f: (JSONObject) -> T): List<T> =
            if (this == null) emptyList() else (0 until length()).map { f(getJSONObject(it)) }

        fun from(j: JSONObject): TradeState {
            val atm = mutableMapOf<String, Quote>()
            j.optJSONObject("atm")?.let { a ->
                for (opt in listOf("CE", "PE")) a.optJSONObject(opt)?.let {
                    atm[opt] = Quote(it.optString("label"), it.dbl("ltp"), it.dbl("bid"), it.dbl("ask"))
                }
            }
            val positions = mutableListOf<Position>()
            j.optJSONObject("positions")?.let { p ->
                for (opt in listOf("CE", "PE")) positions += p.optJSONArray(opt).map {
                    Position(opt, it.optString("label"), it.optInt("lots"), it.optDouble("avg"),
                        it.dbl("mark"), it.dbl("stop"), it.dbl("target"), it.dbl("pnl"))
                }
            }
            return TradeState(
                loggedIn = j.optBoolean("logged_in"),
                sim = j.optBoolean("sim"),
                mode = j.optString("mode", "PRACTICE"),
                user = j.str("user"),
                now = j.str("now"),
                marketOpen = j.optBoolean("market_open"),
                spot = j.dbl("spot"),
                priceAge = j.dbl("price_age"),
                expiry = j.str("expiry"),
                lotSize = if (j.isNull("lot_size")) null else j.optInt("lot_size"),
                lotsPerTap = if (j.isNull("lots_per_tap")) null else j.optInt("lots_per_tap"),
                atm = atm,
                positions = positions,
                realized = j.optDouble("realized", 0.0),
                unrealized = j.optDouble("unrealized", 0.0),
                dayLoss = j.optDouble("day_loss", 0.0),
                dailyLossLimit = j.optJSONObject("limits")?.optDouble("daily_loss_limit") ?: 10_000.0,
                entriesBlocked = j.str("entries_blocked")?.takeIf { it.isNotBlank() },
                halted = j.optBoolean("halted"),
                banners = j.optJSONArray("banners")?.let { b -> (0 until b.length()).map { b.getString(it) } } ?: emptyList(),
                events = j.optJSONArray("events").map { Event(it.optString("t"), it.optString("level"), it.optString("msg")) },
                openOrders = j.optJSONArray("open_orders").map {
                    OpenOrder(it.optString("side"), it.optString("label"), it.optInt("qty"),
                        it.optDouble("limit"), it.optString("reason"))
                },
            )
        }
    }
}
