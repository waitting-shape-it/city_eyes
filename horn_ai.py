#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
鸣笛识别 AI 推理模块（YAMNet 嵌入 + 分类头）
需要文件：yamnet.tflite, horn_classifier.tflite
推理函数：predict_horn(waveform) -> bool  (是否鸣笛)
"""

import numpy as np
import tflite_runtime.interpreter as tflite

# ================= 模型配置 =================
YAMNET_MODEL = "/home/user/main/yamnet.tflite"          # 输入: [15600] 一维波形，输出: [1, 1024] 嵌入
CLASSIFIER_MODEL = "/home/user/main/horn_classifier.tflite"  # 输入: [1, 1024] 嵌入，输出: [1, 2] 分类概率

TARGET_SR = 16000
MIN_SAMPLES = int(TARGET_SR * 0.975)                   # 15600

# ================= 加载 YAMNet 特征提取器 =================
print("[HornAI] 加载 YAMNet 特征提取器...")
yamnet = tflite.Interpreter(model_path=YAMNET_MODEL)

# 获取输入、输出信息
y_in = yamnet.get_input_details()[0]
y_out = yamnet.get_output_details()[0]                  # 假设输出索引 0 是嵌入向量

# 强制设置输入形状为固定长度 15600，解决动态维度问题
yamnet.resize_tensor_input(y_in['index'], [MIN_SAMPLES])
yamnet.allocate_tensors()

print(f"  YAMNet 输入形状: {y_in['shape']} (已固定为 [{MIN_SAMPLES}])")
print(f"  YAMNet 输出形状: {y_out['shape']}")

# ================= 加载分类头 =================
print("[HornAI] 加载分类头...")
classifier = tflite.Interpreter(model_path=CLASSIFIER_MODEL)
classifier.allocate_tensors()
c_in = classifier.get_input_details()[0]
c_out = classifier.get_output_details()[0]
print(f"  分类头输入形状: {c_in['shape']}")

# ================= 特征提取函数 =================
def extract_yamnet_embedding(waveform):
    """
    从 16kHz 波形提取 1024 维 YAMNet 嵌入向量
    参数: waveform: 一维 float32 numpy 数组，长度任意（会自动对齐到 MIN_SAMPLES）
    返回: shape (1, 1024) 的 numpy 数组
    """
    # 长度对齐
    if len(waveform) < MIN_SAMPLES:
        waveform = np.pad(waveform, (0, MIN_SAMPLES - len(waveform)), mode='constant')
    else:
        waveform = waveform[:MIN_SAMPLES]

    # 送入模型（必须是一维）
    yamnet.set_tensor(y_in['index'], waveform.astype(np.float32))
    yamnet.invoke()

    # 取出嵌入向量，并确保形状为 (1, 1024)
    embedding = yamnet.get_tensor(y_out['index'])
    if embedding.ndim == 1:
        embedding = embedding.reshape(1, -1)
    elif embedding.shape[0] != 1:
        # 如果输出是多帧的 (n_frames, 1024)，取平均
        embedding = np.mean(embedding, axis=0, keepdims=True)
    return embedding.astype(np.float32)

# ================= 推理函数（返回布尔值） =================
def predict_horn(waveform):
    """
    判断输入波形是否为鸣笛声
    参数: waveform: 一维 float32 numpy 数组，16kHz 采样率
    返回: bool (True 表示鸣笛)
    """
    emb = extract_yamnet_embedding(waveform)
    classifier.set_tensor(c_in['index'], emb)
    classifier.invoke()
    prob = classifier.get_tensor(c_out['index'])[0][1]   # 双输出 softmax，第二个值为鸣笛概率
    return prob > 0.5

# ================= 测试入口（可选） =================
if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1:
        test_file = sys.argv[1]
        try:
            import librosa
            waveform, _ = librosa.load(test_file, sr=TARGET_SR, mono=True)
        except ImportError:
            print("需要 librosa 进行测试，请先安装：pip install librosa")
            sys.exit(1)
        result = predict_horn(waveform)
        print(f"文件 {test_file} 判定结果: {'鸣笛' if result else '非鸣笛'}")
    else:
        print("用法: python horn_ai.py <音频文件路径>")