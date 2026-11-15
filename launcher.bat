@echo off
chcp 65001 >nul
setlocal enabledelayedexpansion

title IndexTTS-API
cd /d "%~dp0"

rem -------------------------------------------------------------
rem Default settings (can be modified here or passed via CLI args)
rem Examples:
rem   launcher.bat                       -> Start with 0.0.0.0:8001
rem   launcher.bat 8005                  -> Shortcut to specify port 8005
rem   launcher.bat --port 8005           -> Specify port 8005
rem   launcher.bat --listen 127.0.0.1    -> Specify listen IP
rem   launcher.bat --listen 127.0.0.1 --port 8005 -r
rem -------------------------------------------------------------
set "PORT=8001"
set "IP=0.0.0.0"
set "EXTRA_ARGS="

:parse_args
if "%~1"=="" goto start_setup

rem Shortcut: if argument does not start with '-', treat as port
set "FIRST_ARG=%~1"
if not "!FIRST_ARG:~0,1!"=="-" (
    set "PORT=%~1"
    shift
    goto parse_args
)

if /i "%~1"=="--port" (
    if not "%~2"=="" (
        set "PORT=%~2"
        shift
        shift
        goto parse_args
    )
)

if /i "%~1"=="-port" (
    if not "%~2"=="" (
        set "PORT=%~2"
        shift
        shift
        goto parse_args
    )
)

if /i "%~1"=="-p" (
    if not "%~2"=="" (
        set "PORT=%~2"
        shift
        shift
        goto parse_args
    )
)

if /i "%~1"=="--listen" (
    if not "%~2"=="" (
        set "NEXT_ARG=%~2"
        if "!NEXT_ARG:~0,1!"=="-" (
            set "IP=0.0.0.0"
            shift
            goto parse_args
        ) else (
            set "IP=%~2"
            shift
            shift
            goto parse_args
        )
    ) else (
        set "IP=0.0.0.0"
        shift
        goto parse_args
    )
)

if /i "%~1"=="-listen" (
    if not "%~2"=="" (
        set "NEXT_ARG=%~2"
        if "!NEXT_ARG:~0,1!"=="-" (
            set "IP=0.0.0.0"
            shift
            goto parse_args
        ) else (
            set "IP=%~2"
            shift
            shift
            goto parse_args
        )
    ) else (
        set "IP=0.0.0.0"
        shift
        goto parse_args
    )
)

if /i "%~1"=="--host" (
    if not "%~2"=="" (
        set "IP=%~2"
        shift
        shift
        goto parse_args
    )
)

if /i "%~1"=="-host" (
    if not "%~2"=="" (
        set "IP=%~2"
        shift
        shift
        goto parse_args
    )
)

if /i "%~1"=="-ip" (
    if not "%~2"=="" (
        set "IP=%~2"
        shift
        shift
        goto parse_args
    )
)

set "EXTRA_ARGS=!EXTRA_ARGS! %1"
shift
goto parse_args

:start_setup
if not exist "%~dp0main.py" (
    echo.
    echo [Error] main.py not found in %~dp0
    echo.
    pause
    exit /b 1
)

rem -------------------------------------------------------------
rem Detect Python environment (.venv -> python3* -> system python)
rem -------------------------------------------------------------
set "PYTHON_EXE="

if exist "%~dp0.venv\python.exe" (
    set "PYTHON_EXE=%~dp0.venv\python.exe"
    set "PATH=%~dp0.venv;%~dp0.venv\Scripts;%~dp0.venv\Library\bin;!PATH!"
    echo [Environment] Found .venv python: %~dp0.venv
    goto python_found
)

if exist "%~dp0.venv\Scripts\python.exe" (
    set "PYTHON_EXE=%~dp0.venv\Scripts\python.exe"
    if exist "%~dp0.venv\Scripts\activate.bat" (
        call "%~dp0.venv\Scripts\activate.bat" >nul 2>&1
    )
    echo [Environment] Found standard .venv: %~dp0.venv
    goto python_found
)

for /d %%D in ("%~dp0python3*") do (
    if exist "%%D\python.exe" (
        set "PYTHON_EXE=%%D\python.exe"
        set "PATH=%%D;%%D\Scripts;%%D\Library\bin;!PATH!"
        echo [Environment] Found embedded python: %%D
        goto python_found
    )
)

where python >nul 2>&1
if !errorlevel! equ 0 (
    for /f "delims=" %%I in ('where python') do (
        set "PYTHON_EXE=%%I"
        echo [Environment] Found system python: !PYTHON_EXE!
        goto python_found
    )
)

echo.
echo [Error] Python executable not found!
echo Please ensure .venv or python3* directory exists, or Python is installed in PATH.
echo.
pause
exit /b 1

:python_found
rem -------------------------------------------------------------
rem Launch Service
rem -------------------------------------------------------------
echo [Launcher] Starting IndexTTS-API on !IP!:!PORT! ...
echo [Command] "!PYTHON_EXE!" main.py --host !IP! --port !PORT!!EXTRA_ARGS!
echo.

"!PYTHON_EXE!" main.py --host !IP! --port !PORT!!EXTRA_ARGS!

if !errorlevel! neq 0 (
    echo.
    echo [Notice] Service exited with code !errorlevel!.
    pause
)

endlocal
