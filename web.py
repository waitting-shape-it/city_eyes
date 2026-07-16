# -*- coding: utf-8 -*-
"""
城市之眼 Web 监控界面
独立运行：python web_server.py
或在主程序中调用 start_web_server() 在线程中启动
"""

import os
import json
from flask import Flask, render_template_string, jsonify

RECORDS_FILE = 'records.json'
IMAGE_DIR = 'static/images'

app = Flask(__name__)

# ================= 响应式 HTML 页面 =================
HTML_TEMPLATE = '''
<!DOCTYPE html>
<html>
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>城市之眼 - 鸣笛抓拍</title>
    <style>
        body { font-family: Arial, sans-serif; margin: 20px; background: #f5f5f5; }
        h1 { color: #333; }
        .record { background: white; border-radius: 8px; padding: 15px; margin-bottom: 15px; box-shadow: 0 2px 4px rgba(0,0,0,0.1); }
        .record img { max-width: 100%; height: auto; border-radius: 4px; }
        .info { display: flex; justify-content: space-between; margin-top: 10px; color: #666; }
        .plate { font-size: 1.5em; font-weight: bold; color: #d32f2f; }
    </style>
</head>
<body>
    <h1>🚗 城市之眼 - 违法鸣笛抓拍记录</h1>
    <div id="records"></div>
    <script>
        async function loadRecords() {
            const res = await fetch('/api/records');
            const records = await res.json();
            const div = document.getElementById('records');
            div.innerHTML = records.map(r => `
                <div class="record">
                    <img src="/static/images/${r.image}" alt="抓拍图片">
                    <div class="info">
                        <span>${r.time}</span>
                        <span>声源角度: ${r.angle}°</span>
                    </div>
                    <div class="plate">${r.plate}</div>
                </div>
            `).join('');
        }
        loadRecords();
        setInterval(loadRecords, 5000);
    </script>
</body>
</html>
'''

@app.route('/')
def index():
    return render_template_string(HTML_TEMPLATE)

@app.route('/api/records')
def api_records():
    if os.path.exists(RECORDS_FILE):
        with open(RECORDS_FILE, 'r', encoding='utf-8') as f:
            return jsonify(json.load(f))
    return jsonify([])

def start_web_server(host='0.0.0.0', port=5000):
    """启动 Web 服务（阻塞模式）"""
    print(f"[Web] 监控界面已启动: http://{host}:{port}")
    app.run(host=host, port=port, debug=False)

def run_web_thread():
    """以守护线程方式启动 Web 服务"""
    import threading
    t = threading.Thread(target=start_web_server, daemon=True)
    t.start()
    return t

if __name__ == '__main__':
    # 确保图片目录存在
    os.makedirs(IMAGE_DIR, exist_ok=True)
    start_web_server()