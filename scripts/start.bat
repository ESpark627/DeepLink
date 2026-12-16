@echo off
chcp 65001 >nul
title DeepLink深度连接
cd /d "%~dp0.."
".venv\Scripts\python.exe" main.py
echo.
echo DeepLink 已退出。
pause
