@echo off
rem Starts Sub Studio. Without Python it offers to install it; everything else is downloaded inside the app.
cd /d "%~dp0"
set "PY="
python -c "" >nul 2>nul && set "PY=python"
if not defined PY py -3 -c "" >nul 2>nul && set "PY=py -3"
if defined PY goto run
echo Sub Studio needs Python, which is not on this computer yet (free, python.org).
choice /c YN /m "Install it now"
if errorlevel 2 goto end
winget install -e --id Python.Python.3.13 --scope user
set "PY="%LocalAppData%\Programs\Python\Python313\python.exe""
if exist "%LocalAppData%\Programs\Python\Python313\python.exe" goto run
echo Python was not installed. Get it from https://www.python.org/downloads/ and start this file again.
goto end
:run
%PY% main.py %*
if not errorlevel 1 exit /b
:end
pause
