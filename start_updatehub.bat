@echo off
chcp 65001 >nul
title UpdateHub
cd /d "%~dp0"
echo Starting UpdateHub (server mode)...
start "" http://127.0.0.1:8765
python server.py
pause
