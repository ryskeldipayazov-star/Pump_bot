#!/usr/bin/env python3
"""
Веб-дашборд для Pump Bot — запускается отдельно: python dashboard.py
Открой браузер: http://localhost:5000
"""
from http.server import HTTPServer, BaseHTTPRequestHandler
import sqlite3, json, time
from datetime import datetime

DB_PATH = "signals.db"

def get_stats():
    try:
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()
        c.execute("SELECT COUNT(*) FROM signals")
        total = c.fetchone()[0]
        c.execute("SELECT COUNT(*) FROM signals WHERE result_pct > 0")
        wins = c.fetchone()[0]
        c.execute("SELECT AVG(result_pct) FROM signals WHERE result_pct IS NOT NULL")
        avg_pnl = c.fetchone()[0] or 0
        c.execute("SELECT * FROM signals ORDER BY timestamp DESC LIMIT 50")
        rows = c.fetchall()
        conn.close()
        return total, wins, avg_pnl, rows
    except:
        return 0, 0, 0, []

HTML = """<!DOCTYPE html>
<html lang="ru">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Pump Signal Bot Dashboard</title>
<style>
  @import url('https://fonts.googleapis.com/css2?family=JetBrains+Mono:wght@400;600;700&family=Space+Grotesk:wght@400;500;700&display=swap');

  :root {
    --bg: #0a0a0f;
    --surface: #111118;
    --border: #1e1e2e;
    --accent: #00ff87;
    --accent2: #ff6b35;
    --accent3: #7b61ff;
    --text: #e0e0f0;
    --muted: #5a5a7a;
    --win: #00ff87;
    --loss: #ff4466;
    --mid: #ffbb33;
  }

  * { margin:0; padding:0; box-sizing:border-box; }

  body {
    background: var(--bg);
    color: var(--text);
    font-family: 'Space Grotesk', sans-serif;
    min-height: 100vh;
    overflow-x: hidden;
  }

  /* Background grid */
  body::before {
    content: '';
    position: fixed;
    inset: 0;
    background-image:
      linear-gradient(rgba(0,255,135,0.03) 1px, transparent 1px),
      linear-gradient(90deg, rgba(0,255,135,0.03) 1px, transparent 1px);
    background-size: 40px 40px;
    pointer-events: none;
    z-index: 0;
  }

  .container { max-width: 1400px; margin: 0 auto; padding: 24px; position: relative; z-index: 1; }

  /* Header */
  header {
    display: flex;
    align-items: center;
    justify-content: space-between;
    margin-bottom: 32px;
    padding-bottom: 20px;
    border-bottom: 1px solid var(--border);
  }

  .logo {
    display: flex;
    align-items: center;
    gap: 12px;
  }

  .logo-icon {
    width: 42px; height: 42px;
    background: linear-gradient(135deg, var(--accent), var(--accent3));
    border-radius: 10px;
    display: flex; align-items: center; justify-content: center;
    font-size: 22px;
    box-shadow: 0 0 20px rgba(0,255,135,0.3);
  }

  h1 { font-size: 1.4rem; font-weight: 700; letter-spacing: -0.02em; }
  h1 span { color: var(--accent); }

  .live-badge {
    display: flex; align-items: center; gap: 8px;
    background: rgba(0,255,135,0.08);
    border: 1px solid rgba(0,255,135,0.2);
    padding: 6px 14px; border-radius: 20px;
    font-size: 0.8rem; font-weight: 600;
    color: var(--accent);
  }

  .pulse {
    width: 8px; height: 8px;
    background: var(--accent);
    border-radius: 50%;
    animation: pulse 1.5s infinite;
  }

  @keyframes pulse {
    0%, 100% { opacity: 1; transform: scale(1); }
    50% { opacity: 0.4; transform: scale(0.8); }
  }

  /* Stats grid */
  .stats-grid {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(200px, 1fr));
    gap: 16px;
    margin-bottom: 28px;
  }

  .stat-card {
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 14px;
    padding: 20px;
    position: relative;
    overflow: hidden;
    transition: border-color 0.2s;
  }

  .stat-card:hover { border-color: var(--accent3); }

  .stat-card::before {
    content: '';
    position: absolute;
    top: 0; left: 0; right: 0;
    height: 2px;
    background: linear-gradient(90deg, var(--accent), var(--accent3));
    opacity: 0.6;
  }

  .stat-label {
    font-size: 0.75rem;
    color: var(--muted);
    text-transform: uppercase;
    letter-spacing: 0.08em;
    margin-bottom: 8px;
    font-family: 'JetBrains Mono', monospace;
  }

  .stat-value {
    font-size: 2rem;
    font-weight: 700;
    font-family: 'JetBrains Mono', monospace;
    line-height: 1;
  }

  .stat-value.green { color: var(--win); text-shadow: 0 0 20px rgba(0,255,135,0.4); }
  .stat-value.red   { color: var(--loss); }
  .stat-value.blue  { color: var(--accent3); }
  .stat-value.orange{ color: var(--accent2); }

  /* Table */
  .table-section {
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 14px;
    overflow: hidden;
  }

  .table-header {
    padding: 16px 20px;
    border-bottom: 1px solid var(--border);
    display: flex;
    justify-content: space-between;
    align-items: center;
  }

  .table-title { font-weight: 600; font-size: 0.95rem; }

  .refresh-btn {
    background: rgba(123,97,255,0.15);
    border: 1px solid rgba(123,97,255,0.3);
    color: var(--accent3);
    padding: 6px 14px; border-radius: 8px;
    cursor: pointer; font-size: 0.8rem;
    font-family: 'Space Grotesk', sans-serif;
    transition: all 0.2s;
  }
  .refresh-btn:hover { background: rgba(123,97,255,0.25); }

  table { width: 100%; border-collapse: collapse; }

  th {
    background: rgba(255,255,255,0.02);
    padding: 10px 16px;
    text-align: left;
    font-size: 0.72rem;
    color: var(--muted);
    text-transform: uppercase;
    letter-spacing: 0.06em;
    font-family: 'JetBrains Mono', monospace;
    border-bottom: 1px solid var(--border);
  }

  td {
    padding: 12px 16px;
    font-size: 0.85rem;
    border-bottom: 1px solid rgba(255,255,255,0.03);
    font-family: 'JetBrains Mono', monospace;
  }

  tr:hover td { background: rgba(255,255,255,0.02); }
  tr:last-child td { border-bottom: none; }

  .score-bar {
    display: flex; align-items: center; gap: 8px;
  }

  .bar {
    flex: 1; height: 4px;
    background: var(--border); border-radius: 2px; overflow: hidden;
    max-width: 80px;
  }

  .bar-fill {
    height: 100%; border-radius: 2px;
    transition: width 0.3s;
  }

  .score-high .bar-fill  { background: var(--win); }
  .score-mid  .bar-fill  { background: var(--mid); }
  .score-low  .bar-fill  { background: var(--loss); }

  .badge {
    display: inline-block; padding: 2px 8px;
    border-radius: 4px; font-size: 0.72rem; font-weight: 600;
  }

  .badge-green { background: rgba(0,255,135,0.12); color: var(--win); border: 1px solid rgba(0,255,135,0.2); }
  .badge-red   { background: rgba(255,68,102,0.12); color: var(--loss); border: 1px solid rgba(255,68,102,0.2); }
  .badge-mid   { background: rgba(255,187,51,0.12); color: var(--mid); border: 1px solid rgba(255,187,51,0.2); }
  .badge-gray  { background: rgba(90,90,122,0.15); color: var(--muted); border: 1px solid var(--border); }

  .sym { color: var(--accent); font-weight: 700; }

  .empty-state {
    text-align: center; padding: 60px 20px;
    color: var(--muted);
  }
  .empty-state .icon { font-size: 3rem; margin-bottom: 12px; }
  .empty-state p { font-size: 0.9rem; }

  footer {
    margin-top: 24px; text-align: center;
    color: var(--muted); font-size: 0.78rem;
  }
</style>
</head>
<body>
<div class="container">

  <header>
    <div class="logo">
      <div class="logo-icon">🚀</div>
      <div>
        <h1>Pump<span>Bot</span> Dashboard</h1>
        <div style="font-size:0.75rem;color:var(--muted);margin-top:2px">Binance Futures Scanner</div>
      </div>
    </div>
    <div class="live-badge">
      <div class="pulse"></div>
      LIVE
    </div>
  </header>

  <div class="stats-grid">
    <div class="stat-card">
      <div class="stat-label">Всего сигналов</div>
      <div class="stat-value blue">{total}</div>
    </div>
    <div class="stat-card">
      <div class="stat-label">Успешных</div>
      <div class="stat-value green">{wins}</div>
    </div>
    <div class="stat-card">
      <div class="stat-label">WinRate</div>
      <div class="stat-value {wr_color}">{winrate}%</div>
    </div>
    <div class="stat-card">
      <div class="stat-label">Avg PnL</div>
      <div class="stat-value {pnl_color}">{avg_pnl:+.2f}%</div>
    </div>
  </div>

  <div class="table-section">
    <div class="table-header">
      <div class="table-title">📋 Последние сигналы</div>
      <button class="refresh-btn" onclick="location.reload()">↻ Обновить</button>
    </div>
    {table_html}
  </div>

  <footer>
    Pump Bot Dashboard • Обновлено: {updated} • ⚠️ Не является финансовым советом
  </footer>

</div>
<script>
  // Автообновление каждые 30 сек
  setTimeout(() => location.reload(), 30000);
</script>
</body>
</html>"""

def build_table(rows):
    if not rows:
        return """<div class="empty-state">
            <div class="icon">📭</div>
            <p>Сигналов пока нет. Бот ещё не запущен или нет подходящих сигналов.</p>
        </div>"""

    html = """<table><thead><tr>
        <th>#</th><th>Монета</th><th>Score</th><th>Цена</th>
        <th>Volume</th><th>OI</th><th>RSI</th><th>Funding</th>
        <th>Результат</th><th>Время</th>
    </tr></thead><tbody>"""

    for row in rows:
        (rid, symbol, score, price, vol, oi, cvd, funding,
         rsi, macd_h, atr_pct, breakout, ts, result) = row

        sym = symbol.replace("USDT","")
        dt  = datetime.fromtimestamp(ts).strftime("%d.%m %H:%M")

        # Score bar
        if score >= 75:   sc = "score-high"
        elif score >= 60: sc = "score-mid"
        else:             sc = "score-low"

        score_html = f"""<div class="score-bar {sc}">
            <span>{score}</span>
            <div class="bar"><div class="bar-fill" style="width:{score}%"></div></div>
        </div>"""

        # Результат
        if result is None:
            res_html = '<span class="badge badge-gray">⏳ Ждём</span>'
        elif result > 0:
            res_html = f'<span class="badge badge-green">+{result:.2f}%</span>'
        else:
            res_html = f'<span class="badge badge-red">{result:.2f}%</span>'

        # Funding цвет
        fr = funding or 0
        fr_str = f"{fr*100:.3f}%"
        fr_class = "badge-red" if fr > 0.0005 else "badge-green"
        fr_html = f'<span class="badge {fr_class}">{fr_str}</span>'

        html += f"""<tr>
            <td style="color:var(--muted)">{rid}</td>
            <td><span class="sym">{sym}</span></td>
            <td>{score_html}</td>
            <td>${price:.6g}</td>
            <td style="color:var(--accent2)">{vol:+.0f}%</td>
            <td style="color:var(--accent3)">{oi:+.1f}%</td>
            <td>{rsi:.0f}</td>
            <td>{fr_html}</td>
            <td>{res_html}</td>
            <td style="color:var(--muted)">{dt}</td>
        </tr>"""

    html += "</tbody></table>"
    return html

class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args): pass  # тихий режим

    def do_GET(self):
        if self.path not in ("/", ""):
            self.send_response(404)
            self.end_headers()
            return
        total, wins, avg_pnl, rows = get_stats()
        losses = total - wins
        winrate = round(wins / total * 100, 1) if total > 0 else 0

        wr_color  = "green" if winrate > 55 else "orange" if winrate > 45 else "red"
        pnl_color = "green" if avg_pnl > 0 else "red"
        updated   = datetime.now().strftime("%H:%M:%S")

        page = HTML.format(
            total=total, wins=wins, winrate=winrate,
            avg_pnl=avg_pnl, wr_color=wr_color, pnl_color=pnl_color,
            table_html=build_table(rows), updated=updated
        )

        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(page.encode("utf-8"))

if __name__ == "__main__":
    import os
    port = int(os.environ.get("PORT", 5000))
    print(f"✅ Dashboard запущен: http://localhost:{port}")
    print("Нажми Ctrl+C чтобы остановить")
    HTTPServer(("0.0.0.0", port), Handler).serve_forever()
