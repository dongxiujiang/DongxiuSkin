@echo off
cd /d "%~dp0"
taskkill /f /im DongxiuSkin_Online_Setup_v1.0.0.exe >nul 2>&1
echo [DongxiuSkin] Building Standalone Online Setup (with bundled Python + PySide6)...
python tools\build_installer.py --online --level 6
if errorlevel 1 (
    echo.
    echo [ERROR] Build failed. Please close any running installer window and retry.
    pause
    exit /b 1
)
echo.
echo [OK] Built: dist\DongxiuSkin_Online_Setup_v1.0.0.exe
explorer /select,"%~dp0dist\DongxiuSkin_Online_Setup_v1.0.0.exe"
pause
