@echo off
rem Starts the DoujinVault server. Leave this window open (or minimised) while you browse.
title DoujinVault
cd /d "%~dp0"
python server\vault.py
pause
