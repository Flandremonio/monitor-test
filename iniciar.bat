@echo off
cd /d "%~dp0"
py main.py
if errorlevel 9009 python main.py
if errorlevel 1 pause
