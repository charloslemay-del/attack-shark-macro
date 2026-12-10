@echo off
setlocal
cd /d "%~dp0"

:: Ask for Administrator rights so Windows UIPI does not block SendInput in elevated games
net session >nul 2>&1
if %errorlevel% neq 0 (
    powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
    exit /b
)

:: 1) A local virtual environment next to this script, if there is one
if exist "%~dp0.venv\Scripts\python.exe" (
    set "PY=%~dp0.venv\Scripts\python.exe"
    goto run
)

:: 2) The Python launcher (py.exe), installed by the python.org installer
where py >nul 2>&1
if %errorlevel% equ 0 (
    py -3 -c "import sys" >nul 2>&1
    if not errorlevel 1 (
        set "PY=py -3"
        goto run
    )
)

:: 3) python on PATH (skips the Microsoft Store stub, which fails this test)
where python >nul 2>&1
if %errorlevel% equ 0 (
    python -c "import sys" >nul 2>&1
    if not errorlevel 1 (
        set "PY=python"
        goto run
    )
)

:: 4) No Python: fall back to the prebuilt exe if it is here
if exist "%~dp0dist\AttackSharkMacro.exe" (
    "%~dp0dist\AttackSharkMacro.exe"
    goto end
)
if exist "%~dp0AttackSharkMacro.exe" (
    "%~dp0AttackSharkMacro.exe"
    goto end
)

echo [ERROR] Python 3 was not found.
echo Install it from https://www.python.org/downloads/ and tick "Add python.exe to PATH",
echo or put AttackSharkMacro.exe next to this file.
goto end

:run
echo Using: %PY%
%PY% "%~dp0macro.py"

:end
pause
endlocal
