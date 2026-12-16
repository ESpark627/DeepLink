@echo off
chcp 65001 >nul
title DeepLink 联调测试(模拟手机)
cd /d "%~dp0.."
echo 模拟一台手机: 接收电脑声音 + 发送摄像头测试画面, 15 秒后自动退出。
echo.
".venv\Scripts\python.exe" tests\fake_phone.py --speaker --cam --seconds 15
echo.
pause
