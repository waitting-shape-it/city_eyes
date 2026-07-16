#!/bin/bash
echo "=== 启动 OpenAMP 鸣笛抓拍系统 ==="

# 0. 清理历史残留
echo "[0/4] 清理设备节点残留..."
sudo rm - f / dev / rpmsg *

# 1. 加载驱动
echo "[1/4] 加载 RPMSG 驱动..."
sudo modprobe rpmsg_char rpmsg_ctrl 2 > / dev / null

# 2. 启动从核
echo "[2/4] 启动从核 FTC310..."
echo start | sudo tee / sys / class / remoteproc / remoteproc0 / state > / dev / null
sleep 2

# 3. 确认从核运行
if !cat / sys / class / remoteproc / remoteproc0 / state | grep - q running; then
echo "❌ 从核启动失败"
exit 1
fi
echo "✅ 从核正在运行"

# 4. 创建 / dev / rpmsg0（如果不存在）
if[!- e / dev / rpmsg0]; then
RPMSG_MAJOR = $(cat / proc / devices | grep rpmsg_char | awk '{print $1}')
if[-n "$RPMSG_MAJOR"]; then
sudo mknod / dev / rpmsg0 c $RPMSG_MAJOR 0
echo "✅ 已创建 /dev/rpmsg0"
fi
fi

# 5. 设置设备权限
sudo chmod 666 / dev / rpmsg_ctrl0 / dev / rpmsg0 2 > / dev / null

# 6. 清理音频残留
sudo fuser - k / dev / snd/* 2>/dev/null

echo "=== 环境就绪，请运行: /home/user/start_main_safe.sh ==="
