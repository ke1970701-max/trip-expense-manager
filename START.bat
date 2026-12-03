@echo off
setlocal
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" goto deps
where py >nul 2>nul
if errorlevel 1 goto usepython
py -3 -m venv .venv
if errorlevel 1 goto fail
goto deps
:usepython
python -m venv .venv
if errorlevel 1 goto fail
:deps
".venv\Scripts\python.exe" -c "import gradio, PIL; assert gradio.__version__.split('.')[0]=='6'" >nul 2>nul
if not errorlevel 1 goto run
".venv\Scripts\python.exe" -m pip install "gradio>=6,<7" Pillow
if errorlevel 1 goto fail
:run
".venv\Scripts\python.exe" app.py
if errorlevel 1 goto fail
exit /b 0
:fail
echo Setup or startup failed. Please check the message above.
pause
exit /b 1
