# Add Mahiki to the Start menu (for this user). Run from the unzipped folder:
#   powershell -ExecutionPolicy Bypass -File .\Add-StartMenuShortcut.ps1
# Add -Desktop to also put a shortcut on the desktop.
param([switch]$Desktop)
$ErrorActionPreference = "Stop"
$exe = Join-Path $PSScriptRoot "Mahiki\Mahiki.exe"
if (-not (Test-Path $exe)) { throw "Cannot find $exe. Unzip the whole folder first." }
$shell = New-Object -ComObject WScript.Shell
$targets = @(Join-Path ([Environment]::GetFolderPath("StartMenu")) "Programs\Mahiki.lnk")
if ($Desktop) { $targets += Join-Path ([Environment]::GetFolderPath("Desktop")) "Mahiki.lnk" }
foreach ($path in $targets) {
    $link = $shell.CreateShortcut($path)
    $link.TargetPath = $exe
    $link.WorkingDirectory = Split-Path $exe
    $link.IconLocation = "$exe,0"
    $link.Description = "Mahiki, your local AI companion"
    $link.Save()
    Write-Host "Created $path"
}
Write-Host "To pin to the taskbar: start Mahiki, then right-click its taskbar icon and choose Pin to taskbar."
