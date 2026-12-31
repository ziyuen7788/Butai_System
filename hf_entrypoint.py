import os
import asyncio
import runpy
from threading import Thread
from http.server import HTTPServer, BaseHTTPRequestHandler

class HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-type", "text/plain; charset=utf-8")
        self.end_headers()
        self.wfile.write(b"ButaiBot Container Running")

    def log_message(self, format, *args):
        pass  # 靜音 HTTP 訪問日誌，保持原本 Bot 的 console 乾淨

def run_health_server():
    port = int(os.environ.get("PORT", 7860))
    server = HTTPServer(("0.0.0.0", port), HealthHandler)
    server.serve_forever()

if __name__ == "__main__":
    # 1. 在背景執行緒啟動極簡健康檢查網頁（不影響原本的 uvloop 與 asyncio）
    Thread(target=run_health_server, daemon=True).start()
    
    # 2. 原封不動執行你原本的 main.py
    runpy.run_path("main.py", run_name="__main__")
