#!/usr/bin/env python3
"""
安全调用从核FFT的示例程序。
队友只需修改 gen_audio_data() 函数来输入真实音频数据，
然后调用 call_secondary_fft() 获取频谱结果。
绝对不要直接操作 /dev/rpmsg* 设备文件。
"""

import subprocess
import numpy as np
import struct


def call_secondary_fft(audio_data: np.ndarray) -> np.ndarray:
    """
    调用从核FFT处理。
    输入：audio_data -- int16 格式的音频样本 (最多128个)
    返回：int16 格式的频谱幅度数组 (64个)
    """
    if len(audio_data) > 128:
        audio_data = audio_data[:128]
    
    num_samples = len(audio_data)
    
    # 准备输入数据：样本数(4字节) + 音频数据
    stdin_data = struct.pack('<i', num_samples)
    stdin_data += audio_data.astype(np.int16).tobytes()
    
    # 调用桥梁程序
    result = subprocess.run(
        ['/usr/bin/rpmsg_bridge'],
        input=stdin_data,
        capture_output=True,
        timeout=5
    )
    
    if result.returncode != 0:
        raise RuntimeError(f"Bridge failed: {result.stderr.decode()}")
    
    # 解析输出
    output = np.frombuffer(result.stdout, dtype=np.int16)
    return output


def gen_audio_data():
    """生成测试数据 -- 队友替换为真实麦克风采集"""
    samples = np.sin(2.0 * np.pi * 440.0 * np.arange(128) / 16000.0)
    samples = (samples * 10000).astype(np.int16)
    return samples


if __name__ == "__main__":
    print("=== 从核 FFT 安全调用示例 ===")
    
    # 1. 生成测试数据
    audio = gen_audio_data()
    print(f"Generated {len(audio)} audio samples")
    
    # 2. 调用从核
    try:
        fft_result = call_secondary_fft(audio)
        print(f"Received {len(fft_result)} FFT bins")
        print(f"First 8 bins: {fft_result[:8]}")
        print("✅ Bridge communication successful!")
    except Exception as e:
        print(f"❌ Error: {e}")
