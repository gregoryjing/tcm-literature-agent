@echo off
chcp 65001 >nul
setlocal EnableExtensions
cd /d "%~dp0"
title 蒸馏名医 · 本地服务

echo.
echo   蒸馏名医 · 中台 / 用户端 / 开发端
echo   ----------------------------------------
echo.

rem 优先选择已经装好依赖的 Python；没有就选一个可用的，再提示安装。
set "PY="
if not defined PY (
  py -3 -c "import fastapi, uvicorn, pypdf" >nul 2>nul
  if not errorlevel 1 set "PY=py -3"
)
if not defined PY (
  python -c "import fastapi, uvicorn, pypdf" >nul 2>nul
  if not errorlevel 1 set "PY=python"
)
if not defined PY (
  py -3 -c "import sys" >nul 2>nul
  if not errorlevel 1 set "PY=py -3"
)
if not defined PY (
  python -c "import sys" >nul 2>nul
  if not errorlevel 1 set "PY=python"
)
if not defined PY (
  echo   [ERROR] Python 3 not found.
  echo   Please install Python 3.10+ and add it to PATH.
  pause
  exit /b 1
)

%PY% -c "import fastapi, uvicorn, pypdf" >nul 2>nul
if errorlevel 1 (
  echo   [提示] 当前 Python 缺少 Web 依赖：
  echo   %PY%
  echo   需要安装：fastapi uvicorn pypdf
  echo.
  set /p "ANS=是否现在安装? [Y/N] "
  if /i not "%ANS%"=="Y" (
    echo   已取消。请手动运行：
    echo   %PY% -m pip install fastapi uvicorn pypdf
    pause
    exit /b 1
  )
  if exist requirements.txt (
    %PY% -m pip install -r requirements.txt
  ) else (
    %PY% -m pip install fastapi uvicorn pypdf
  )
  if errorlevel 1 (
    echo   [ERROR] 安装失败。请检查网络后手动运行：
    echo   %PY% -m pip install fastapi uvicorn pypdf
    pause
    exit /b 1
  )
)

echo   正在启动...
%PY% scripts\web_launch.py
if errorlevel 1 pause
