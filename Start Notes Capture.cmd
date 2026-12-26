@echo off
cd /d "%~dp0"
where pythonw >nul 2>nul || (echo Notes Capture needs Python, and Windows can't find it. & pause & exit /b 1)
start "" pythonw start_app.pyw
