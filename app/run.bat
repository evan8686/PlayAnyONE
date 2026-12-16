@echo off
title PlayAnyONE
chcp 65001 >nul
echo PlayAnyONE - Made with LOVE by Evan8686
cd /d %~dp0
py -m pip install -r requirements.txt
py main.py
pause
