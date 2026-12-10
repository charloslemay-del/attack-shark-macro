@echo off
:: Opens the Attack Shark Macro window with no console window.
:: Uses Attack Shark Macro.exe if present; otherwise falls back to Python (ui.py).
cd /d "%~dp0"

:: Prefer the standalone exe (no Python needed).
if exist "%~dp0Attack Shark Macro.exe" (
    start "" "%~dp0Attack Shark Macro.exe"
    exit /b
)
if exist "%~dp0dist\AttackSharkMacroUI.exe" (
    start "" "%~dp0dist\AttackSharkMacroUI.exe"
    exit /b
)

if exist "%~dp0.venv\Scripts\pythonw.exe" (
    start "" "%~dp0.venv\Scripts\pythonw.exe" "%~dp0ui.py"
    exit /b
)
where pyw >nul 2>&1
if %errorlevel% equ 0 (
    start "" pyw -3 "%~dp0ui.py"
    exit /b
)
where pythonw >nul 2>&1
if %errorlevel% equ 0 (
    start "" pythonw "%~dp0ui.py"
    exit /b
)
if exist "%~dp0dist\AttackSharkMacroUI.exe" (
    start "" "%~dp0dist\AttackSharkMacroUI.exe"
    exit /b
)
if exist "%~dp0AttackSharkMacroUI.exe" (
    start "" "%~dp0AttackSharkMacroUI.exe"
    exit /b
)

echo [ERROR] Python 3 was not found.
echo Install it from https://www.python.org/downloads/ and tick "Add python.exe to PATH".
pause
