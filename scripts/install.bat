@echo off
chcp 65001 >nul
title DeepLink深度连接 - 安装
cd /d "%~dp0.."

echo ============================================
echo   DeepLink深度连接 安装脚本
echo ============================================
echo.

if not exist ".venv\Scripts\python.exe" (
    echo [1/3] 创建虚拟环境...
    where py >nul 2>nul
    if not errorlevel 1 (
        py -3.12 -m venv .venv 2>nul || py -3 -m venv .venv
    ) else (
        python -m venv .venv
    )
)

echo [2/3] 安装依赖(华为云镜像, 约 2-5 分钟)...
".venv\Scripts\python.exe" -m pip install --no-input --disable-pip-version-check --no-cache-dir ^
    -i https://mirrors.huaweicloud.com/repository/pypi/simple/ ^
    --only-binary :all: --no-binary proxy-tools ^
    -r requirements-core.txt -r requirements-extra.txt
if errorlevel 1 goto fail

echo [3/4] 下载硬件监控库与虚拟声卡驱动包(已存在会自动跳过)...
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\fetch_libs.ps1

echo [4/4] 应用兼容补丁(.NET 8/10 下 pywebview 窗口必需)...
".venv\Scripts\python.exe" -X utf8 tests\patch_webview.py
".venv\Scripts\python.exe" -X utf8 tests\patch_wv2.py

echo.
echo 防火墙放行(局域网内手机才能连上, 需要管理员)...
net session >nul 2>nul
if not errorlevel 1 (
    netsh advfirewall firewall delete rule name="DeepLink" >nul 2>nul
    netsh advfirewall firewall add rule name="DeepLink" dir=in action=allow program="%~dp0..\.venv\Scripts\python.exe" enable=yes >nul
    echo 防火墙规则已添加
) else (
    echo 跳过(非管理员)。手机连不上时, 右键本文件"以管理员身份运行"一次。
)

echo.
echo 虚拟声卡提示:
echo   若要用"手机麦克风"或"电脑声音混音"功能, 需安装 VB-CABLE 驱动:
echo   运行 scripts\vendor\vb-cable\VBCABLE_Setup_x64.exe (装完重启一次)。
echo.
echo ============================================
echo   安装完成! 双击 start.bat 启动。
echo ============================================
pause
exit /b 0

:fail
echo.
echo 安装失败: 请把本窗口截图发给开发者。
pause
exit /b 1
