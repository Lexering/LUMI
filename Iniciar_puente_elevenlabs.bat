@echo off
chcp 65001 >nul
cd /d "%~dp0"
title Puente ElevenLabs - Lumi
echo Arrancando el puente ElevenLabs ^<-^> Lumi...
echo Recuerda: Lumi tiene que estar arrancado.
echo.
if exist "..\python\python.exe" (
  "..\python\python.exe" actions\elevenlabs_bridge.py
) else (
  python actions\elevenlabs_bridge.py
)
echo.
pause
