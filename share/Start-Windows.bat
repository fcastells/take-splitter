@echo off
cd /d "%~dp0"
title Take Splitter
set PY=
where py >nul 2>nul && py -3 --version >nul 2>nul && set PY=py -3
if not defined PY where python >nul 2>nul && python --version >nul 2>nul && set PY=python
if not defined PY (
  echo.
  echo Python 3 was not found on this computer.
  echo Install it from https://www.python.org/downloads/
  echo During setup, tick "Add python.exe to PATH", then double-click this file again.
  echo.
  pause
  exit /b 1
)
echo Starting Take Splitter. Your browser will open by itself.
echo Keep this window open while you work; close it to stop the program.
echo.
%PY% take_splitter.py %*
if errorlevel 1 pause
