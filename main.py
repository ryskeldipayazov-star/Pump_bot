import os
import threading
import subprocess
from http.server import HTTPServer, BaseHTTPRequestHandler

os.environ["LD_LIBRARY_PATH"] = (
    "/nix/store/bmi5znnqk4kg2grkrhk6py0irc8phf6l-gcc-14.2.1.20250322-lib/lib"
)

VENV_PYTHON = "/home/runner/workspace/venv/bin/python"


def run_bot():
    subprocess.run([VENV_PYTHON, "bot.py"], env=os.environ)


class KeepAliveHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(b"""
        <html><body style="background:#0a0a0f;color:#00ff87;font-family:monospace;
        display:flex;align-items:center;justify-content:center;height:100vh;margin:0;">
        <div style="text-align:center">
          <div style="font-size:3rem">&#x1F680;</div>
          <h2>Pump Bot is running</h2>
          <p style="color:#5a5a7a">Scanning Binance Futures every 60s</p>
        </div>
        </body></html>
        """)


if __name__ == "__main__":
    bot_thread = threading.Thread(target=run_bot, daemon=True)
    bot_thread.start()
    print("✅ Bot started in background")
    print("✅ Keep-alive server on port 5000")
    HTTPServer(("0.0.0.0", 5000), KeepAliveHandler).serve_forever()
