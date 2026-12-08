@echo off
rem Checks the sites that block GitHub's servers; Windows Task Scheduler runs this every 20 minutes.
rem Needs the DISCORD_WEBHOOK_URL user environment variable (setx). Output goes to watch-local.log.
cd /d "%~dp0"
echo ==== %date% %time% >> watch-local.log
"C:\Python312\python.exe" watch.py --sites alio,domoplius,skelbiu --seen seen-local.json >> watch-local.log 2>&1
