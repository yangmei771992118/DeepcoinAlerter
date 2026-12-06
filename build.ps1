$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot

$version = '0.0.0'
$initPath = Join-Path $PSScriptRoot 'app\__init__.py'
if (Test-Path $initPath) {
    $initText = [System.IO.File]::ReadAllText($initPath)
    $match = [regex]::Match($initText, "__version__\s*=\s*'([0-9]+\.[0-9]+\.[0-9]+)'")
    if ($match.Success) { $version = $match.Groups[1].Value }
}

$py = Join-Path $env:LOCALAPPDATA 'Programs\Python\Python312\python.exe'
if (-not (Test-Path $py)) {
    $pythonCommand = Get-Command python -ErrorAction SilentlyContinue
    if ($null -eq $pythonCommand) { throw '未找到 Python，请安装 Python 3.12 或加入 PATH' }
    $py = $pythonCommand.Source
}

$iscc = Join-Path $env:LOCALAPPDATA 'Programs\Inno Setup 6\ISCC.exe'
if (-not (Test-Path $iscc)) {
    $isccCommand = Get-Command ISCC.exe -ErrorAction SilentlyContinue
    if ($null -eq $isccCommand) { throw '未找到 Inno Setup 6（ISCC.exe），请先安装' }
    $iscc = $isccCommand.Source
}

$prevEap = $ErrorActionPreference
$ErrorActionPreference = 'Continue'
& $py -m PyInstaller --noconfirm --clean --windowed --name DeepcoinAlerter `
    --add-data "assets/app_icon.svg;assets" `
    --add-data "assets/alert.wav;assets" `
    --exclude-module pytest --exclude-module _pytest --exclude-module pygments `
    --exclude-module doctest --exclude-module pdb --exclude-module bdb `
    --exclude-module unittest --exclude-module tkinter --exclude-module lib2to3 `
    --exclude-module setuptools --exclude-module PySide6.QtQml --exclude-module PySide6.QtQuick `
    --exclude-module PySide6.QtQuickWidgets --exclude-module PySide6.QtPdf `
    main.py 2>&1
$pyiExit = $LASTEXITCODE
$ErrorActionPreference = $prevEap
if ($pyiExit -ne 0) { throw "PyInstaller failed" }

Remove-Item "dist\DeepcoinAlerter\_internal\PySide6\translations" -Recurse -Force -ErrorAction SilentlyContinue
$unusedQt = @('Qt6Pdf.dll', 'Qt6Qml.dll', 'Qt6QmlMeta.dll', 'Qt6QmlModels.dll', 'Qt6QmlWorkerScript.dll', 'Qt6Quick.dll')
foreach ($name in $unusedQt) {
    Remove-Item "dist\DeepcoinAlerter\_internal\PySide6\$name" -Force -ErrorAction SilentlyContinue
    Remove-Item "dist\DeepcoinAlerter\_internal\$name" -Force -ErrorAction SilentlyContinue
}
Remove-Item "dist\DeepcoinAlerter\_internal\PySide6\plugins\imageformats\qpdf.dll" -Force -ErrorAction SilentlyContinue

$prevEap = $ErrorActionPreference
$ErrorActionPreference = 'Continue'
& $iscc "install.iss" 2>&1 | Out-Null
$isccExit = $LASTEXITCODE
$ErrorActionPreference = $prevEap
if ($isccExit -ne 0) { throw "Inno Setup failed" }

$installer = Join-Path $PSScriptRoot "installer\DeepcoinAlerter-Setup-$version.exe"
if (-not (Test-Path $installer)) { throw "安装包未生成：$installer" }
Write-Host "Build finished: $installer"
