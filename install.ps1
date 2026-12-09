param([string]$KiCadVersion='10.0')
$ErrorActionPreference='Stop'
if ($KiCadVersion -notmatch '^\d+\.\d+$') { throw 'Invalid KiCad version.' }
$pluginSource = Join-Path $PSScriptRoot 'library_importer'
$pluginRoot = [IO.Path]::GetFullPath((Join-Path $env:APPDATA "kicad\$KiCadVersion\scripting\plugins"))
$pluginTarget = [IO.Path]::GetFullPath((Join-Path $pluginRoot 'library_importer'))
if (-not $pluginTarget.StartsWith($pluginRoot + [IO.Path]::DirectorySeparatorChar,[StringComparison]::OrdinalIgnoreCase)) { throw 'Invalid installation target.' }
$runtimeFiles = @('__init__.py','main.py','plugin.py','core.py','sexpr.py','libraries.py','gui.py','preview.py','model_preview.py','preview_geometry.py','native_preview_worker.py','settings.py','ui_controls.py','viewer.html','icon.svg','toolbar-24.png','toolbar-48.png','pcm-icon.png','README.md','LICENSE','THIRD_PARTY_NOTICES.txt')
foreach ($name in $runtimeFiles) {
    if (-not (Test-Path -LiteralPath (Join-Path $pluginSource $name))) { throw "Missing runtime file: $name" }
}
if (Test-Path -LiteralPath $pluginTarget) {
    $backupPath = Join-Path $env:APPDATA ("kicad\$KiCadVersion\plugin-backups\library-importer-" + (Get-Date -Format 'yyyyMMdd-HHmmss-fff'))
    New-Item -ItemType Directory -Path $backupPath -Force | Out-Null
    Copy-Item -LiteralPath $pluginTarget -Destination (Join-Path $backupPath 'library_importer') -Recurse
    Write-Output "Previous plugin copied to $backupPath"
}
New-Item -ItemType Directory -Path $pluginTarget -Force | Out-Null
foreach ($name in $runtimeFiles) { Copy-Item -LiteralPath (Join-Path $pluginSource $name) -Destination (Join-Path $pluginTarget $name) -Force }
Write-Output "Installed Library Importer 0.1.5: $pluginTarget"
Write-Output 'PCB Editor: reload action plugins or reopen, then Tools > External Plugins > Library Importer.'
