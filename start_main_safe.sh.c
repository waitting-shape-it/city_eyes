#!/bin/bash
# 城市之眼前台守护启动脚本（安全退出版）
# 前台运行主程序，程序退出后自动复位从核并重启
# 彻底停止：在另一个终端执行 stop_safe.sh，主程序和守护脚本都会退出

PYTHON = "/home/user/main/cityeye_env/bin/python3"
MAIN = "/home/user/main/main.py"
STOP_FLAG = "/tmp/cityeye_stop"
EXIT_FLAG = "/tmp/cityeye_exit"

# 启动前清理上次可能残留的标记
rm - f "$EXIT_FLAG" "$STOP_FLAG"

while true; do
echo "[$(date '+%H:%M:%S')] 启动主程序..."

# 限制虚拟内存 2GB，防止内存泄漏拖垮系统
ulimit - v 2000000

# 前台运行主程序（日志直接输出到终端，ALSA 噪音已在 Python 内部过滤）
${ PYTHON } ${ MAIN } 2 > / dev / null

EXIT_CODE = $ ?
echo "[$(date '+%H:%M:%S')] 主程序退出 (退出码: ${EXIT_CODE})"

# ---- 检测到停止标记，则彻底退出守护脚本 ----
if[-f "$STOP_FLAG"]; then
echo "[INFO] 检测到安全停止标记，守护脚本退出。"
rm - f "$STOP_FLAG" "$EXIT_FLAG"
break
fi

# ========== 从核完整复位 ==========
echo "[RESET] 停止从核..."
echo stop | sudo tee / sys / class / remoteproc / remoteproc0 / state 2 > / dev / null

echo "[RESET] 卸载 RPMSG 模块..."
sudo rmmod rpmsg_ctrl rpmsg_char 2 > / dev / null

echo "[RESET] 删除残留设备节点..."
sudo rm - f / dev / rpmsg *

echo "[RESET] 重新加载驱动..."
sudo modprobe rpmsg_char rpmsg_ctrl

echo "[RESET] 启动从核..."
echo start | sudo tee / sys / class / remoteproc / remoteproc0 / state > / dev / null
sleep 3

if !cat / sys / class / remoteproc / remoteproc0 / state | grep - q running; then
echo "[RESET] ? 从核启动失败"
else
echo "[RESET] ? 从核已重新启动"
fi

# 释放可能占用的音频设备
sudo fuser - k / dev / snd/* 2>/dev/null
sleep 1

echo "[$(date '+%H:%M:%S')] 重新启动主程序..."
done
