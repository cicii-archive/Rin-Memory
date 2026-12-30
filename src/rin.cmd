@echo off
setlocal
python -B -X utf8 "%~dp0rin.py" %*
exit /b %errorlevel%
