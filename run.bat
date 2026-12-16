@echo off
setlocal EnableExtensions
cd /d "%~dp0"

if not exist "%~dp0dongxiuskin.exe" (
  set "CSC=%WINDIR%\Microsoft.NET\Framework64\v4.0.30319\csc.exe"
  if not exist "%CSC%" set "CSC=%WINDIR%\Microsoft.NET\Framework\v4.0.30319\csc.exe"
  if exist "%CSC%" (
    set "ICON_ARG="
    if exist "%~dp0assets\dongxiuskin.ico" set "ICON_ARG=/win32icon:"%~dp0assets\dongxiuskin.ico""
    "%CSC%" /nologo /target:winexe %ICON_ARG% /out:"%~dp0dongxiuskin.exe" /reference:System.Windows.Forms.dll /reference:System.Drawing.dll "%~dp0launcher\dongxiuskin_launcher.cs"
    if errorlevel 1 (
      echo [ERROR] Build dongxiuskin.exe failed.
      pause
      exit /b 1
    )
  )
)

if exist "%~dp0dongxiuskin.exe" (
  start "" "%~dp0dongxiuskin.exe"
  exit /b 0
)

start "" pythonw "%~dp0main.py"
if errorlevel 1 (
  python "%~dp0main.py"
  pause
)
