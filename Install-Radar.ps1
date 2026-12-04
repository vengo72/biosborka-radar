param(
    [string]$InstallRoot = (Join-Path $env:LOCALAPPDATA 'BiosborkaRadar\app-20261204-development-criteria'),
    [string]$Desktop = [Environment]::GetFolderPath('DesktopDirectory')
)

$ErrorActionPreference = 'Stop'
$runtimeArgs = @()
$pythonCommand = $null
$candidates = @(
    @{ Path = 'py.exe'; Arguments = @('-3') },
    @{ Path = 'python.exe'; Arguments = @() },
    @{ Path = (Join-Path $env:USERPROFILE '.cache\codex-runtimes\codex-primary-runtime\dependencies\python\python.exe'); Arguments = @() }
)
foreach ($candidate in $candidates) {
    $resolved = Get-Command $candidate.Path -ErrorAction SilentlyContinue
    if (!$resolved -or $resolved.Source -like '*\Microsoft\WindowsApps\python.exe') { continue }
    $candidateArgs = $candidate.Arguments
    & $resolved.Source @candidateArgs -c 'import sys; sys.exit(sys.version_info < (3, 10))' 2>$null
    if ($LASTEXITCODE -eq 0) {
        $pythonCommand = $resolved.Source
        $runtimeArgs = $candidateArgs
        break
    }
}
if (!$pythonCommand) { throw 'Python 3.10+ is required. Install Python and run this installer again.' }
if (!(Test-Path -LiteralPath (Join-Path $PSScriptRoot 'live_radar.py'))) {
    throw 'Extract the entire ZIP into one folder before opening the installer.'
}
Write-Host 'Installing Biosborka Radar for this Windows user...'
New-Item -ItemType Directory -Force -Path $InstallRoot | Out-Null

function Copy-PackageItem($packageRoot, $name, $destination) {
    # A package item keeps its relative path in the program folder; interpreter caches are not copied.
    $source = Join-Path $packageRoot $name
    if (!(Test-Path -LiteralPath $source)) { throw ('The package is incomplete, missing: ' + $name) }
    if (Test-Path -LiteralPath $source -PathType Leaf) {
        $target = Join-Path $destination $name
        New-Item -ItemType Directory -Force -Path (Split-Path -Parent $target) | Out-Null
        Copy-Item -LiteralPath $source -Destination $target -Force
        return
    }
    $folder = Join-Path $destination $name
    foreach ($item in Get-ChildItem -LiteralPath $source -Recurse -File) {
        if ($item.FullName -like '*\__pycache__\*') { continue }
        $target = Join-Path $folder $item.FullName.Substring($source.Length).TrimStart('\')
        New-Item -ItemType Directory -Force -Path (Split-Path -Parent $target) | Out-Null
        Copy-Item -LiteralPath $item.FullName -Destination $target -Force
    }
}

# The program needs only its own files, the registry adapters of the source-parsers skill,
# the card calculation, the dossiers and (when packed) the example runs.
$package = @(
    'radar_app.py', 'radar_codex.py', 'radar_dossier.py', 'live_radar.py', 'radar-interface.html', 'radar-icon.ico', 'requirements.txt', '.env.example',
    'Set-WeeklyRadar.ps1', 'radar_evidence.py', 'radar_economics.py',
    '.agents\skills\source-parsers\scripts', 'src\molecule_card',
    'knowledge\dossiers', 'knowledge\radar-molecules.json', 'knowledge\dossier-evidence.json'
)
foreach ($name in $package) { Copy-PackageItem $PSScriptRoot $name $InstallRoot }
if (Test-Path -LiteralPath (Join-Path $PSScriptRoot '.git')) {
    [IO.File]::WriteAllText((Join-Path $InstallRoot 'codex-project.txt'), $PSScriptRoot)
}
if (Test-Path -LiteralPath (Join-Path $PSScriptRoot 'examples')) {
    Copy-PackageItem $PSScriptRoot 'examples' $InstallRoot
}

$venv = Join-Path $InstallRoot '.venv'
$python = Join-Path $venv 'Scripts\python.exe'
if (!(Test-Path -LiteralPath $python)) {
    & $pythonCommand @runtimeArgs -m venv $venv
    if ($LASTEXITCODE -ne 0) { throw 'Could not create a Python environment.' }
}
Write-Host 'Checking collector dependencies...'
& $python -c 'import importlib.util, sys; sys.exit(importlib.util.find_spec(''pip'') is None)'
if ($LASTEXITCODE -ne 0) {
    Write-Host 'Restoring pip in the local Python environment...'
    & $python -m ensurepip --upgrade --default-pip
    if ($LASTEXITCODE -ne 0) { throw 'Could not restore pip. A full Python installation with ensurepip is required.' }
}
& $python -m pip install --disable-pip-version-check --requirement (Join-Path $InstallRoot 'requirements.txt')
if ($LASTEXITCODE -ne 0) { throw 'Dependencies could not be installed. Check your internet connection and retry.' }
Push-Location -LiteralPath $InstallRoot
try {
    & $python -X utf8 -c 'import live_radar, radar_app'
    if ($LASTEXITCODE -ne 0) { throw 'The installed radar failed its import check.' }
    Write-Host 'Radar import check passed.'
} finally {
    Pop-Location
}
if (!(Test-Path -LiteralPath $Desktop -PathType Container)) { throw 'Windows desktop folder could not be found.' }
$shell = New-Object -ComObject WScript.Shell
$label = ([string][char]0x411) + ([string][char]0x438) + ([string][char]0x43E) + ([string][char]0x441) + ([string][char]0x431) + ([string][char]0x43E) + ([string][char]0x440) + ([string][char]0x43A) + ([string][char]0x430)
$reportsName = $label + ' - ' + ([string][char]0x041E) + ([string][char]0x0442) + ([string][char]0x0447) + ([string][char]0x0451) + ([string][char]0x0442) + ([string][char]0x044B)
$reportsDir = Join-Path $Desktop $reportsName
New-Item -ItemType Directory -Force -Path $reportsDir | Out-Null
$shortcutPath = Join-Path $Desktop ($label + ' - Radar.lnk')
$shortcut = $shell.CreateShortcut($shortcutPath)
$shortcut.TargetPath = $python
$shortcut.Arguments = '-X utf8 "' + (Join-Path $InstallRoot 'radar_app.py') + '"'
$shortcut.WorkingDirectory = $InstallRoot
$shortcut.IconLocation = (Join-Path $InstallRoot 'radar-icon.ico') + ',0'
$shortcut.Description = 'Open Biosborka Radar'
$shortcut.WindowStyle = 7
$shortcut.Save()
if (!(Test-Path -LiteralPath $shortcutPath -PathType Leaf)) { throw 'The desktop shortcut was not created.' }
Write-Host ('Ready. Open the shortcut on the Windows desktop: ' + $shortcutPath)
Write-Host ('Excel reports are saved to: ' + $reportsDir)
