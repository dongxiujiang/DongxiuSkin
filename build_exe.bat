@echo off
setlocal EnableExtensions
cd /d "%~dp0"

set "CSC=%WINDIR%\Microsoft.NET\Framework64\v4.0.30319\csc.exe"
if not exist "%CSC%" set "CSC=%WINDIR%\Microsoft.NET\Framework\v4.0.30319\csc.exe"

if not exist "%CSC%" (
  echo [ERROR] .NET Framework csc.exe not found. Launching directly via pythonw...
  start "" pythonw "%~dp0main.py"
  exit /b 0
)

echo Building dongxiuskin.exe ...
set "ICON_ARG="
if exist "%~dp0assets\dongxiuskin.ico" set "ICON_ARG=/win32icon:"%~dp0assets\dongxiuskin.ico""
"%CSC%" /nologo /target:winexe %ICON_ARG% /out:"%~dp0dongxiuskin.exe" /reference:System.Windows.Forms.dll /reference:System.Drawing.dll "%~dp0launcher\dongxiuskin_launcher.cs"
if errorlevel 1 (
  echo [ERROR] Failed to build dongxiuskin.exe!
  pause
  exit /b 1
)

if not exist "%~dp0dongxiuskin.exe" (
  echo [ERROR] dongxiuskin.exe was not created.
  pause
  exit /b 1
)

echo [OK] dongxiuskin.exe created! Starting...
start "" "%~dp0dongxiuskin.exe"
exit /b 0
