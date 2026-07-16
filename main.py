#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
城市之眼 - 鸣笛抓拍系统（HyperLPR3 修复版 + 严格匹配）
摄像头：不指定 FOURCC，与队友成功脚本一致
识别：HyperLPR3 直接调用，已验证可正常检测
其他：声源联动（严格匹配，无 fallback）、安全退出、从核降级、角度卡死检测
新增：打印声源/车牌坐标、距离等调试信息
"""

import json, time, threading, os, sys, signal
import cv2, numpy as np
from datetime import datetime
import hyperlpr3 as lpr3
import requests, base64
import pyaudio

# ----- 抑制 ALSA 噪音 -----
import io
class StderrFilter(io.StringIO):
    def write(self, msg):
        if not any(kw in msg for kw in ['ALSA lib', 'JackShm', 'jack server', 'Expression', 'Cannot connect']):
            sys.__stderr__.write(msg)
sys.stderr = StderrFilter()
# ----- 结束 -----

from horn_ai import predict_horn
from bridge_example import call_secondary_fft
from sound_localizer import SoundLocalizer

os.environ["ORT_DISABLE_THREAD_AFFINITY"] = "1"
os.environ["OMP_NUM_THREADS"] = "2"
os.environ["OPENBLAS_NUM_THREADS"] = "1"
os.environ["MKL_NUM_THREADS"] = "1"
import warnings
warnings.filterwarnings("ignore", category=UserWarning)

# ================= 安全退出 =================
EXIT_FLAG_FILE = "/tmp/cityeye_exit"

def graceful_exit(signum, frame):
    global camera_cap, stream, pa
    print("\n[INFO] 安全退出...")
    try: localizer.stop()
    except: pass
    try:
        if stream and stream.is_active():
            stream.stop_stream()
            stream.close()
    except: pass
    try:
        if pa:
            pa.terminate()
    except: pass
    try:
        if camera_cap and camera_cap.isOpened():
            camera_cap.release()
    except: pass
    if os.path.exists(EXIT_FLAG_FILE):
        os.remove(EXIT_FLAG_FILE)
    sys.exit(0)

signal.signal(signal.SIGTERM, graceful_exit)
signal.signal(signal.SIGINT, graceful_exit)

# ================= 配置 =================
CAMERA_DEVICE = "/dev/video0"
IMG_WIDTH, IMG_HEIGHT = 1920, 1080

AUDIO_DEVICE_SR = 48000
AUDIO_TARGET_SR = 16000
AUDIO_CHUNK_DURATION = 1.0
AUDIO_BUFFER_DURATION = 2.0
SOUND_CONFIRM_ENABLED = True
RECORDS_FILE = '/home/user/main/records.json'
IMAGE_DIR = '/home/user/main/static/images'
os.makedirs(IMAGE_DIR, exist_ok=True)

FFT_THRESHOLD = 0.12
FALLBACK_ENERGY = 0.1

localizer = SoundLocalizer(angle_smoothing=0.6)
CAMERA_HORIZONTAL_FOV = 180.0
CAMERA_CENTER_ANGLE = 180.0

CLOUD_SERVER_API = "http://10.227.35.139:8081/api/v1"
DEVICE_ID = "FT_EYE_001"

MATCH_THRESHOLD = 400          # 声源联动距离阈值（像素）

# 从核通信降级参数
FFT_MAX_FAIL = 5
fft_fail_count = 0
fft_degraded = False

# 声源角度卡死检测参数
ANGLE_STUCK_TIMEOUT = 15        # 秒
last_angle = None
last_angle_time = time.time()

# 全局资源对象
camera_cap = None
stream = None
pa = None
target_idx = None

# ================= 角度映射 =================
def angle_to_pixel_x(angle, img_width):
    if img_width <= 0:
        return 0
    diff = ((angle - CAMERA_CENTER_ANGLE + 180) % 360) - 180
    half_fov = CAMERA_HORIZONTAL_FOV / 2.0
    if diff < -half_fov:
        px = 0
    elif diff > half_fov:
        px = img_width - 1
    else:
        px = int((diff + half_fov) / CAMERA_HORIZONTAL_FOV * img_width)
    return max(0, min(px, img_width - 1))

# ================= 启动预检 =================
def startup_check():
    print("[INFO] 检查从核设备...")
    for _ in range(10):
        if os.path.exists('/dev/rpmsg_ctrl0') or os.path.exists('/dev/rpmsg0'):
            print("[预检] 从核就绪")
            break
        time.sleep(1)
    print("[INFO] 检查声源定位串口...")
    for _ in range(10):
        if os.path.exists('/dev/ttyACM0'):
            print("[预检] 串口就绪")
            break
        time.sleep(1)

# ================= 初始化模型 =================
print("[INFO] 加载 HyperLPR3 ...")
try:
    lpr_catcher = lpr3.LicensePlateCatcher()
except Exception as e:
    print(f"[ERROR] 模型加载失败: {e}")
    sys.exit(1)
capture_lock = threading.Lock()

# ================= 云端 =================
def sync_to_cloud(record, img_path):
    try:
        with open(img_path, "rb") as f:
            img_b64 = base64.b64encode(f.read()).decode()
        payload = {**record, "device_id": DEVICE_ID, "image_data": img_b64}
        def _send():
            try:
                requests.post(f"{CLOUD_SERVER_API}/report", json=payload, timeout=5)
            except Exception as e:
                print(f"[CLOUD] 上传失败: {e}")
        threading.Thread(target=_send, daemon=True).start()
    except Exception as e:
        print(f"[CLOUD] 错误: {e}")

def cloud_heartbeat():
    while True:
        try:
            requests.post(f"{CLOUD_SERVER_API}/heartbeat",
                          json={"device_id": DEVICE_ID, "status": "online", "timestamp": time.time()}, timeout=3)
        except: pass
        time.sleep(30)

# ================= 音频环形缓冲 =================
class AudioRingBuffer:
    def __init__(self, sr, dur):
        self.sz = int(sr * dur)
        self.buf = np.zeros(self.sz, dtype=np.float32)
        self.wp = 0
        self.lk = threading.Lock()
    def write(self, d):
        with self.lk:
            n = len(d)
            if n >= self.sz:
                self.buf[:] = d[-self.sz:]
                self.wp = 0
            else:
                end = self.wp + n
                if end <= self.sz:
                    self.buf[self.wp:end] = d
                else:
                    s = self.sz - self.wp
                    self.buf[self.wp:] = d[:s]
                    self.buf[:end - self.sz] = d[s:]
                self.wp = end % self.sz
    def get_last(self, dur):
        s = int(dur * self.sz / AUDIO_BUFFER_DURATION)
        with self.lk:
            if self.wp >= s:
                return self.buf[self.wp - s:self.wp].copy()
            return np.concatenate((self.buf[self.wp - s:], self.buf[:self.wp])).copy()

audio_buffer = AudioRingBuffer(AUDIO_TARGET_SR, AUDIO_BUFFER_DURATION)

# ================= PyAudio 回调 =================
def audio_callback(indata, frames, time_info, status):
    if status: print(f"[Audio] {status}")
    try:
        raw = np.frombuffer(indata, dtype=np.int16).reshape(-1, 8)
        ch0 = raw[:, 0].astype(np.float32)
        ch0 = np.convolve(ch0, np.ones(3)/3, mode='same')
        audio_16k = ch0[::3] / 32768.0
        audio_buffer.write(audio_16k)
    except Exception as e:
        print(f"[Audio] 异常: {e}")
    return (None, pyaudio.paContinue)

# ================= 从核 FFT 预筛选 =================
def secondary_fft_prescan(audio_chunk):
    audio_int16 = (audio_chunk * 32767).astype(np.int16)
    max_ratio = 0.0
    for i in range(0, len(audio_int16), 128):
        chunk = audio_int16[i:i+128]
        if len(chunk) < 128:
            chunk = np.pad(chunk, (0, 128-len(chunk)), 'constant')
        try:
            fft_bins = call_secondary_fft(chunk)
        except:
            return -1.0
        high = fft_bins[16:48].astype(np.float32)
        all_b = fft_bins.astype(np.float32)
        he = np.sum(high**2)
        te = np.sum(all_b**2)
        if te > 0:
            ratio = he/te
            if ratio > max_ratio:
                max_ratio = ratio
    return max_ratio

# ================= AI 确认 =================
def confirm_horn_sound():
    if not SOUND_CONFIRM_ENABLED:
        return True
    audio_chunk = audio_buffer.get_last(AUDIO_CHUNK_DURATION * 1.2)
    if len(audio_chunk) == 0:
        return False
    audio_chunk = audio_chunk - np.mean(audio_chunk)
    if np.max(np.abs(audio_chunk)) < 0.005:
        return False
    try:
        result = predict_horn(audio_chunk)
        print(f"[AI] 鸣笛: {'是' if result else '否'}")
        return result
    except Exception as e:
        print(f"[AI] 异常: {e}")
        return False

# ================= 抓拍与识别（严格匹配，无 fallback） =================
def capture_and_identify(target_angle):
    global camera_cap, last_angle, last_angle_time
    if not capture_lock.acquire(blocking=False):
        print("[WARN] 抓拍进行中，跳过")
        return
    try:
        if camera_cap is None or not camera_cap.isOpened():
            print("[ERROR] 摄像头未初始化")
            return

        # ---------- 重试拍照，直到检测到车牌或达到最大次数 ----------
        frame = None
        raw_results = []
        for attempt in range(3):
            ret, frame = camera_cap.read()   # 直接读一帧，不跳帧
            if not ret or frame is None:
                print(f"[WARN] 取帧失败，重试 {attempt+1}/3")
                time.sleep(0.1)
                continue

            # 识别当前帧
            raw_results = lpr_catcher(frame)
            if len(raw_results) > 0:
                break   # 检测到车牌，跳出重试循环
            print(f"[INFO] 未检测到车牌，重试 {attempt+1}/3")
            time.sleep(0.1)

        if frame is None:
            print("[ERROR] 取帧最终失败")
            return

        img_h, img_w = frame.shape[:2]

        # ---- 声源角度卡死检测 & 红线 ----
        angle_stuck = False
        if target_angle is not None:
            if last_angle is not None and abs(target_angle - last_angle) < 0.5:
                if time.time() - last_angle_time > ANGLE_STUCK_TIMEOUT:
                    print("[WARN] 声源角度长时间无变化，可能卡死，忽略联动")
                    angle_stuck = True
            else:
                last_angle = target_angle
                last_angle_time = time.time()
        else:
            angle_stuck = True

        if angle_stuck:
            target_x = img_w // 2
            cv2.putText(frame, "Sound Stuck (using center)", (50, 50),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 0, 255), 2)
        else:
            target_x = angle_to_pixel_x(target_angle, img_w)
            cv2.line(frame, (target_x, 0), (target_x, img_h), (0, 0, 255), 2)
            cv2.putText(frame, f"Sound {target_angle:.1f}deg", (target_x+10, 30),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.8, (0, 0, 255), 2)

        # ---- 调试输出：声源坐标 ----
        print(f"[DEBUG] 声源角度={target_angle:.1f}°, target_x={target_x}, 画面宽度={img_w}")

        print(f"[DEBUG] 全图检测到车牌数: {len(raw_results)}")

        if len(raw_results) == 0:
            print("[INFO] 未检测到任何车牌，判定为声源在背面或视野外")
            plate = "Out of FOV"
            best_score = 0.0
            cv2.putText(frame, "Sound Out of FOV (no plate detected)", (50, 50),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 0, 255), 2)
            t = datetime.now().strftime("%Y%m%d_%H%M%S")
            img = f"horn_{t}.jpg"
            img_path = os.path.join(IMAGE_DIR, img)
            cv2.imwrite(img_path, frame, [cv2.IMWRITE_JPEG_QUALITY, 95])
            print(f"[SUCCESS] Snapshot! Angle:{target_angle:.1f} Plate:{plate}")
            record = {
                "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "angle": round(target_angle, 1) if target_angle is not None else 0,
                "plate": plate,
                "score": round(best_score, 2),
                "image": img
            }
            try:
                with open(RECORDS_FILE, 'r') as f: records = json.load(f)
            except: records = []
            records.insert(0, record)
            with open(RECORDS_FILE, 'w') as f: json.dump(records[:100], f, ensure_ascii=False, indent=4)
            sync_to_cloud(record, img_path)
            return

        # ---------- 声源联动（严格匹配，仅保留最佳车牌） ----------
        best_plate = "Not Found"
        best_score = 0.0
        best_pts = None
        min_dist = float('inf')

        for res in raw_results:
            try:
                plate_num = str(res[0]).strip()
                if not plate_num or plate_num.lower() == "unknown":
                    continue

                if len(res) >= 4 and isinstance(res[3], (list, tuple)) and len(res[3]) == 4:
                    x1, y1, x2, y2 = map(int, res[3])
                    pts = np.array([[x1, y1], [x2, y1], [x2, y2], [x1, y2]], dtype=np.int32)
                    cx = (x1 + x2) // 2
                else:
                    pts = np.array(res[2], dtype=np.int32).reshape(-1, 2)
                    cx = int(np.mean(pts[:, 0]))

                dist = abs(cx - target_x)

                # ---- 调试输出：每个车牌的中心坐标和距离 ----
                print(f"[DEBUG] 车牌 {plate_num}: 中心x={cx}, 距离红线={dist}px (阈值={MATCH_THRESHOLD}px)")

                cv2.polylines(frame, [pts], True, (255, 0, 0), 2)
                cv2.putText(frame, f"{plate_num} d={dist}", (pts[0][0], pts[0][1]-10),
                            cv2.FONT_HERSHEY_SIMPLEX, 0.5, (255, 255, 0), 1)

                if dist < min_dist:
                    min_dist = dist
                    best_plate = plate_num
                    best_pts = pts

            except Exception as e:
                print(f"[WARN] 解析车牌失败: {e}")
                continue

        # ---- 调试输出：最佳匹配结果 ----
        if best_plate != "Not Found":
            print(f"[DEBUG] 最佳匹配: {best_plate}, min_dist={min_dist}px, 匹配={min_dist <= MATCH_THRESHOLD}")
        else:
            print(f"[DEBUG] 无匹配车牌")

        if best_plate != "Not Found" and min_dist <= MATCH_THRESHOLD and best_pts is not None:
            best_score = 1.0 - (min_dist / MATCH_THRESHOLD)
            cv2.polylines(frame, [best_pts], True, (0, 255, 0), 3)
            cv2.putText(frame, f"Matched: {best_plate}", (50, img_h-60),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.9, (0, 255, 0), 2)
            cv2.putText(frame, f"Score: {best_score:.2f}", (50, img_h-25),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.8, (0, 255, 0), 2)
        else:
            best_plate = "Not Found"
            cv2.putText(frame, "No Vehicle in Sound Direction", (50, img_h-30),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.9, (0, 0, 255), 2)

        # 保存
        t = datetime.now().strftime("%Y%m%d_%H%M%S")
        img = f"horn_{t}.jpg"
        img_path = os.path.join(IMAGE_DIR, img)
        cv2.imwrite(img_path, frame, [cv2.IMWRITE_JPEG_QUALITY, 95])
        print(f"[SUCCESS] Snapshot! Angle:{target_angle:.1f} Plate:{best_plate}")

        record = {
            "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "angle": round(target_angle, 1) if target_angle is not None else 0,
            "plate": best_plate,
            "score": round(best_score, 2),
            "image": img
        }
        try:
            with open(RECORDS_FILE, 'r') as f: records = json.load(f)
        except: records = []
        records.insert(0, record)
        with open(RECORDS_FILE, 'w') as f: json.dump(records[:100], f, ensure_ascii=False, indent=4)
        sync_to_cloud(record, img_path)

    except Exception as e:
        print(f"[ERROR] Capture exception: {e}")
    finally:
        capture_lock.release()

# ================= 主循环 =================
def process_loop():
    global fft_fail_count, fft_degraded
    print("[INFO] 系统就绪，等待鸣笛...")
    while True:
        if os.path.exists(EXIT_FLAG_FILE):
            print("[INFO] 检测到退出标记，安全退出...")
            break

        scan = audio_buffer.get_last(AUDIO_CHUNK_DURATION)
        if len(scan) == 0:
            time.sleep(0.01)
            continue
        scan = scan - np.mean(scan)

        ratio = secondary_fft_prescan(scan)
        if ratio < 0:
            fft_fail_count += 1
            if not fft_degraded and fft_fail_count >= FFT_MAX_FAIL:
                fft_degraded = True
                print("[WARN] 从核通信连续失败，降级为纯时域能量触发")
            triggered = np.max(np.abs(scan)) > FALLBACK_ENERGY
            if fft_degraded:
                print(f"[从核] 通信失败，使用纯时域触发 (能量 {np.max(np.abs(scan)):.3f})")
        else:
            if fft_degraded:
                fft_fail_count = 0
                fft_degraded = False
                print("[INFO] 从核通信恢复，恢复正常触发")
            print(f"[从核] 高频占比: {ratio:.3f}")
            triggered = ratio >= FFT_THRESHOLD or np.max(np.abs(scan)) > FALLBACK_ENERGY

        if triggered:
            if confirm_horn_sound():
                print("[PROCESS] 鸣笛确认，抓拍...")
                capture_and_identify(localizer.angle)
        time.sleep(0.05)

# ================= 主函数 =================
def main():
    global camera_cap, stream, pa, target_idx

    if os.path.exists(EXIT_FLAG_FILE):
        os.remove(EXIT_FLAG_FILE)

    threading.Thread(target=cloud_heartbeat, daemon=True).start()
    startup_check()

    # 摄像头初始化（与队友脚本完全一致，不设置 FOURCC）
    camera_cap = cv2.VideoCapture(CAMERA_DEVICE)
    camera_cap.set(cv2.CAP_PROP_FRAME_WIDTH, 1920)
    camera_cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 1080)
    if not camera_cap.isOpened():
        print("[ERROR] 摄像头打开失败")
        sys.exit(1)
    print("[INFO] 摄像头已初始化 (OpenCV 1920x1080)")

    # 音频初始化
    pa = pyaudio.PyAudio()
    target_idx = None
    print("[Audio] 搜索麦克风...")
    if 2 < pa.get_device_count():
        info = pa.get_device_info_by_index(2)
        if info['maxInputChannels'] >= 8 and ('MicArray' in info['name'] or 'USB Audio' in info['name']):
            target_idx = 2
    if target_idx is None:
        for i in range(pa.get_device_count()):
            info = pa.get_device_info_by_index(i)
            if any(k in info['name'].lower() for k in ['sipeed', 'micarray', 'usb audio']) and info['maxInputChannels'] >= 8:
                target_idx = i
                break
    if target_idx is None:
        print("[ERROR] 未找到8通道麦克风")
        camera_cap.release()
        pa.terminate()
        sys.exit(1)

    print(f"[Audio] 设备索引: {target_idx}")
    stream = None
    for retry in range(3):
        try:
            stream = pa.open(format=pyaudio.paInt16, channels=8, rate=AUDIO_DEVICE_SR,
                             input=True, input_device_index=target_idx,
                             frames_per_buffer=int(AUDIO_DEVICE_SR*0.2),
                             stream_callback=audio_callback)
            break
        except Exception as e:
            print(f"[ERROR] 打开音频失败 ({retry+1}/3): {e}")
            time.sleep(1)
    if stream is None:
        print("[ERROR] 音频重试耗尽")
        camera_cap.release()
        pa.terminate()
        sys.exit(1)

    localizer.start()
    stream.start_stream()

    try:
        process_loop()
    except KeyboardInterrupt:
        print("\n[INFO] 用户中断")
    finally:
        if os.path.exists(EXIT_FLAG_FILE):
            os.remove(EXIT_FLAG_FILE)
        localizer.stop()
        if stream and stream.is_active():
            stream.stop_stream()
            stream.close()
        if pa:
            pa.terminate()
        if camera_cap and camera_cap.isOpened():
            camera_cap.release()

if __name__ == '__main__':
    main()