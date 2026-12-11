@echo off
cd /d "%~dp0"
echo Instalando dependencias...
py -m pip install -r requirements.txt
if errorlevel 1 python -m pip install -r requirements.txt
echo.
echo Instalando opcionales (WGC y notificaciones)...
py -m pip install -r requirements-opcional.txt
if errorlevel 1 python -m pip install -r requirements-opcional.txt
echo.
echo Listo. Ahora ejecuta iniciar.bat
pause
