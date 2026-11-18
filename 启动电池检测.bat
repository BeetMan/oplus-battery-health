@echo off
setlocal
cd /d "%~dp0"

where pyw >nul 2>nul
if not errorlevel 1 goto run_pyw
where pythonw >nul 2>nul
if not errorlevel 1 goto run_pythonw

echo [OPlus Battery Health] Python 3 was not found.
echo Install Python from https://www.python.org/downloads/windows/ and enable Tcl/Tk.
pause
exit /b 1

:run_pyw
start "" pyw -3 "%~dp0battery_gui.py"
exit /b 0

:run_pythonw
start "" pythonw "%~dp0battery_gui.py"
exit /b 0
