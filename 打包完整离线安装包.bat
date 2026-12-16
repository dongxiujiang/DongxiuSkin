@echo off
cd /d "%~dp0"
taskkill /f /im DongxiuSkin_Setup_v1.0.0.exe >nul 2>&1
echo [DongxiuSkin] Building Standalone Full Offline Setup (Python + PySide6 + 11,051 skins)...
echo This takes about 25-45 seconds, please wait...
python tools\build_installer.py --level 6
if errorlevel 1 (
    echo.
    echo [ERROR] Build failed. Please close any running installer window and retry.
    pause
    exit /b 1
)
echo.
echo [OK] Built: dist\DongxiuSkin_Setup_v1.0.0.exe
explorer /select,"%~dp0dist\DongxiuSkin_Setup_v1.0.0.exe"
pause
