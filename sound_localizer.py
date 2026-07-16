#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
声源定位模块 — 基于 MA-USB8 热力图
读取串口，解析 16x16 声场热力图，计算声源角度。
优化：重连唤醒、数据有效性检验、中值滤波、重心法亚像素角度
"""

import serial
import numpy as np
import threading
import time
import os
from collections import deque

# ================= 配置 =================
SERIAL_PORT = "/dev/ttyACM0"
SERIAL_BAUD = 2000000
FRAME_SIZE = 272              # 16 帧头 + 256 热力图
HEADER_SIZE = 16              # 帧头 0xFF x 16
HEATMAP_SIZE = 256            # 16 x 16


class SoundLocalizer:
    """MA-USB8 热力图声源定位器"""

    def __init__(self, port=SERIAL_PORT, baudrate=SERIAL_BAUD,
                 angle_smoothing=0.6, history_size=10):
        self.port = port
        self.baudrate = baudrate
        self.angle_smoothing = angle_smoothing

        # 线程安全状态
        self._lock = threading.Lock()
        self._latest_angle = 0.0
        self._latest_raw_angle = 0.0
        self._latest_energy = 0
        self._heatmap = np.zeros((16, 16), dtype=np.uint8)
        self._angle_history = deque(maxlen=history_size)
        self._energy_history = deque(maxlen=history_size)
        self._raw_angle_buffer = deque(maxlen=5)  # 中值滤波窗口
        self._frame_count = 0
        self._error_count = 0
        self._fps = 0.0
        self._running = False
        self._connected = False
        self._thread = None
        self._peaks = []       # [(angle, energy), ...]

        # FPS 计时
        self._last_fps_time = time.time()
        self._fps_frame_count = 0

    # ============ 公开属性 ============

    @property
    def angle(self):
        """平滑后的声源角度 (0~360)"""
        with self._lock:
            return self._latest_angle

    @property
    def raw_angle(self):
        """原始声源角度 (0~360)"""
        with self._lock:
            return self._latest_raw_angle

    @property
    def energy(self):
        """最大强度值 (0~255)"""
        with self._lock:
            return self._latest_energy

    @property
    def heatmap(self):
        """最新热力图 (16x16 uint8)"""
        with self._lock:
            return self._heatmap.copy()

    @property
    def peaks(self):
        """多峰值 [(angle, energy), ...]"""
        with self._lock:
            return list(self._peaks)

    @property
    def connected(self):
        with self._lock:
            return self._connected

    @property
    def fps(self):
        with self._lock:
            return self._fps

    @property
    def is_running(self):
        return self._running

    def start(self):
        """启动串口读取线程"""
        if self._running:
            return
        self._running = True
        self._thread = threading.Thread(target=self._read_loop,
                                        daemon=True, name="SoundLocalizer")
        self._thread.start()
        print(f"[Localizer] 启动，等待串口 {self.port} ...")

    def stop(self):
        """停止"""
        self._running = False
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=2.0)
        with self._lock:
            self._connected = False
        print("[Localizer] 已停止")

    def get_status(self):
        """返回运行状态"""
        with self._lock:
            return {
                "connected": self._connected,
                "fps": round(self._fps, 1),
                "angle": round(self._latest_angle, 1),
                "raw_angle": round(self._latest_raw_angle, 1),
                "energy": self._latest_energy,
                "frames": self._frame_count,
                "errors": self._error_count,
                "peaks": [(round(a, 1), e) for a, e in self._peaks[:3]],
            }

    # ============ 内部实现 ============

    def _read_loop(self):
        """主循环：打开串口 -> 帧同步 -> 解析热力图"""
        ser = None
        retry_delay = 2.0

        while self._running:
            if ser is None or not ser.is_open:
                try:
                    ser = serial.Serial(self.port, self.baudrate, timeout=1)
                    # ---- 重连后唤醒模块 ----
                    time.sleep(0.5)  # 等待模块就绪
                    ser.write(b'0')  # 发送波束方向指令
                    time.sleep(0.2)
                    ser.write(b'c')  # 切换伪彩映射
                    ser.reset_input_buffer()  # 清空旧数据
                    print("[Localizer] 已发送唤醒指令")
                    # ---- 唤醒结束 ----
                    with self._lock:
                        self._connected = True
                    print(f"[Localizer] 串口已连接: {self.port} @ {self.baudrate}")
                except Exception as e:
                    with self._lock:
                        self._connected = False
                    print(f"[Localizer] 串口打开失败 ({e})，{retry_delay}s 后重试...")
                    time.sleep(retry_delay)
                    retry_delay = min(retry_delay * 1.5, 10.0)
                    continue

            retry_delay = 2.0

            try:
                # 帧同步
                if not self._sync_frame(ser):
                    continue

                # 读取热力图数据 256 字节
                heatmap_data = ser.read(HEATMAP_SIZE)
                if len(heatmap_data) < HEATMAP_SIZE:
                    with self._lock:
                        self._error_count += 1
                    continue

                self._process_heatmap(heatmap_data)

            except serial.SerialException as e:
                print(f"[Localizer] 串口异常: {e}")
                with self._lock:
                    self._connected = False
                try:
                    ser.close()
                except Exception:
                    pass
                ser = None
                time.sleep(1.0)
            except Exception as e:
                print(f"[Localizer] 异常: {e}")
                with self._lock:
                    self._error_count += 1
                time.sleep(0.01)

        if ser and ser.is_open:
            try:
                ser.close()
            except Exception:
                pass
        with self._lock:
            self._connected = False

    def _sync_frame(self, ser):
        """
        帧同步：滑动搜索帧头 b'\xff' * 16。
        先读一个 0xFF，再 peeks 后续 15 字节确认。
        返回 True 表示已同步，指针在帧头之后。
        """
        idle_count = 0
        max_idle = 100

        while self._running:
            b = ser.read(1)
            if len(b) < 1:
                idle_count += 1
                if idle_count > max_idle:
                    time.sleep(0.01)
                    idle_count = 0
                continue

            idle_count = 0

            if b[0] == 0xFF:
                peek = ser.read(HEADER_SIZE - 1)
                if len(peek) < HEADER_SIZE - 1:
                    continue
                if peek == b'\xff' * (HEADER_SIZE - 1):
                    return True
            # 不是帧头，继续扫描
        return False

    def _process_heatmap(self, data):
        """解析热力图，计算角度/能量（含数据有效性检验）"""
        hm = np.frombuffer(data, dtype=np.uint8).reshape(16, 16)
        max_energy = int(np.max(hm))

        # 数据有效性检验：最大值过低则丢弃本帧
        if max_energy < 10:
            with self._lock:
                self._error_count += 1
            return

        # 主峰原始角度（使用重心法计算亚像素角度）
        raw_angle = self._calculate_weighted_angle(hm)

        # 多峰值
        peaks = self._find_peaks(hm, top_n=5)

        # 中值滤波去尖峰
        self._raw_angle_buffer.append(raw_angle)
        median_angle = np.median(list(self._raw_angle_buffer))

        with self._lock:
            self._latest_raw_angle = raw_angle
            self._latest_energy = max_energy
            self._heatmap = hm
            self._peaks = peaks
            self._frame_count += 1

            # EMA 平滑（使用中值滤波后的角度）
            if self._frame_count == 1:
                self._latest_angle = median_angle
            else:
                self._latest_angle = (self.angle_smoothing * median_angle +
                                      (1 - self.angle_smoothing) * self._latest_angle)

            self._angle_history.append(raw_angle)
            self._energy_history.append(max_energy)

            # FPS 估算 (每秒)
            self._fps_frame_count += 1
            now = time.time()
            dt = now - self._last_fps_time
            if dt >= 1.0:
                self._fps = self._fps_frame_count / dt
                self._fps_frame_count = 0
                self._last_fps_time = now

    def _calculate_weighted_angle(self, hm):
        """使用能量重心法计算亚像素角度"""
        max_idx = np.argmax(hm)
        peak_row, peak_col = max_idx // 16, max_idx % 16

        # 取峰值周围3x3区域进行加权平均
        row_start = max(0, peak_row - 1)
        row_end = min(16, peak_row + 2)
        col_start = max(0, peak_col - 1)
        col_end = min(16, peak_col + 2)

        region = hm[row_start:row_end, col_start:col_end].astype(np.float32)

        rows, cols = np.mgrid[row_start:row_end, col_start:col_end]
        total = np.sum(region)
        if total > 0:
            weighted_row = np.sum(rows * region) / total
            weighted_col = np.sum(cols * region) / total
            idx = weighted_row * 16 + weighted_col
            return (idx / 256.0) * 360.0
        else:
            # 回退到峰值法
            return (max_idx / 256.0) * 360.0

    def _find_peaks(self, hm, top_n=5):
        """多峰检测：8邻域局部最大值"""
        peaks = []
        for r in range(16):
            for c in range(16):
                val = int(hm[r, c])
                if val == 0:
                    continue
                is_peak = True
                for dr in (-1, 0, 1):
                    for dc in (-1, 0, 1):
                        if dr == 0 and dc == 0:
                            continue
                        nr, nc = r + dr, c + dc
                        if 0 <= nr < 16 and 0 <= nc < 16:
                            if hm[nr, nc] > val:
                                is_peak = False
                                break
                    if not is_peak:
                        break
                if is_peak:
                    idx = r * 16 + c
                    angle = (idx / 256.0) * 360.0
                    peaks.append((angle, val))
        peaks.sort(key=lambda x: x[1], reverse=True)
        return peaks[:top_n]
