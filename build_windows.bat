@echo off
setlocal
cd /d "%~dp0"

where py >nul 2>nul
if not errorlevel 1 goto run_py
where python >nul 2>nul
if not errorlevel 1 goto run_python
echo Python 3 was not found. Install it from https://www.python.org/downloads/windows/
pause
exit /b 1

:run_py
py -3 -m pip install -r requirements-build.txt
if errorlevel 1 goto failed
py -3 build_windows.py
if errorlevel 1 goto failed
goto success

:run_python
python -m pip install -r requirements-build.txt
if errorlevel 1 goto failed
python build_windows.py
if errorlevel 1 goto failed
goto success

:failed
echo.
echo Build failed. Review the error messages above.
pause
exit /b 1

:success
echo.
echo Built dist\OPlusBatteryHealth\OPlusBatteryHealth.exe
echo Package: dist\OPlusBatteryHealth-Windows.zip
pause
