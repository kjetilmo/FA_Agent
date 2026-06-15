# Restart the FA Bot dashboard (localhost:8765)
Get-Process -Name python -ErrorAction SilentlyContinue |
    Where-Object { $_.CommandLine -like '*fabot.dashboard*' } |
    Stop-Process -Force

& 'C:\ProgramData\Anaconda3\python.exe' -m fabot.dashboard
