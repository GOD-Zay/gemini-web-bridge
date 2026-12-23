@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo 正在启动 Gemini Web Local Bridge Server...
python bridge_server.py
pause
