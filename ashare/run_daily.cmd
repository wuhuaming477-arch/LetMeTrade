@echo off
cd /d "%~dp0"
if not exist logs mkdir logs
"C:\Users\14583\AppData\Local\Programs\Python\Python311\python.exe" -m ashare daily --mail >> logs\daily.log 2>&1
exit /b %ERRORLEVEL%