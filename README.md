# 🚀 Pump Signal Bot v2 — Полная инструкция

## Что нового в v2

- ✅ MACD индикатор
- ✅ ATR (адаптивные TP/SL на основе волатильности)
- ✅ Whale Pressure (давление китов по aggTrades)
- ✅ Volume Acceleration (ускорение объёма)
- ✅ Bollinger Bands Squeeze
- ✅ Бэктест при старте бота
- ✅ SQLite база данных (история сигналов)
- ✅ Веб-дашборд (http://localhost:8080)

---

## Шаг 1: Настрой бота

Открой `bot.py` и замени:

```python
TELEGRAM_TOKEN   = "ВАШ_ТОКЕН_БОТА"   # от @BotFather в Telegram
TELEGRAM_CHAT_ID = "ВАШ_CHAT_ID"      # от @userinfobot в Telegram
```

---

## Шаг 2: Установи зависимости

```bash
pip install -r requirements.txt
```

---

## Шаг 3: Запуск

### Запустить бота:
```bash
python bot.py
```

### Запустить дашборд (в отдельном окне терминала):
```bash
python dashboard.py
```
Открой браузер: **http://localhost:8080**

---

## Деплой на Railway (бесплатный хостинг 24/7)

### Шаг 1: GitHub
1. Зарегистрируйся на https://github.com
2. Создай новый репозиторий (New repository)
3. Загрузи все файлы (bot.py, dashboard.py, requirements.txt, Procfile)

Через терминал:
```bash
git init
git add .
git commit -m "pump bot"
git branch -M main
git remote add origin https://github.com/ТВО_ИМЯ/pump-bot.git
git push -u origin main
```

### Шаг 2: Railway
1. Зайди на https://railway.app
2. Нажми **"Start a New Project"**
3. Выбери **"Deploy from GitHub repo"**
4. Выбери свой репозиторий

### Шаг 3: Переменные окружения
В Railway → твой проект → **Variables** добавь:
```
TELEGRAM_TOKEN   = твой_токен
TELEGRAM_CHAT_ID = твой_chat_id
```

Затем в `bot.py` замени строки на:
```python
import os
TELEGRAM_TOKEN   = os.environ.get("TELEGRAM_TOKEN", "")
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "")
```

### Шаг 4: Deploy
Railway автоматически запустит бота. Бесплатный план даёт $5/мес кредитов — этого хватит.

---

## Альтернатива: Render.com

1. Зайди на https://render.com
2. New → **Background Worker**
3. Подключи GitHub репозиторий
4. Build Command: `pip install -r requirements.txt`
5. Start Command: `python bot.py`
6. Добавь переменные окружения

---

## Структура файлов

```
pump_bot_v2/
├── bot.py          — главный бот (сканер + сигналы)
├── dashboard.py    — веб-дашборд на порту 8080
├── requirements.txt
├── Procfile        — для Railway/Heroku
└── README.md
```

---

## Настройки в bot.py

```python
MIN_SCORE            = 65    # минимальный score (рекомендую 65-75)
SCAN_INTERVAL        = 60    # сканирование каждые N секунд
MIN_VOLUME_USDT      = 5_000_000  # минимум $5M объёма монеты
MAX_SIGNALS_PER_HOUR = 6     # максимум сигналов в час (антиспам)
```

---

## Как работает Score-система

| Индикатор | Макс баллов |
|-----------|-------------|
| Volume Spike | 20 |
| Open Interest | 20 |
| CVD | 15 |
| Funding Rate | 10 |
| MACD | 8 |
| RSI Recovery | 8 |
| Breakout | 10 |
| ATR | 5 |
| BB Squeeze | 5 |
| Order Book | 7 |
| Long/Short | 5 |
| Whale Pressure | 7 |
| EMA Trend | 5 |

**Интерпретация:**
- 0–40 = ❌ Пропускаем
- 40–60 = 👀 Наблюдаем
- 60–75 = 🟡 Средний
- 75–90 = 🟠 Сильный
- 90–100 = 🔥 Очень сильный

---

## ⚠️ ВАЖНО

- Это не финансовый совет
- Всегда ставь стоп-лосс
- Не вкладывай больше, чем готов потерять
- Сигнал — это только подсказка, не гарантия
