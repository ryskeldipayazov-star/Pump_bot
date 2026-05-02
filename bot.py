from __future__ import annotations

import asyncio
import logging
import time
import json
import sqlite3
import os
from datetime import datetime, timezone
import aiohttp
import pandas as pd
import numpy as np
from telegram import Bot, Update
from telegram.constants import ParseMode
from telegram.ext import Application, CommandHandler, ContextTypes

# ============================================================
# НАСТРОЙКИ
# ============================================================
TELEGRAM_TOKEN   = os.environ.get("TELEGRAM_TOKEN", "8658848738:AAEXHEHy8wdYsGZcDgIql2b3peG1QnOXw7Y")
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "5890423997")
MIN_SCORE             = 65
SCAN_INTERVAL         = 60
MIN_VOLUME_USDT       = 5_000_000
MAX_SIGNALS_PER_HOUR  = 6
DB_PATH               = "signals.db"

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger(__name__)

BASE_FAPI = "https://fapi.binance.com"
BASE_API  = "https://api.binance.com"

# ============================================================
# DATABASE
# ============================================================
def init_db():
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("""
        CREATE TABLE IF NOT EXISTS signals (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            symbol      TEXT,
            score       INTEGER,
            price       REAL,
            volume_spike REAL,
            oi_change   REAL,
            cvd         REAL,
            funding     REAL,
            rsi         REAL,
            macd_hist   REAL,
            atr_pct     REAL,
            breakout    INTEGER,
            timestamp   INTEGER,
            result_pct  REAL DEFAULT NULL
        )
    """)
    conn.commit()
    conn.close()

def save_signal(data: dict, score: int):
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("""
        INSERT INTO signals (symbol,score,price,volume_spike,oi_change,cvd,
                             funding,rsi,macd_hist,atr_pct,breakout,timestamp)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
    """, (
        data["symbol"], score, data["price"],
        data.get("volume_spike",0), data.get("oi_change",0),
        data.get("cvd",0), data.get("funding_rate",0),
        data.get("rsi",0), data.get("macd_hist",0),
        data.get("atr_pct",0), int(data.get("breakout",False)),
        int(time.time())
    ))
    conn.commit()
    conn.close()

def update_signal_result(signal_id: int, result_pct: float):
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("UPDATE signals SET result_pct=? WHERE id=?", (result_pct, signal_id))
    conn.commit()
    conn.close()

def get_recent_signals(limit=50):
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("SELECT * FROM signals ORDER BY timestamp DESC LIMIT ?", (limit,))
    rows = c.fetchall()
    conn.close()
    return rows

# ============================================================
# BINANCE CLIENT
# ============================================================
class BinanceClient:
    def __init__(self, session: aiohttp.ClientSession):
        self.s = session

    async def _get(self, url, params=None):
        try:
            async with self.s.get(url, params=params,
                                  timeout=aiohttp.ClientTimeout(total=10)) as r:
                if r.status == 200:
                    return await r.json()
        except Exception as e:
            log.warning(f"Request failed {url}: {e}")
        return None

    async def get_futures_symbols(self):
        data = await self._get(f"{BASE_FAPI}/fapi/v1/exchangeInfo")
        if not data: return []
        return [s["symbol"] for s in data["symbols"]
                if s["status"] == "TRADING" and s["symbol"].endswith("USDT")]

    async def get_ticker_24h(self):
        data = await self._get(f"{BASE_FAPI}/fapi/v1/ticker/24hr")
        return {d["symbol"]: d for d in data} if data else {}

    async def get_klines(self, symbol, interval="15m", limit=60):
        data = await self._get(f"{BASE_FAPI}/fapi/v1/klines",
                               {"symbol": symbol, "interval": interval, "limit": limit})
        if not data: return None
        df = pd.DataFrame(data, columns=[
            "open_time","open","high","low","close","volume",
            "close_time","quote_vol","trades","taker_buy_base",
            "taker_buy_quote","ignore"])
        for col in ["open","high","low","close","volume","taker_buy_base","taker_buy_quote"]:
            df[col] = df[col].astype(float)
        return df

    async def get_open_interest(self, symbol):
        data = await self._get(f"{BASE_FAPI}/fapi/v1/openInterest", {"symbol": symbol})
        return float(data["openInterest"]) if data else None

    async def get_oi_history(self, symbol, period="5m", limit=20):
        data = await self._get(f"{BASE_FAPI}/futures/data/openInterestHist",
                               {"symbol": symbol, "period": period, "limit": limit})
        return data if data else []

    async def get_funding_rate(self, symbol):
        data = await self._get(f"{BASE_FAPI}/fapi/v1/fundingRate",
                               {"symbol": symbol, "limit": 1})
        if data: return float(data[-1]["fundingRate"])
        return None

    async def get_long_short_ratio(self, symbol, period="15m", limit=5):
        data = await self._get(f"{BASE_FAPI}/futures/data/globalLongShortAccountRatio",
                               {"symbol": symbol, "period": period, "limit": limit})
        return data if data else []

    async def get_orderbook(self, symbol, limit=20):
        return await self._get(f"{BASE_FAPI}/fapi/v1/depth",
                               {"symbol": symbol, "limit": limit})

    async def get_agg_trades(self, symbol, limit=200):
        data = await self._get(f"{BASE_FAPI}/fapi/v1/aggTrades",
                               {"symbol": symbol, "limit": limit})
        return data if data else []

# ============================================================
# ИНДИКАТОРЫ
# ============================================================
def calc_rsi(closes, period=14):
    s = pd.Series(closes)
    delta = s.diff()
    gain = delta.clip(lower=0).rolling(period).mean()
    loss = (-delta.clip(upper=0)).rolling(period).mean()
    rs = gain / (loss + 1e-10)
    return float((100 - 100 / (1 + rs)).iloc[-1])

def calc_ema(closes, period):
    return float(pd.Series(closes).ewm(span=period, adjust=False).mean().iloc[-1])

def calc_macd(closes, fast=12, slow=26, signal=9):
    s = pd.Series(closes)
    ema_fast = s.ewm(span=fast, adjust=False).mean()
    ema_slow = s.ewm(span=slow, adjust=False).mean()
    macd_line = ema_fast - ema_slow
    signal_line = macd_line.ewm(span=signal, adjust=False).mean()
    histogram = macd_line - signal_line
    return float(macd_line.iloc[-1]), float(signal_line.iloc[-1]), float(histogram.iloc[-1])

def calc_atr(df, period=14):
    high = df["high"]
    low  = df["low"]
    close_prev = df["close"].shift(1)
    tr = pd.concat([
        high - low,
        (high - close_prev).abs(),
        (low  - close_prev).abs()
    ], axis=1).max(axis=1)
    atr = tr.rolling(period).mean().iloc[-1]
    atr_pct = atr / df["close"].iloc[-1] * 100
    return float(atr), float(atr_pct)

def calc_bollinger(df, period=20):
    closes = df["close"]
    mid = closes.rolling(period).mean()
    std = closes.rolling(period).std()
    upper = (mid + 2 * std).iloc[-1]
    lower = (mid - 2 * std).iloc[-1]
    bw = (upper - lower) / mid.iloc[-1]
    squeeze = bw < 0.04
    return float(upper), float(lower), float(bw), bool(squeeze)

def calc_cvd(df):
    df = df.copy()
    df["delta"] = df["taker_buy_base"] - (df["volume"] - df["taker_buy_base"])
    return float(df["delta"].sum())

def calc_volume_spike(df, lookback=20):
    avg = df["volume"].iloc[-lookback-1:-1].mean()
    cur = df["volume"].iloc[-1]
    if avg == 0: return 0.0
    return float((cur - avg) / avg * 100)

def calc_oi_change(oi_history):
    if len(oi_history) < 4: return 0.0
    try:
        old = float(oi_history[-4]["sumOpenInterest"])
        new = float(oi_history[-1]["sumOpenInterest"])
        return float((new - old) / old * 100) if old else 0.0
    except: return 0.0

def calc_ob_imbalance(orderbook):
    if not orderbook: return 0.0
    bids = sum(float(b[1]) for b in orderbook["bids"][:10])
    asks = sum(float(a[1]) for a in orderbook["asks"][:10])
    total = bids + asks
    return float((bids - asks) / total) if total else 0.0

def check_breakout(df, lookback=8):
    recent_high = df["high"].iloc[-lookback-1:-1].max()
    return bool(df["close"].iloc[-1] > recent_high)

def calc_whale_pressure(agg_trades):
    """Оценка давления китов по крупным сделкам"""
    if not agg_trades: return 0.0
    buy_vol  = sum(float(t["q"]) for t in agg_trades if not t["m"])
    sell_vol = sum(float(t["q"]) for t in agg_trades if t["m"])
    total = buy_vol + sell_vol
    if total == 0: return 0.0
    return float((buy_vol - sell_vol) / total)  # > 0 = давление покупателей

def calc_volume_acceleration(df):
    """Ускорение объёма: последние 3 свечи растут?"""
    vols = df["volume"].iloc[-4:].tolist()
    if len(vols) < 4: return False
    return vols[-1] > vols[-2] > vols[-3]

# ============================================================
# SCORE-СИСТЕМА
# ============================================================
def calculate_score(data: dict) -> tuple[int, dict]:
    score = 0
    details = {}

    # === Volume spike (макс 20) ===
    vs = data.get("volume_spike", 0)
    if vs > 400:   score += 20; details["volume"] = f"+{vs:.0f}% 🔥🔥"
    elif vs > 250: score += 17; details["volume"] = f"+{vs:.0f}% 🔥"
    elif vs > 150: score += 12; details["volume"] = f"+{vs:.0f}% ✅"
    elif vs > 80:  score += 6;  details["volume"] = f"+{vs:.0f}%"
    else:          details["volume"] = f"+{vs:.0f}% ❌"

    # Volume acceleration
    if data.get("vol_accel", False):
        score += 3; details["vol_accel"] = "↑↑↑ ✅"

    # === OI change (макс 20) ===
    oi = data.get("oi_change", 0)
    if oi > 6:   score += 20; details["oi"] = f"+{oi:.1f}% 🔥"
    elif oi > 3: score += 15; details["oi"] = f"+{oi:.1f}% ✅"
    elif oi > 1: score += 7;  details["oi"] = f"+{oi:.1f}%"
    else:        details["oi"] = f"{oi:.1f}% ❌"

    # === CVD (макс 15) ===
    cvd = data.get("cvd", 0)
    if cvd > 0:  score += 15; details["cvd"] = "Positive ✅"
    else:        score -= 10; details["cvd"] = "Negative ❌"

    # === Funding Rate (макс 10) ===
    fr = data.get("funding_rate") or 0
    if -0.01 <= fr <= 0.04:  score += 10; details["funding"] = f"{fr*100:.3f}% ✅"
    elif fr < -0.02:         score += 5;  details["funding"] = f"{fr*100:.3f}% (neg — лонги дёшевы)"
    elif fr > 0.08:          score -= 15; details["funding"] = f"{fr*100:.3f}% ❌ HIGH"
    else:                    details["funding"] = f"{fr*100:.3f}%"

    # === RSI (макс 8) ===
    rsi      = data.get("rsi", 50)
    rsi_prev = data.get("rsi_prev", 50)
    if rsi_prev < 40 and rsi > rsi_prev:
        score += 8; details["rsi"] = f"{rsi_prev:.0f}→{rsi:.0f} 🔄"
    elif 40 <= rsi <= 60:
        score += 4; details["rsi"] = f"{rsi:.0f}"
    elif rsi > 70:
        score -= 10; details["rsi"] = f"{rsi:.0f} ❌ OVERBOUGHT"
    else:
        details["rsi"] = f"{rsi:.0f}"

    # === MACD (макс 8) ===
    mh = data.get("macd_hist", 0)
    ml = data.get("macd_line", 0)
    sl = data.get("macd_signal", 0)
    if mh > 0 and ml > sl:
        score += 8; details["macd"] = f"Bullish ✅ ({mh:.4f})"
    elif mh < 0 and ml < sl:
        score -= 5; details["macd"] = f"Bearish ❌"
    else:
        details["macd"] = f"Neutral ({mh:.4f})"

    # === ATR / volatility (макс 5) ===
    atr_pct = data.get("atr_pct", 0)
    if 1.5 <= atr_pct <= 5:
        score += 5; details["atr"] = f"{atr_pct:.1f}% ✅ (хорошая волатильность)"
    elif atr_pct > 8:
        score -= 5; details["atr"] = f"{atr_pct:.1f}% ⚠️ (слишком волатильно)"
    else:
        details["atr"] = f"{atr_pct:.1f}%"

    # === Breakout (макс 10) ===
    if data.get("breakout", False):
        score += 10; details["breakout"] = "Yes ✅"
    else:
        details["breakout"] = "No"

    # === BB Squeeze (макс 5) ===
    if data.get("bb_squeeze", False):
        score += 5; details["bb"] = "Squeeze ✅ (ждём взрыв)"
    else:
        details["bb"] = "Normal"

    # === OB Imbalance (макс 7) ===
    obi = data.get("ob_imbalance", 0)
    if obi > 0.2:   score += 7; details["ob"] = f"{obi:.2f} ✅"
    elif obi > 0.1: score += 3; details["ob"] = f"{obi:.2f}"
    else:           details["ob"] = f"{obi:.2f}"

    # === Long/Short Ratio (макс 5) ===
    ls = data.get("ls_ratio")
    if ls is not None:
        if ls < 0.85:       score += 5; details["ls"] = f"{ls:.2f} 🐻 (много шортов)"
        elif ls < 1.0:      score += 2; details["ls"] = f"{ls:.2f}"
        else:               details["ls"] = f"{ls:.2f}"
    else:
        details["ls"] = "N/A"

    # === Whale Pressure (макс 7) ===
    wp = data.get("whale_pressure", 0)
    if wp > 0.15:   score += 7; details["whale"] = f"{wp:.2f} 🐋 ✅"
    elif wp > 0.05: score += 3; details["whale"] = f"{wp:.2f}"
    else:           details["whale"] = f"{wp:.2f}"

    # === EMA trend (макс 5) ===
    if data.get("above_ema20", False) and data.get("above_ema50", False):
        score += 5; details["ema"] = "Above EMA20+50 ✅"
    elif data.get("above_ema20", False):
        score += 2; details["ema"] = "Above EMA20"
    else:
        details["ema"] = "Below EMA20"

    # === Штрафы ===
    if not data.get("above_ema20", True) and data.get("oi_change", 0) < 0:
        score -= 5

    score = max(0, min(100, score))
    return score, details

def score_label(score):
    if score >= 90: return "🔥 ОЧЕНЬ СИЛЬНЫЙ"
    if score >= 75: return "🟠 СИЛЬНЫЙ"
    if score >= 60: return "🟡 СРЕДНИЙ"
    if score >= 40: return "👀 НАБЛЮДАТЬ"
    return "❌ СЛАБЫЙ"

# ============================================================
# FAKE PUMP ДЕТЕКТОР
# ============================================================
def is_fake_pump(data: dict) -> tuple[bool, str]:
    flags = []
    if data.get("volume_spike", 0) > 150 and data.get("cvd", 0) < 0:
        flags.append("Volume есть, CVD отрицательный")
    fr = data.get("funding_rate") or 0
    if fr > 0.08:
        flags.append(f"Funding перегрет: {fr*100:.3f}%")
    if data.get("rsi", 50) > 72:
        flags.append("RSI перекуплен >72")
    oi = data.get("oi_change", 0)
    if oi < 0 and data.get("volume_spike", 0) > 150:
        flags.append("OI падает при росте объёма")
    if data.get("macd_hist", 0) < -0.001 and data.get("volume_spike", 0) > 200:
        flags.append("MACD медвежий при объёме")
    if data.get("whale_pressure", 0) < -0.2:
        flags.append("Киты продают")
    if len(flags) >= 2:
        return True, " | ".join(flags)
    return False, ""

# ============================================================
# АНАЛИЗ МОНЕТЫ
# ============================================================
async def analyze_coin(client: BinanceClient, symbol: str) -> dict | None:
    try:
        df_15m = await client.get_klines(symbol, "15m", 60)
        if df_15m is None or len(df_15m) < 40:
            return None

        closes = df_15m["close"].tolist()

        rsi       = calc_rsi(closes)
        rsi_prev  = calc_rsi(closes[:-3])
        ema20     = calc_ema(closes, 20)
        ema50     = calc_ema(closes, 50)
        ml, sl_v, mh = calc_macd(closes)
        atr, atr_pct  = calc_atr(df_15m)
        bb_upper, bb_lower, bb_bw, bb_squeeze = calc_bollinger(df_15m)
        vol_spike = calc_volume_spike(df_15m)
        cvd       = calc_cvd(df_15m)
        breakout  = check_breakout(df_15m)
        vol_accel = calc_volume_acceleration(df_15m)

        oi_hist   = await client.get_oi_history(symbol, "5m", 20)
        oi_change = calc_oi_change(oi_hist)

        funding   = await client.get_funding_rate(symbol)

        ob        = await client.get_orderbook(symbol)
        ob_imbal  = calc_ob_imbalance(ob)

        ls_data   = await client.get_long_short_ratio(symbol, "15m", 3)
        ls_ratio  = None
        if ls_data:
            try: ls_ratio = float(ls_data[-1]["longShortRatio"])
            except: pass

        agg       = await client.get_agg_trades(symbol, 200)
        whale_p   = calc_whale_pressure(agg)

        price = closes[-1]

        return {
            "symbol":        symbol,
            "price":         price,
            "volume_spike":  vol_spike,
            "vol_accel":     vol_accel,
            "oi_change":     oi_change,
            "cvd":           cvd,
            "funding_rate":  funding,
            "rsi":           rsi,
            "rsi_prev":      rsi_prev,
            "macd_line":     ml,
            "macd_signal":   sl_v,
            "macd_hist":     mh,
            "atr":           atr,
            "atr_pct":       atr_pct,
            "bb_upper":      bb_upper,
            "bb_lower":      bb_lower,
            "bb_bw":         bb_bw,
            "bb_squeeze":    bb_squeeze,
            "breakout":      breakout,
            "ob_imbalance":  ob_imbal,
            "ls_ratio":      ls_ratio,
            "whale_pressure":whale_p,
            "above_ema20":   price > ema20,
            "above_ema50":   price > ema50,
        }
    except Exception as e:
        log.warning(f"Error {symbol}: {e}")
        return None

# ============================================================
# TELEGRAM СООБЩЕНИЕ
# ============================================================
def format_signal(data: dict, score: int, details: dict) -> str:
    label  = score_label(score)
    symbol = data["symbol"].replace("USDT","")
    price  = data["price"]
    atr    = data.get("atr", 0)

    tp1 = price + atr * 1.5
    tp2 = price + atr * 3.0
    sl  = price - atr * 1.5

    now = datetime.now(timezone.utc).strftime("%H:%M UTC")

    # Риск-уровень
    if score >= 80:   risk = "🟢 НИЗКИЙ"
    elif score >= 65: risk = "🟡 СРЕДНИЙ"
    else:             risk = "🔴 ВЫСОКИЙ"

    return f"""🚀 *PUMP SIGNAL DETECTED*
━━━━━━━━━━━━━━━━━━━━
🪙 *{symbol}/USDT*
💰 Цена: `${price:.6g}`
⏰ {now} | TF: 15m
━━━━━━━━━━━━━━━━━━━━
📊 *SCORE: {score}/100* {label}

📈 *Индикаторы:*
• Volume:   {details.get("volume","N/A")}
• OI:       {details.get("oi","N/A")}
• CVD:      {details.get("cvd","N/A")}
• Funding:  {details.get("funding","N/A")}
• RSI:      {details.get("rsi","N/A")}
• MACD:     {details.get("macd","N/A")}
• ATR:      {details.get("atr","N/A")}
• Breakout: {details.get("breakout","N/A")}
• BB:       {details.get("bb","N/A")}
• OB Imbal: {details.get("ob","N/A")}
• L/S:      {details.get("ls","N/A")}
• Whale:    {details.get("whale","N/A")}
• EMA:      {details.get("ema","N/A")}

🎯 *Цели (на основе ATR):*
• TP1: `${tp1:.6g}` 
• TP2: `${tp2:.6g}`
• SL:  `${sl:.6g}`

⚡ Риск: {risk}
⚠️ *Не финансовый совет. Торгуй на свой риск.*
#PumpSignal #{symbol}"""

# ============================================================
# БЭКТЕСТ
# ============================================================
async def backtest_symbol(client: BinanceClient, symbol: str, lookback_candles=500):
    """Простой бэктест: проверяем сколько сигналов дало прибыль"""
    df = await client.get_klines(symbol, "15m", lookback_candles)
    if df is None or len(df) < 100:
        return None

    wins = 0
    losses = 0
    total_pnl = 0.0

    for i in range(60, len(df) - 10):
        slice_df = df.iloc[:i].copy()
        closes = slice_df["close"].tolist()

        if len(closes) < 40: continue

        rsi      = calc_rsi(closes)
        rsi_prev = calc_rsi(closes[:-3])
        ml, sl_v, mh = calc_macd(closes)
        vol_spike = calc_volume_spike(slice_df)
        cvd      = calc_cvd(slice_df)
        breakout = check_breakout(slice_df)
        _, atr_pct = calc_atr(slice_df)
        _, _, _, bb_sq = calc_bollinger(slice_df)

        data_fake = {
            "volume_spike": vol_spike,
            "oi_change":    3.0,   # примерное значение
            "cvd":          cvd,
            "funding_rate": 0.01,
            "rsi":          rsi,
            "rsi_prev":     rsi_prev,
            "macd_line":    ml,
            "macd_signal":  sl_v,
            "macd_hist":    mh,
            "atr_pct":      atr_pct,
            "breakout":     breakout,
            "bb_squeeze":   bb_sq,
            "ob_imbalance": 0.1,
            "ls_ratio":     0.95,
            "whale_pressure": 0.1,
            "above_ema20":  closes[-1] > calc_ema(closes, 20),
            "above_ema50":  closes[-1] > calc_ema(closes, 50),
            "vol_accel":    False,
        }

        if vol_spike < 100 or cvd < 0: continue

        score, _ = calculate_score(data_fake)
        if score < MIN_SCORE: continue

        # Смотрим что произошло через 5 свечей
        entry_price  = df["close"].iloc[i]
        future_price = df["close"].iloc[i + 5]
        pnl = (future_price - entry_price) / entry_price * 100

        if pnl > 0: wins += 1
        else:       losses += 1
        total_pnl += pnl

    total = wins + losses
    if total == 0:
        return {"symbol": symbol, "total": 0, "winrate": 0, "avg_pnl": 0}

    return {
        "symbol":   symbol,
        "total":    total,
        "wins":     wins,
        "losses":   losses,
        "winrate":  round(wins / total * 100, 1),
        "avg_pnl":  round(total_pnl / total, 2),
        "total_pnl":round(total_pnl, 2),
    }

async def run_backtest(client: BinanceClient, symbols: list[str], top_n=20):
    log.info(f"Running backtest on {min(top_n, len(symbols))} symbols...")
    results = []
    for sym in symbols[:top_n]:
        r = await backtest_symbol(client, sym)
        if r and r["total"] > 0:
            results.append(r)
        await asyncio.sleep(0.3)

    results.sort(key=lambda x: x["winrate"], reverse=True)

    report = "📊 *БЭКТЕСТ РЕЗУЛЬТАТЫ (15m)*\n━━━━━━━━━━━━━━━━━━━━\n"
    for r in results[:10]:
        emoji = "✅" if r["winrate"] > 55 else "⚠️" if r["winrate"] > 45 else "❌"
        report += (f"{emoji} *{r['symbol']}*\n"
                   f"   Сигналов: {r['total']} | WR: {r['winrate']}% | "
                   f"Avg PnL: {r['avg_pnl']:+.2f}%\n")

    avg_wr = sum(r["winrate"] for r in results) / len(results) if results else 0
    report += f"\n📈 Средний WinRate: *{avg_wr:.1f}%*"
    return report

# ============================================================
# PUMP BOT
# ============================================================
class PumpBot:
    def __init__(self):
        self.sent_signals: dict[str, float] = {}
        self.signals_this_hour: list[float] = []
        self.paused: bool = False
        self.scan_count: int = 0
        self.start_time: float = time.time()
        self.app: Application = (
            Application.builder().token(TELEGRAM_TOKEN).build()
        )
        init_db()
        self._register_commands()

    def _register_commands(self):
        self.app.add_handler(CommandHandler("status",   self.cmd_status))
        self.app.add_handler(CommandHandler("pause",    self.cmd_pause))
        self.app.add_handler(CommandHandler("resume",   self.cmd_resume))
        self.app.add_handler(CommandHandler("settings", self.cmd_settings))
        self.app.add_handler(CommandHandler("stats",    self.cmd_stats))
        self.app.add_handler(CommandHandler("help",     self.cmd_help))

    # ── helpers ──────────────────────────────────────────────
    def can_send(self, symbol: str) -> bool:
        now = time.time()
        if now - self.sent_signals.get(symbol, 0) < 3600:
            return False
        self.signals_this_hour = [t for t in self.signals_this_hour if now - t < 3600]
        if len(self.signals_this_hour) >= MAX_SIGNALS_PER_HOUR:
            return False
        return True

    async def send(self, msg: str, symbol: str = ""):
        try:
            await self.app.bot.send_message(
                chat_id=TELEGRAM_CHAT_ID,
                text=msg,
                parse_mode=ParseMode.MARKDOWN
            )
            if symbol:
                self.sent_signals[symbol] = time.time()
                self.signals_this_hour.append(time.time())
        except Exception as e:
            log.error(f"Telegram error: {e}")

    async def reply(self, update: Update, msg: str):
        await update.message.reply_text(msg, parse_mode=ParseMode.MARKDOWN)

    # ── команды ──────────────────────────────────────────────
    async def cmd_help(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE):
        await self.reply(update,
            "🤖 *Pump Bot — команды*\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            "/status   — текущий статус бота\n"
            "/pause    — приостановить сканирование\n"
            "/resume   — возобновить сканирование\n"
            "/settings — текущие настройки\n"
            "/stats    — статистика сигналов из БД\n"
            "/help     — это сообщение"
        )

    async def cmd_status(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE):
        uptime_min = int((time.time() - self.start_time) / 60)
        hours, mins = divmod(uptime_min, 60)
        signals_hour = len([t for t in self.signals_this_hour
                            if time.time() - t < 3600])
        state = "⏸ ПАУЗА" if self.paused else "✅ АКТИВЕН"
        await self.reply(update,
            f"📊 *Статус Pump Bot*\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"Состояние: *{state}*\n"
            f"Аптайм: `{hours}ч {mins}м`\n"
            f"Сканов: `{self.scan_count}`\n"
            f"Сигналов за час: `{signals_hour}/{MAX_SIGNALS_PER_HOUR}`\n"
            f"Интервал: `{SCAN_INTERVAL}с`"
        )

    async def cmd_pause(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE):
        if self.paused:
            await self.reply(update, "⚠️ Бот уже на паузе. Используй /resume чтобы возобновить.")
            return
        self.paused = True
        await self.reply(update,
            "⏸ *Сканирование приостановлено*\n"
            "Используй /resume чтобы возобновить."
        )

    async def cmd_resume(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE):
        if not self.paused:
            await self.reply(update, "✅ Бот уже активен.")
            return
        self.paused = False
        await self.reply(update,
            "▶️ *Сканирование возобновлено!*\n"
            f"Следующий скан через {SCAN_INTERVAL}с."
        )

    async def cmd_settings(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE):
        await self.reply(update,
            f"⚙️ *Текущие настройки*\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"MIN\\_SCORE: `{MIN_SCORE}` (минимальный балл)\n"
            f"SCAN\\_INTERVAL: `{SCAN_INTERVAL}с`\n"
            f"MIN\\_VOLUME: `${MIN_VOLUME_USDT:,.0f}`\n"
            f"MAX\\_SIGNALS/ЧАС: `{MAX_SIGNALS_PER_HOUR}`\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"_Чтобы изменить — правь bot.py и перезапусти_"
        )

    async def cmd_stats(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE):
        try:
            conn = sqlite3.connect(DB_PATH)
            c = conn.cursor()
            c.execute("SELECT COUNT(*) FROM signals")
            total = c.fetchone()[0]
            c.execute("SELECT COUNT(*) FROM signals WHERE result_pct > 0")
            wins = c.fetchone()[0]
            c.execute("SELECT COUNT(*) FROM signals WHERE result_pct < 0")
            losses = c.fetchone()[0]
            c.execute("SELECT AVG(result_pct) FROM signals WHERE result_pct IS NOT NULL")
            avg = c.fetchone()[0]
            c.execute("SELECT symbol, score FROM signals ORDER BY timestamp DESC LIMIT 1")
            last = c.fetchone()
            conn.close()

            winrate = round(wins / (wins + losses) * 100, 1) if (wins + losses) > 0 else 0
            avg_str = f"{avg:+.2f}%" if avg is not None else "N/A"
            last_str = f"`{last[0]}` (score {last[1]})" if last else "нет"

            await self.reply(update,
                f"📈 *Статистика сигналов*\n"
                f"━━━━━━━━━━━━━━━━━━━━\n"
                f"Всего сигналов: `{total}`\n"
                f"Выиграли: `{wins}` | Проиграли: `{losses}`\n"
                f"WinRate: `{winrate}%`\n"
                f"Avg PnL: `{avg_str}`\n"
                f"Последний: {last_str}"
            )
        except Exception as e:
            await self.reply(update, f"❌ Ошибка получения статистики: {e}")

    # ── основной цикл сканирования ────────────────────────────
    async def _scan_loop(self):
        await self.send(
            "✅ *Enhanced Pump Bot запущен!*\n"
            "📊 Индикаторы: Volume, OI, CVD, MACD, ATR, Whale, RSI, BB, EMA\n"
            "⏱ Сканирование каждые 60 сек...\n"
            "📋 Команды: /help"
        )

        async with aiohttp.ClientSession() as session:
            client = BinanceClient(session)

            tickers_init = await client.get_ticker_24h()
            top_symbols = sorted(
                [s for s, t in tickers_init.items()
                 if float(t.get("quoteVolume", 0)) >= MIN_VOLUME_USDT],
                key=lambda s: float(tickers_init[s].get("quoteVolume", 0)),
                reverse=True
            )[:30]

            bt_report = await run_backtest(client, top_symbols, top_n=15)
            await self.send(bt_report)

            while True:
                if self.paused:
                    await asyncio.sleep(5)
                    continue

                try:
                    self.scan_count += 1
                    log.info(f"Scan #{self.scan_count}")
                    tickers = await client.get_ticker_24h()

                    symbols = sorted(
                        [s for s, t in tickers.items()
                         if float(t.get("quoteVolume", 0)) >= MIN_VOLUME_USDT],
                        key=lambda s: float(tickers[s].get("quoteVolume", 0)),
                        reverse=True
                    )[:150]

                    tasks   = [analyze_coin(client, sym) for sym in symbols]
                    results = await asyncio.gather(*tasks)

                    for data in results:
                        if data is None: continue
                        if data["volume_spike"] < 100: continue
                        if data["oi_change"] < 1:      continue
                        if data["cvd"] < 0:            continue

                        fake, reason = is_fake_pump(data)
                        if fake:
                            log.info(f"Fake: {data['symbol']} — {reason}")
                            continue

                        score, details = calculate_score(data)
                        if score < MIN_SCORE: continue
                        if not self.can_send(data["symbol"]): continue

                        msg = format_signal(data, score, details)
                        await self.send(msg, data["symbol"])
                        save_signal(data, score)
                        await asyncio.sleep(1)

                except Exception as e:
                    log.error(f"Scan error: {e}")

                await asyncio.sleep(SCAN_INTERVAL)

    async def run(self):
        log.info("🚀 Enhanced Pump Bot started")
        await self.app.initialize()
        await self.app.start()
        await self.app.updater.start_polling(drop_pending_updates=True)
        log.info("✅ Command polling started")
        await self._scan_loop()

if __name__ == "__main__":
    asyncio.run(PumpBot().run())
