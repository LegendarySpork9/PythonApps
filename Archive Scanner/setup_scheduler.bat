@echo off
schtasks /create ^
    /tn "Archive Scanner" ^
    /tr "\"%~dp0run.bat\"" ^
    /sc hourly ^
    /mo 1 ^
    /f
echo Task "Archive Scanner" created to run every hour.
pause
