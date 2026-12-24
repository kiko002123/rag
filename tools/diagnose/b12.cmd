@echo off
setlocal
if not defined DEEPSEEK_TRIAL_SSH set /p "DEEPSEEK_TRIAL_SSH=SSH user@host: "
if not defined DEEPSEEK_TRIAL_SSH exit /b 2
echo Demo: http://127.0.0.1:18094/
echo Synthetic: http://127.0.0.1:18095/
ssh -N -o StrictHostKeyChecking=yes -o ExitOnForwardFailure=yes -o ServerAliveInterval=30 -L 127.0.0.1:18094:127.0.0.1:18094 -L 127.0.0.1:18095:127.0.0.1:18095 "%DEEPSEEK_TRIAL_SSH%"
