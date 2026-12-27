@echo off
rem Makes "Sub Studio" shortcuts with the app's icon: on the desktop, in the Start menu and in this folder.
rem Only in one folder: make_shortcut.bat "D:\Some folder"
rem They start cmd.exe (not the .bat itself), because Windows pins only programs to the taskbar.
set "SS_DIR=%~dp0"
set "SS_TO=%~1"
rem Shell.Application, not WScript.Shell: the older one fails in folders with Persian or other non-Latin names.
powershell -NoProfile -Command "$ErrorActionPreference='Stop'; $d=$env:SS_DIR.TrimEnd('\'); $to=@($env:SS_TO); if(-not $env:SS_TO){$to=@([Environment]::GetFolderPath('Desktop'),[Environment]::GetFolderPath('Programs'),$d)}; $sh=New-Object -ComObject Shell.Application; foreach($t in $to){ $p=Join-Path $t 'Sub Studio.lnk'; [IO.File]::WriteAllBytes($p, [byte[]]@()); $s=$sh.NameSpace($t).ParseName('Sub Studio.lnk').GetLink; $s.Path=$env:ComSpec; $s.Arguments='/d /c .\run.bat'; $s.WorkingDirectory=$d; $s.SetIconLocation((Join-Path $d 'static\icon.ico'),0); $s.ShowCommand=7; $s.Description='Sub Studio'; $s.Save($p); Write-Host ('Shortcut created: ' + $p) }"
if not defined SS_QUIET pause
