@echo off
cd /d "%~dp0"
"%WINDIR%\Microsoft.NET\Framework64\v4.0.30319\csc.exe" /nologo /optimize /platform:x64 /win32manifest:app.manifest /out:AttackSharkMacro-cs.exe Program.cs
pause
