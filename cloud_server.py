#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
城市之眼 - 云端管理中心
"""
from flask import Flask, request, jsonify, render_template_string
import os, base64, json, time
from datetime import datetime

app = Flask(__name__)

UPLOAD_FOLDER = 'static/cloud_images'
DATA_FILE = 'cloud_records.json'
os.makedirs(UPLOAD_FOLDER, exist_ok=True)

device_status = {}

@app.route('/api/v1/heartbeat', methods=['POST'])
def receive_heartbeat():
    data = request.json
    device_id = data.get("device_id", "Unknown")
    device_status[device_id] = {
        "last_seen": datetime.now().strftime("%H:%M:%S"),
        "status": "在线",
        "load": data.get("load", "N/A")
    }
    return jsonify({"status": "received"})

@app.route('/api/v1/report', methods=['POST'])
def receive_report():
    data = request.json
    try:
        img_data = base64.b64decode(data['image_data'])
        filename = f"cloud_{int(time.time())}.jpg"
        filepath = os.path.join(UPLOAD_FOLDER, filename)
        with open(filepath, "wb") as f:
            f.write(img_data)
        
        record = {
            "device_id": data.get("device_id"),
            "time": data.get("timestamp") or datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "plate": data.get("plate"),
            "angle": data.get("angle"),
            "image": filename,
            "location": data.get("location", "未定路口")
        }
        
        records = []
        if os.path.exists(DATA_FILE):
            with open(DATA_FILE, 'r') as f:
                records = json.load(f)
        records.insert(0, record)
        with open(DATA_FILE, 'w') as f:
            json.dump(records[:100], f)
        
        print(f"[*] 收到来自 {record['device_id']} 的抓拍：{record['plate']}")
        return jsonify({"status": "success", "id": filename})
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)}), 500

@app.route('/')
def dashboard():
    records = []
    if os.path.exists(DATA_FILE):
        with open(DATA_FILE, 'r') as f:
            records = json.load(f)
    
    html = '''
    <!DOCTYPE html>
    <html>
    <head>
        <meta charset="UTF-8">
        <title>城市之眼 - 云端总控中心</title>
        <script src="https://cdn.bootcdn.net/ajax/libs/echarts/5.4.2/echarts.min.js"></script>
        <link href="https://cdn.bootcdn.net/ajax/libs/bootstrap/5.1.3/css/bootstrap.min.css" rel="stylesheet">
        <style>
            body { background: #0b1a3a; color: #fff; }
            .card { background: #162a5b; border: 1px solid #2a4b8d; margin-bottom: 20px; }
            .header { padding: 20px; text-align: center; background: linear-gradient(to bottom, #162a5b, #0b1a3a); border-bottom: 2px solid #00c2ff; }
            .plate-badge { background: #ff4d4f; padding: 2px 8px; border-radius: 4px; font-weight: bold; }
        </style>
    </head>
    <body>
        <div class="header"><h1>🚦 城市之眼 - 智慧交通云端管控平台</h1></div>
        <div class="container-fluid mt-4">
            <div class="row">
                <div class="col-md-4">
                    <div class="card p-3">
                        <h5>📡 节点状态</h5>
                        <ul class="list-unstyled">
                            {% for id, info in device_status.items() %}
                            <li>节点: {{id}} | 状态: <span class="text-success">{{info.status}}</span> | 更新: {{info.last_seen}}</li>
                            {% endfor %}
                        </ul>
                    </div>
                    <div class="card p-3">
                        <h5>📈 违章趋势分析</h5>
                        <div id="chart" style="width: 100%; height: 300px;"></div>
                    </div>
                </div>
                <div class="col-md-8">
                    <div class="card p-3">
                        <h5>📸 实时抓拍流</h5>
                        <div class="row">
                            {% for r in records %}
                            <div class="col-md-4 mb-3">
                                <div class="card bg-dark border-0">
                                    <img src="/static/cloud_images/{{r.image}}" class="card-img-top" style="height:150px; object-fit: cover;">
                                    <div class="card-body p-2">
                                        <small>{{r.time}}</small><br>
                                        <span class="plate-badge">{{r.plate}}</span>
                                        <small class="float-end">角度: {{r.angle}}°</small>
                                    </div>
                                </div>
                            </div>
                            {% endfor %}
                        </div>
                    </div>
                </div>
            </div>
        </div>
        <script>
            var chartDom = document.getElementById('chart');
            var myChart = echarts.init(chartDom, 'dark');
            myChart.setOption({
                backgroundColor: 'transparent',
                xAxis: { type: 'category', data: ['08:00', '10:00', '12:00', '14:00', '16:00', '18:00'] },
                yAxis: { type: 'value' },
                series: [{ data: [12, 18, 5, 23, 14, 30], type: 'line', smooth: true, color: '#00c2ff' }]
            });
            setTimeout(() => { location.reload(); }, 5000);
        </script>
    </body>
    </html>
    '''
    return render_template_string(html, records=records, device_status=device_status)

if __name__ == '__main__':
    # 云端需要监听所有地址，以便边缘端能访问
    app.run(host='0.0.0.0', port=8081, debug=True)