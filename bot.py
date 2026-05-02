from __future__ import annotations

import asyncio
import logging
import time
import sqlite3
import os
from datetime import datetime, timezone
import aiohttp
import pandas as pd
import numpy as np
from telegram import Update
from telegram.constants import ParseMode
from telegram.ext import Application, CommandHandler, ContextTypes

# ============================================================
# НАСТРОЙКИ
# ============================================================
TELEGRAM_TOKEN    = os.environ.get("TELEGRAM_TOKEN",   "8658848738:AAEXHEHy8wdYsGZcDgIql2b3peG1QnOXw7Y")
TELEGRAM_CHAT_ID  = os.environ.get("TELEGRAM_CHAT_ID", "5890423997")

MIN_SCORE_PUMP    = 45   # минимальный балл для PUMP сигнала
MIN_SCORE_DUMP    = 45   # минимальный балл для DUMP сигнала
SCAN_INTERVAL     = 45   # секунд между сканами
MIN_VOLUME_USDT   = 3_000_000   # минимальный объём за 24ч
MAX_SIGNALS_PER_HOUR = 20       # максимум сигналов в час
COOLDOWN_PER_COIN = 1800        # не повторять монету раньше чем через 30 минут
TOP_COINS         = 60          # сколько монет сканировать
DB_PATH           = "signals.db"

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger(__name__)

BASE_FAPI = "https://fapi.binance.com"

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
            direction   TEXT,
            score       INTEGER,
            price       REAL,
            volume_spike REAL,
            oi_change   REAL,
            cvd         REAL,
            rsi         REAL,
            timestamp   INTEGER
        )
    """)
    conn.commit()
    conn.close()

def save_signal(symbol: str, direction: str, score: int, data: dict):
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("""
        INSERT INTO signals (symbol,direction,score,price,volume_spike,oi_change,cvd,rsi,timestamp)
        VALUES (?,?,?,?,?,?,?,?,?)
    """, (symbol, direction, score, data.get("price", 0),
          data.get("volume_spike", 0), data.get("oi_change", 0),
          data.get("cvd", 0), data.get("rsi", 50), int(time.time())))
    conn.commit()
    conn.close()

# ============================================================
# BINANCE CLIENT
# ============================================================
class BinanceClient:
    def __init__(self, session: aiohttp.ClientSession):
        self.s = session

    async def _get(self, url, params=None):
        try:
            async with self.s.get(url, params=params,
                                  timeout=aiohttp.ClientTimeout(total=8)) as r:
                if r.status == 200:
                    return await r.json()
        except Exception as e:
            log.debug(f"Request failed {url}: {e}")
        return None

    async def get_ticker_24h(self):
        data = await self._get(f"{BASE_FAPI}/fapi/v1/ticker/24hr")
        return {d["symbol"]: d for d in data} if data else {}

    async def get_klines(self, symbol, interval="5m", limit=100):
        data = await self._get(f"{BASE_FAPI}/fapi/v1/klines",
                               {"symbol": symbol, "interval": interval, "limit": limit})
        if not data:
            return None
        df = pd.DataFrame(data, columns=[
            "open_time","open","high","low","close","volume",
            "close_time","quote_vol","trades","taker_buy_base",
            "taker_buy_quote","ignore"])
        for col in ["open","high","low","close","volume","taker_buy_base","taker_buy_quote"]:
            df[col] = df[col].astype(float)
        return df

    async def get_oi_history(self, symbol, period="5m", limit=12):
        data = await self._get(f"{BASE_FAPI}/futures/data/openInterestHist",
                               {"symbol": symbol, "period": period, "limit": limit})
        return data if data else []

    async def get_funding_rate(self, symbol):
        data = await self._get(f"{BASE_FAPI}/fapi/v1/fundingRate",
                               {"symbol": symbol, "limit": 1})
        if data:
            return float(data[-1]["fundingRate"])
        return 0.0

    async def get_orderbook(self, symbol, limit=20):
        return await self._get(f"{BASE_FAPI}/fapi/v1/depth",
                               {"symbol": symbol, "limit": limit})

# ============================================================
# ИНДИКАТОРЫ
# ============================================================
def calc_rsi(closes: list, period: int = 14) -> float:
    s = pd.Series(closes)
    delta = s.diff()
    gain = delta.clip(lower=0).rolling(period).mean()
    loss = (-delta.clip(upper=0)).rolling(period).mean()
    rs = gain / (loss + 1e-10)
    return float((100 - 100 / (1 + rs)).iloc[-1])

def calc_ema(closes: list, period: int) -> float:
    return float(pd.Series(closes).ewm(span=period, adjust=False).mean().iloc[-1])

def calc_macd(closes: list):
    s = pd.Series(closes)
    fast = s.ewm(span=12, adjust=False).mean()
    slow = s.ewm(span=26, adjust=False).mean()
    macd = fast - slow
    signal = macd.ewm(span=9, adjust=False).mean()
    hist = macd - signal
    return float(hist.iloc[-1]), float(hist.iloc[-2])

def calc_atr(df: pd.DataFrame, period: int = 14) -> float:
    high, low, prev_close = df["high"], df["low"], df["close"].shift(1)
    tr = pd.concat([high - low, (high - prev_close).abs(), (low - prev_close).abs()], axis=1).max(axis=1)
    atr = float(tr.rolling(period).mean().iloc[-1])
    return atr / df["close"].iloc[-1] * 100

def calc_cvd(df: pd.DataFrame) -> float:
    delta = df["taker_buy_base"] - (df["volume"] - df["taker_buy_base"])
    return float(delta.sum())

def calc_cvd_trend(df: pd.DataFrame) -> str:
    """Последние 3 свечи CVD растёт или падает"""
    deltas = (df["taker_buy_base"] - (df["volume"] - df["taker_buy_base"])).tolist()
    last3 = deltas[-3:]
    if last3[-1] > last3[-2] > last3[-3]:
        return "growing"
    if last3[-1] < last3[-2] < last3[-3]:
        return "falling"
    return "flat"

def calc_volume_spike(df: pd.DataFrame, lookback: int = 20) -> float:
    avg = df["volume"].iloc[-lookback-1:-1].mean()
    cur = df["volume"].iloc[-1]
    if avg == 0:
        return 0.0
    return float((cur - avg) / avg * 100)

def calc_oi_change(oi_history: list) -> tuple[float, float, float]:
    """
    Возвращает (oi_5m, oi_15m, oi_60m):
    oi_5m  — изменение за последние 5 минут (1 свеча)
    oi_15m — изменение за последние 15 минут (3 свечи)
    oi_60m — изменение за последние 60 минут (всё)
    """
    if len(oi_history) < 2:
        return 0.0, 0.0, 0.0
    try:
        def pct(old_val, new_val):
            return float((new_val - old_val) / old_val * 100) if old_val else 0.0

        newest = float(oi_history[-1]["sumOpenInterest"])
        prev1  = float(oi_history[-2]["sumOpenInterest"])
        prev3  = float(oi_history[-4]["sumOpenInterest"]) if len(oi_history) >= 4 else prev1
        oldest = float(oi_history[0]["sumOpenInterest"])

        return pct(prev1, newest), pct(prev3, newest), pct(oldest, newest)
    except:
        return 0.0, 0.0, 0.0

def calc_ob_pressure(orderbook) -> float:
    """> 0 = давление покупателей, < 0 = продавцов"""
    if not orderbook:
        return 0.0
    bids = sum(float(b[1]) for b in orderbook.get("bids", [])[:15])
    asks = sum(float(a[1]) for a in orderbook.get("asks", [])[:15])
    total = bids + asks
    return float((bids - asks) / total) if total else 0.0

def calc_price_change(df: pd.DataFrame, candles: int = 3) -> float:
    """Изменение цены за последние N свечей в %"""
    old = df["close"].iloc[-candles - 1]
    new = df["close"].iloc[-1]
    return float((new - old) / old * 100) if old else 0.0

def check_breakout(df: pd.DataFrame, lookback: int = 20) -> bool:
    recent_high = df["high"].iloc[-lookback-1:-1].max()
    return bool(df["close"].iloc[-1] > recent_high)

def check_breakdown(df: pd.DataFrame, lookback: int = 20) -> bool:
    recent_low = df["low"].iloc[-lookback-1:-1].min()
    return bool(df["close"].iloc[-1] < recent_low)

# ============================================================
# СКОРИНГ — PUMP (лонг)
# ============================================================
def score_pump(data: dict) -> tuple[int, list[str]]:
    score = 0
    reasons = []

    vs = data.get("volume_spike", 0)
    if vs > 200:   score += 25; reasons.append(f"📦 Объём +{vs:.0f}% 🔥🔥")
    elif vs > 100: score += 20; reasons.append(f"📦 Объём +{vs:.0f}% 🔥")
    elif vs > 50:  score += 12; reasons.append(f"📦 Объём +{vs:.0f}% ✅")
    elif vs > 20:  score += 5;  reasons.append(f"📦 Объём +{vs:.0f}%")

    oi5  = data.get("oi_5m",  0)
    oi15 = data.get("oi_15m", 0)
    oi60 = data.get("oi_60m", 0)
    # Спайк за 5 минут — самый важный сигнал
    if oi5 > 8:    score += 30; reasons.append(f"🔥 OI +{oi5:.1f}% за 5м — ВЗРЫВ!")
    elif oi5 > 4:  score += 22; reasons.append(f"📊 OI +{oi5:.1f}% за 5м 🔥")
    elif oi5 > 2:  score += 14; reasons.append(f"📊 OI +{oi5:.1f}% за 5м ✅")
    elif oi5 > 0:  score += 6;  reasons.append(f"📊 OI +{oi5:.1f}% за 5м")
    elif oi5 < -3: score -= 10; reasons.append(f"📊 OI {oi5:.1f}% за 5м ❌")
    # Тренд за 15 минут — подтверждение
    if oi15 > 5:   score += 10; reasons.append(f"📈 OI +{oi15:.1f}% за 15м ✅")
    elif oi15 > 2: score += 5;  reasons.append(f"📈 OI +{oi15:.1f}% за 15м")
    # Общий тренд за 60 минут
    if oi60 > 10:  score += 8;  reasons.append(f"📈 OI +{oi60:.1f}% за 60м (устойчивый рост)")
    elif oi60 < -5: score -= 5

    cvd = data.get("cvd", 0)
    cvd_trend = data.get("cvd_trend", "flat")
    if cvd > 0 and cvd_trend == "growing":
        score += 20; reasons.append("💚 CVD растёт 🔥")
    elif cvd > 0:
        score += 10; reasons.append("💚 CVD положительный ✅")
    else:
        score -= 5

    rsi = data.get("rsi", 50)
    if 40 <= rsi <= 65:
        score += 10; reasons.append(f"📈 RSI {rsi:.0f} — зона роста ✅")
    elif rsi < 35:
        score += 8;  reasons.append(f"📈 RSI {rsi:.0f} — перепродан, отскок?")
    elif rsi > 75:
        score -= 10; reasons.append(f"📈 RSI {rsi:.0f} — перекуплен ❌")

    mh, mh_prev = data.get("macd_hist", 0), data.get("macd_hist_prev", 0)
    if mh > 0 and mh > mh_prev:
        score += 10; reasons.append("📉 MACD bullish, гистограмма растёт ✅")
    elif mh > 0:
        score += 5;  reasons.append("📉 MACD bullish ✅")
    elif mh < 0:
        score -= 8

    price_ch = data.get("price_change_3", 0)
    if 0.5 < price_ch < 10:
        score += 8; reasons.append(f"🕯 Цена +{price_ch:.2f}% за 3 свечи ✅")
    elif price_ch > 10:
        score += 3; reasons.append(f"🕯 Цена +{price_ch:.2f}% (возможна коррекция)")

    ob = data.get("ob_pressure", 0)
    if ob > 0.15:  score += 10; reasons.append(f"📗 Стакан: покупатели {ob:.2f} 🔥")
    elif ob > 0.05: score += 5; reasons.append(f"📗 Стакан: покупатели {ob:.2f} ✅")
    elif ob < -0.1: score -= 8

    fr = data.get("funding_rate", 0)
    if -0.02 <= fr <= 0.05:
        score += 5; reasons.append(f"💰 Funding {fr*100:.3f}% ✅")
    elif fr > 0.1:
        score -= 10; reasons.append(f"💰 Funding {fr*100:.3f}% ❌ перегрет")

    if data.get("breakout", False):
        score += 12; reasons.append("🔔 Пробой максимума ✅")

    price = data.get("price", 0)
    ema20 = data.get("ema20", price)
    ema50 = data.get("ema50", price)
    if price > ema20 and price > ema50:
        score += 8; reasons.append("📊 Выше EMA20+50 ✅")
    elif price > ema20:
        score += 4

    return max(0, min(100, score)), reasons

# ============================================================
# СКОРИНГ — DUMP (шорт)
# ============================================================
def score_dump(data: dict) -> tuple[int, list[str]]:
    score = 0
    reasons = []

    vs = data.get("volume_spike", 0)
    if vs > 200:   score += 25; reasons.append(f"📦 Объём +{vs:.0f}% 🔥🔥")
    elif vs > 100: score += 20; reasons.append(f"📦 Объём +{vs:.0f}% 🔥")
    elif vs > 50:  score += 12; reasons.append(f"📦 Объём +{vs:.0f}% ✅")
    elif vs > 20:  score += 5;  reasons.append(f"📦 Объём +{vs:.0f}%")

    oi5  = data.get("oi_5m",  0)
    oi15 = data.get("oi_15m", 0)
    oi60 = data.get("oi_60m", 0)
    # Для дампа: резкий рост OI при падении цены = шорты заходят
    if oi5 > 8:    score += 25; reasons.append(f"🔥 OI +{oi5:.1f}% за 5м — шорты ломятся!")
    elif oi5 > 4:  score += 18; reasons.append(f"📊 OI +{oi5:.1f}% за 5м 🔥")
    elif oi5 > 2:  score += 10; reasons.append(f"📊 OI +{oi5:.1f}% за 5м ✅")
    elif oi5 > 0:  score += 4;  reasons.append(f"📊 OI +{oi5:.1f}% за 5м")
    # Падение OI = лонги закрываются = тоже дамп сигнал
    elif oi5 < -3: score += 8;  reasons.append(f"📊 OI {oi5:.1f}% за 5м (лонги выходят)")
    if oi15 > 5:   score += 8;  reasons.append(f"📈 OI +{oi15:.1f}% за 15м ✅")
    elif oi15 < -3: score += 5; reasons.append(f"📉 OI {oi15:.1f}% за 15м (позиции закрываются)")
    if oi60 < -8:  score += 8;  reasons.append(f"📉 OI {oi60:.1f}% за 60м (устойчивое падение)")

    cvd = data.get("cvd", 0)
    cvd_trend = data.get("cvd_trend", "flat")
    if cvd < 0 and cvd_trend == "falling":
        score += 20; reasons.append("🔴 CVD падает 🔥")
    elif cvd < 0:
        score += 10; reasons.append("🔴 CVD отрицательный ✅")
    else:
        score -= 5

    rsi = data.get("rsi", 50)
    if rsi > 70:
        score += 15; reasons.append(f"📉 RSI {rsi:.0f} — перекуплен 🔥")
    elif rsi > 60:
        score += 8;  reasons.append(f"📉 RSI {rsi:.0f} — повышен ✅")
    elif rsi < 35:
        score -= 8

    mh, mh_prev = data.get("macd_hist", 0), data.get("macd_hist_prev", 0)
    if mh < 0 and mh < mh_prev:
        score += 10; reasons.append("📉 MACD bearish, гистограмма падает ✅")
    elif mh < 0:
        score += 5;  reasons.append("📉 MACD bearish ✅")
    elif mh > 0:
        score -= 5

    price_ch = data.get("price_change_3", 0)
    if -10 < price_ch < -0.5:
        score += 8; reasons.append(f"🕯 Цена {price_ch:.2f}% за 3 свечи ✅")

    ob = data.get("ob_pressure", 0)
    if ob < -0.15:  score += 10; reasons.append(f"📕 Стакан: продавцы {ob:.2f} 🔥")
    elif ob < -0.05: score += 5; reasons.append(f"📕 Стакан: продавцы {ob:.2f} ✅")
    elif ob > 0.1:   score -= 8

    fr = data.get("funding_rate", 0)
    if fr > 0.08:
        score += 10; reasons.append(f"💰 Funding {fr*100:.3f}% — шорт-сквиз риск ✅")
    elif fr < -0.03:
        score += 5;  reasons.append(f"💰 Funding {fr*100:.3f}% — медвежий ✅")

    if data.get("breakdown", False):
        score += 12; reasons.append("🔔 Пробой минимума ✅")

    price = data.get("price", 0)
    ema20 = data.get("ema20", price)
    ema50 = data.get("ema50", price)
    if price < ema20 and price < ema50:
        score += 8; reasons.append("📊 Ниже EMA20+50 ✅")
    elif price < ema20:
        score += 4

    return max(0, min(100, score)), reasons

# ============================================================
# АНАЛИЗ МОНЕТЫ
# ============================================================
async def analyze_coin(client: BinanceClient, symbol: str) -> dict | None:
    try:
        df = await client.get_klines(symbol, "5m", 100)
        if df is None or len(df) < 50:
            return None

        closes = df["close"].tolist()
        price  = closes[-1]

        vol_spike   = calc_volume_spike(df)
        cvd         = calc_cvd(df)
        cvd_trend   = calc_cvd_trend(df)
        rsi         = calc_rsi(closes)
        ema20       = calc_ema(closes, 20)
        ema50       = calc_ema(closes, 50)
        macd_h, macd_h_prev = calc_macd(closes)
        atr_pct     = calc_atr(df)
        price_ch3   = calc_price_change(df, 3)
        breakout    = check_breakout(df, 20)
        breakdown   = check_breakdown(df, 20)

        oi_hist              = await client.get_oi_history(symbol, "5m", 12)
        oi_5m, oi_15m, oi_60m = calc_oi_change(oi_hist)

        funding     = await client.get_funding_rate(symbol)

        ob          = await client.get_orderbook(symbol)
        ob_pressure = calc_ob_pressure(ob)

        return {
            "symbol":        symbol,
            "price":         price,
            "volume_spike":  vol_spike,
            "cvd":           cvd,
            "cvd_trend":     cvd_trend,
            "oi_5m":         oi_5m,
            "oi_15m":        oi_15m,
            "oi_60m":        oi_60m,
            "funding_rate":  funding,
            "rsi":           rsi,
            "ema20":         ema20,
            "ema50":         ema50,
            "macd_hist":     macd_h,
            "macd_hist_prev":macd_h_prev,
            "atr_pct":       atr_pct,
            "price_change_3":price_ch3,
            "ob_pressure":   ob_pressure,
            "breakout":      breakout,
            "breakdown":     breakdown,
        }
    except Exception as e:
        log.debug(f"Error {symbol}: {e}")
        return None

# ============================================================
# ФОРМАТИРОВАНИЕ СИГНАЛОВ
# ============================================================
def format_pump(data: dict, score: int, reasons: list[str]) -> str:
    symbol = data["symbol"].replace("USDT", "")
    price  = data["price"]
    atr    = data.get("atr_pct", 2) / 100 * price
    tp1    = price * (1 + data.get("atr_pct", 2) / 100 * 1.5)
    tp2    = price * (1 + data.get("atr_pct", 2) / 100 * 3.0)
    sl     = price * (1 - data.get("atr_pct", 2) / 100 * 1.2)
    now    = datetime.now(timezone.utc).strftime("%H:%M UTC")

    if score >= 80:   strength = "🔥 ОЧЕНЬ СИЛЬНЫЙ"
    elif score >= 65: strength = "🟠 СИЛЬНЫЙ"
    else:             strength = "🟡 СРЕДНИЙ"

    reasons_text = "\n".join(f"  {r}" for r in reasons)

    oi5  = data.get("oi_5m",  0)
    oi15 = data.get("oi_15m", 0)
    oi60 = data.get("oi_60m", 0)
    oi_line = f"`{oi5:+.1f}%` / `{oi15:+.1f}%` / `{oi60:+.1f}%`"

    return (
        f"🚀 *PUMP СИГНАЛ* — *{symbol}/USDT*\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"💰 Цена: `${price:.6g}`\n"
        f"⏰ {now} | TF: 5m\n"
        f"⚡ Score: *{score}/100* {strength}\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"📊 OI (5м/15м/60м): {oi_line}\n"
        f"📋 *Причины сигнала:*\n{reasons_text}\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"🎯 *Цели:*\n"
        f"  TP1: `${tp1:.6g}`\n"
        f"  TP2: `${tp2:.6g}`\n"
        f"  SL:  `${sl:.6g}`\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"⚠️ _Не финансовый совет. DYOR._\n"
        f"#PUMP #{symbol}"
    )

def format_dump(data: dict, score: int, reasons: list[str]) -> str:
    symbol = data["symbol"].replace("USDT", "")
    price  = data["price"]
    tp1    = price * (1 - data.get("atr_pct", 2) / 100 * 1.5)
    tp2    = price * (1 - data.get("atr_pct", 2) / 100 * 3.0)
    sl     = price * (1 + data.get("atr_pct", 2) / 100 * 1.2)
    now    = datetime.now(timezone.utc).strftime("%H:%M UTC")

    if score >= 80:   strength = "🔥 ОЧЕНЬ СИЛЬНЫЙ"
    elif score >= 65: strength = "🟠 СИЛЬНЫЙ"
    else:             strength = "🟡 СРЕДНИЙ"

    reasons_text = "\n".join(f"  {r}" for r in reasons)

    oi5  = data.get("oi_5m",  0)
    oi15 = data.get("oi_15m", 0)
    oi60 = data.get("oi_60m", 0)
    oi_line = f"`{oi5:+.1f}%` / `{oi15:+.1f}%` / `{oi60:+.1f}%`"

    return (
        f"📉 *DUMP СИГНАЛ* — *{symbol}/USDT*\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"💰 Цена: `${price:.6g}`\n"
        f"⏰ {now} | TF: 5m\n"
        f"⚡ Score: *{score}/100* {strength}\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"📊 OI (5м/15м/60м): {oi_line}\n"
        f"📋 *Причины сигнала:*\n{reasons_text}\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"🎯 *Цели (шорт):*\n"
        f"  TP1: `${tp1:.6g}`\n"
        f"  TP2: `${tp2:.6g}`\n"
        f"  SL:  `${sl:.6g}`\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"⚠️ _Не финансовый совет. DYOR._\n"
        f"#DUMP #{symbol}"
    )

# ============================================================
# PUMP BOT
# ============================================================
class PumpBot:
    def __init__(self):
        self.sent_signals:       dict[str, float] = {}
        self.signals_this_hour:  list[float]      = []
        self.paused:             bool              = False
        self.scan_count:         int               = 0
        self.signals_count:      int               = 0
        self.start_time:         float             = time.time()
        self.app = Application.builder().token(TELEGRAM_TOKEN).build()
        init_db()
        self._register_commands()

    def _register_commands(self):
        self.app.add_handler(CommandHandler("help",     self.cmd_help))
        self.app.add_handler(CommandHandler("status",   self.cmd_status))
        self.app.add_handler(CommandHandler("pause",    self.cmd_pause))
        self.app.add_handler(CommandHandler("resume",   self.cmd_resume))
        self.app.add_handler(CommandHandler("settings", self.cmd_settings))
        self.app.add_handler(CommandHandler("stats",    self.cmd_stats))
        self.app.add_handler(CommandHandler("top",      self.cmd_top))

    # ─── helpers ─────────────────────────────────────────────
    def can_send(self, symbol: str) -> bool:
        now = time.time()
        if now - self.sent_signals.get(symbol, 0) < COOLDOWN_PER_COIN:
            return False
        self.signals_this_hour = [t for t in self.signals_this_hour if now - t < 3600]
        return len(self.signals_this_hour) < MAX_SIGNALS_PER_HOUR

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
                self.signals_count += 1
        except Exception as e:
            log.error(f"Telegram send error: {e}")

    async def reply(self, update: Update, msg: str):
        await update.message.reply_text(msg, parse_mode=ParseMode.MARKDOWN)

    # ─── команды ─────────────────────────────────────────────
    async def cmd_help(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE):
        await self.reply(update,
            "🤖 *Pump\\&Dump Bot — команды*\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            "/top      — топ\\-5 горячих монет прямо сейчас\n"
            "/status   — текущий статус бота\n"
            "/stats    — статистика всех сигналов\n"
            "/settings — текущие настройки\n"
            "/pause    — приостановить сканирование\n"
            "/resume   — возобновить сканирование\n"
            "/help     — это сообщение\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            "🔍 Сканирует топ\\-60 монет каждые 45с\n"
            "📊 TF: 5m | Сигналы: PUMP 🚀 и DUMP 📉\n"
            "📈 OI отслеживается за 5м / 15м / 60м"
        )

    async def cmd_status(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE):
        uptime_min = int((time.time() - self.start_time) / 60)
        h, m = divmod(uptime_min, 60)
        signals_h = len([t for t in self.signals_this_hour if time.time() - t < 3600])
        state = "⏸ ПАУЗА" if self.paused else "✅ АКТИВЕН"
        await self.reply(update,
            f"📊 *Статус Pump\\&Dump Bot*\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"Состояние: *{state}*\n"
            f"Аптайм: `{h}ч {m}м`\n"
            f"Сканов выполнено: `{self.scan_count}`\n"
            f"Сигналов отправлено: `{self.signals_count}`\n"
            f"Сигналов за час: `{signals_h}/{MAX_SIGNALS_PER_HOUR}`\n"
            f"Интервал скана: `{SCAN_INTERVAL}с`\n"
            f"Монет в скане: `{TOP_COINS}`"
        )

    async def cmd_pause(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE):
        if self.paused:
            await self.reply(update, "⚠️ Уже на паузе. /resume чтобы возобновить.")
            return
        self.paused = True
        await self.reply(update, "⏸ *Сканирование остановлено.*\n/resume — возобновить.")

    async def cmd_resume(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE):
        if not self.paused:
            await self.reply(update, "✅ Бот уже активен.")
            return
        self.paused = False
        await self.reply(update, f"▶️ *Сканирование возобновлено!*\nСледующий скан через {SCAN_INTERVAL}с.")

    async def cmd_settings(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE):
        await self.reply(update,
            f"⚙️ *Настройки*\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"MIN\\_SCORE\\_PUMP: `{MIN_SCORE_PUMP}`\n"
            f"MIN\\_SCORE\\_DUMP: `{MIN_SCORE_DUMP}`\n"
            f"SCAN\\_INTERVAL: `{SCAN_INTERVAL}с`\n"
            f"MIN\\_VOLUME: `${MIN_VOLUME_USDT:,.0f}`\n"
            f"COOLDOWN\\_COIN: `{COOLDOWN_PER_COIN//60}мин`\n"
            f"MAX\\_SIGNALS/ЧАС: `{MAX_SIGNALS_PER_HOUR}`\n"
            f"TOP\\_COINS: `{TOP_COINS}`"
        )

    async def cmd_stats(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE):
        try:
            conn = sqlite3.connect(DB_PATH)
            c = conn.cursor()
            c.execute("SELECT COUNT(*) FROM signals")
            total = c.fetchone()[0]
            c.execute("SELECT COUNT(*) FROM signals WHERE direction='PUMP'")
            pumps = c.fetchone()[0]
            c.execute("SELECT COUNT(*) FROM signals WHERE direction='DUMP'")
            dumps = c.fetchone()[0]
            c.execute("SELECT symbol, direction, score FROM signals ORDER BY id DESC LIMIT 5")
            last5 = c.fetchall()
            conn.close()

            last_text = "\n".join(
                f"  {'🚀' if d=='PUMP' else '📉'} {s} score={sc}"
                for s, d, sc in last5
            ) if last5 else "  нет"

            await self.reply(update,
                f"📈 *Статистика сигналов*\n"
                f"━━━━━━━━━━━━━━━━━━━━\n"
                f"Всего сигналов: `{total}`\n"
                f"🚀 PUMP: `{pumps}` | 📉 DUMP: `{dumps}`\n\n"
                f"*Последние 5:*\n{last_text}"
            )
        except Exception as e:
            await self.reply(update, f"❌ Ошибка: {e}")

    async def cmd_top(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE):
        await self.reply(update, "🔍 *Сканирую рынок, подожди ~10 сек...*")
        try:
            async with aiohttp.ClientSession() as session:
                client = BinanceClient(session)

                tickers = await client.get_ticker_24h()
                symbols = sorted(
                    [s for s, t in tickers.items()
                     if float(t.get("quoteVolume", 0)) >= MIN_VOLUME_USDT
                     and s.endswith("USDT")],
                    key=lambda s: float(tickers[s].get("quoteVolume", 0)),
                    reverse=True
                )[:TOP_COINS]

                # Анализируем батчами по 10
                results = []
                for i in range(0, len(symbols), 10):
                    batch = symbols[i:i+10]
                    batch_res = await asyncio.gather(
                        *[analyze_coin(client, sym) for sym in batch]
                    )
                    results.extend(batch_res)
                    await asyncio.sleep(0.5)

                # Считаем общий heat score для каждой монеты
                scored = []
                for data in results:
                    if data is None:
                        continue
                    ps, _ = score_pump(data)
                    ds, _ = score_dump(data)
                    best_score = max(ps, ds)
                    direction  = "🚀 PUMP" if ps >= ds else "📉 DUMP"
                    scored.append((best_score, direction, data))

                scored.sort(key=lambda x: x[0], reverse=True)
                top5 = scored[:5]

                now = datetime.now(timezone.utc).strftime("%H:%M UTC")
                lines = [f"🔥 *Топ-5 горячих монет* | {now}\n━━━━━━━━━━━━━━━━━━━━"]

                for rank, (sc, direction, d) in enumerate(top5, 1):
                    sym    = d["symbol"].replace("USDT", "")
                    vs     = d.get("volume_spike", 0)
                    oi5    = d.get("oi_5m", 0)
                    rsi    = d.get("rsi", 50)
                    cvd_tr = d.get("cvd_trend", "flat")
                    cvd_em = "↑" if cvd_tr == "growing" else ("↓" if cvd_tr == "falling" else "→")

                    # Полоска силы сигнала
                    bars = "█" * (sc // 10) + "░" * (10 - sc // 10)

                    lines.append(
                        f"\n*{rank}. {sym}/USDT* {direction}\n"
                        f"  Score: `{sc}/100` `{bars}`\n"
                        f"  Объём: `+{vs:.0f}%` | OI 5м: `{oi5:+.1f}%`\n"
                        f"  RSI: `{rsi:.0f}` | CVD: `{cvd_em}`\n"
                        f"  Цена: `${d['price']:.6g}`"
                    )

                lines.append("\n━━━━━━━━━━━━━━━━━━━━\n_/top — обновить в любой момент_")
                await self.reply(update, "\n".join(lines))

        except Exception as e:
            await self.reply(update, f"❌ Ошибка при сканировании: {e}")

    # ─── основной цикл ───────────────────────────────────────
    async def _scan_loop(self):
        await self.send(
            "✅ *Pump\\&Dump Bot запущен!*\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            f"📊 TF: 5m | Топ-{TOP_COINS} монет\n"
            f"🚀 Ловлю PUMP и 📉 DUMP\n"
            f"⏱ Скан каждые {SCAN_INTERVAL}с\n"
            "📋 /help — список команд"
        )

        async with aiohttp.ClientSession() as session:
            client = BinanceClient(session)

            while True:
                if self.paused:
                    await asyncio.sleep(5)
                    continue

                try:
                    self.scan_count += 1
                    log.info(f"Scan #{self.scan_count}")

                    tickers = await client.get_ticker_24h()

                    # Топ монеты по объёму, отсеиваем мусор
                    symbols = sorted(
                        [s for s, t in tickers.items()
                         if float(t.get("quoteVolume", 0)) >= MIN_VOLUME_USDT
                         and s.endswith("USDT")],
                        key=lambda s: float(tickers[s].get("quoteVolume", 0)),
                        reverse=True
                    )[:TOP_COINS]

                    log.info(f"Scanning {len(symbols)} symbols...")

                    # Анализ батчами по 10 чтобы не перегружать API
                    results = []
                    for i in range(0, len(symbols), 10):
                        batch = symbols[i:i+10]
                        batch_results = await asyncio.gather(
                            *[analyze_coin(client, sym) for sym in batch]
                        )
                        results.extend(batch_results)
                        await asyncio.sleep(0.5)

                    pump_signals = []
                    dump_signals = []

                    for data in results:
                        if data is None:
                            continue
                        if not self.can_send(data["symbol"]):
                            continue

                        vs = data.get("volume_spike", 0)

                        # Проверяем PUMP
                        pump_score, pump_reasons = score_pump(data)
                        if pump_score >= MIN_SCORE_PUMP and vs > 20:
                            pump_signals.append((pump_score, data, pump_reasons))

                        # Проверяем DUMP
                        dump_score, dump_reasons = score_dump(data)
                        if dump_score >= MIN_SCORE_DUMP and vs > 20:
                            dump_signals.append((dump_score, data, dump_reasons))

                    # Сортируем по score, берём лучшие
                    pump_signals.sort(key=lambda x: x[0], reverse=True)
                    dump_signals.sort(key=lambda x: x[0], reverse=True)

                    sent_this_scan = set()

                    for sc, data, reasons in pump_signals[:3]:
                        sym = data["symbol"]
                        if sym in sent_this_scan:
                            continue
                        if not self.can_send(sym):
                            continue
                        msg = format_pump(data, sc, reasons)
                        await self.send(msg, sym)
                        save_signal(sym, "PUMP", sc, data)
                        sent_this_scan.add(sym)
                        log.info(f"PUMP signal: {sym} score={sc}")
                        await asyncio.sleep(1)

                    for sc, data, reasons in dump_signals[:3]:
                        sym = data["symbol"]
                        if sym in sent_this_scan:
                            continue
                        if not self.can_send(sym):
                            continue
                        msg = format_dump(data, sc, reasons)
                        await self.send(msg, sym)
                        save_signal(sym, "DUMP", sc, data)
                        sent_this_scan.add(sym)
                        log.info(f"DUMP signal: {sym} score={sc}")
                        await asyncio.sleep(1)

                    if not pump_signals and not dump_signals:
                        log.info("No signals this scan.")

                except Exception as e:
                    log.error(f"Scan error: {e}", exc_info=True)

                await asyncio.sleep(SCAN_INTERVAL)

    async def run(self):
        log.info("🚀 Pump&Dump Bot starting...")
        await self.app.initialize()
        await self.app.start()
        await self.app.updater.start_polling(drop_pending_updates=True)
        log.info("✅ Command polling started")
        await self._scan_loop()


if __name__ == "__main__":
    asyncio.run(PumpBot().run())
