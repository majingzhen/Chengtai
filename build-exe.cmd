@echo off
setlocal
where py.exe >nul 2>nul
if errorlevel 1 (
    python -X utf8 "%~dp0scripts/build_exe.py"
) else (
    py -3 -X utf8 "%~dp0scripts/build_exe.py"
)
exit /b %errorlevel%
