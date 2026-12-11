@echo off
chcp 65001 >nul
title UpdateHub DEV (pywebview)
cd /d "%~dp0"
echo Starting UpdateHub in DEV mode (window)...
echo.
python window.py
echo.
echo [exited] press any key to close
pause >nul
