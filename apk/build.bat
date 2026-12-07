@echo off
chcp 65001 >nul
setlocal
where bash >nul 2>nul
if errorlevel 1 (
    echo [错误] 需要 Git Bash（bash 不在 PATH 里）
    pause
    exit /b 1
)
bash "%~dp0build.sh" %*
if "%~1"=="" pause
