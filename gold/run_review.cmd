@echo off
cd /d "%~dp0"
if not exist logs mkdir logs
"C:\Users\14583\AppData\Local\Programs\Python\Python311\python.exe" -m gold review --mail >> logs\review.log 2>&1
exit /b %ERRORLEVEL%