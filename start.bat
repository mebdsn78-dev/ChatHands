@echo off
cd /d "%~dp0"
if exist .venv\.installed goto run
echo First run: installing requirements...
py -3 -m venv .venv || python -m venv .venv || goto fail
.venv\Scripts\python.exe -m pip install -r requirements.txt || goto fail
echo ok> .venv\.installed
:run
.venv\Scripts\python.exe chathands.py
goto end
:fail
echo Setup failed. Install Python 3.10 or newer and try again.
:end
pause
