@echo off
cd /d "%~dp0"
echo [DongxiuSkin] Running all unit, property, and regression tests...
python -m unittest discover -s tests -v
echo.
if errorlevel 1 (
    echo [FAILED] Some tests failed!
) else (
    echo [OK] All tests passed!
)
pause
