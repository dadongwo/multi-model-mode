@echo off
setlocal
set "SCRIPT_DIR=%~dp0"
if defined MMM_PY_BIN if exist "%MMM_PY_BIN%" set "PY_EXE=%MMM_PY_BIN%" & goto :run
if exist "%LOCALAPPDATA%\Programs\Python\Python313\python.exe" set "PY_EXE=%LOCALAPPDATA%\Programs\Python\Python313\python.exe" & goto :run
if exist "%LOCALAPPDATA%\Programs\Python\Python312\python.exe" set "PY_EXE=%LOCALAPPDATA%\Programs\Python\Python312\python.exe" & goto :run
if exist "%LOCALAPPDATA%\Programs\Python\Python311\python.exe" set "PY_EXE=%LOCALAPPDATA%\Programs\Python\Python311\python.exe" & goto :run
if exist "%LOCALAPPDATA%\Programs\Python\Python310\python.exe" set "PY_EXE=%LOCALAPPDATA%\Programs\Python\Python310\python.exe" & goto :run
for /f "delims=" %%P in ('where python.exe 2^>nul') do call :chk "%%P" & if defined PY_EXE goto :run
echo mmm-block.cmd: Python 3 executable not found (set MMM_PY_BIN). 1>&2
exit /b 1

:chk
echo %~1 | findstr /i "WindowsApps" >nul
if errorlevel 1 set "PY_EXE=%~1"
exit /b 0

:run
"%PY_EXE%" -X utf8 -I "%SCRIPT_DIR%mmm-block" %*
exit /b %ERRORLEVEL%
