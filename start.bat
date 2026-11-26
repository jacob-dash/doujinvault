@echo off
rem Starts the DoujinVault server. Leave this window open (or minimised) while you browse.
title DoujinVault
cd /d "%~dp0"
:run
python server\vault.py
rem 75 = locked from the page: start again, locked.
if %errorlevel%==75 goto run
pause
