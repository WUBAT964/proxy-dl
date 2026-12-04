@echo off
rem Windows launcher: start GUI without a console window.
setlocal
cd /d "%~dp0"
where pythonw >nul 2>&1
if %errorlevel% equ 0 (
    start "" pythonw "%~dp0proxydl_gui.py"
) else (
    where py >nul 2>&1
    if %errorlevel% equ 0 (
        start "" py -3 "%~dp0proxydl_gui.py"
    ) else (
        echo Python not found. Install Python 3.8+ from https://www.python.org/
        pause
    )
)
endlocal
