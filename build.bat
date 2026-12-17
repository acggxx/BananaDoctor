@echo off
cd /d "%~dp0"
python -m PyInstaller --noconfirm --clean --onefile --windowed --uac-admin --name BananaDoctor --icon "assets\icon.ico" bananadoctor.py
if errorlevel 1 exit /b 1
echo.
echo Built: %~dp0dist\BananaDoctor.exe
