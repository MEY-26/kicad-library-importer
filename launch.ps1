param([string]$SourcePath = '')
$ErrorActionPreference = 'Stop'
$runtimePath = Join-Path $env:ProgramFiles 'KiCad\10.0\bin\python.exe'
if (-not (Test-Path -LiteralPath $runtimePath)) { throw 'KiCad 10 Python was not found.' }
$env:LIBRARY_IMPORTER_HEADLESS = '1'
Push-Location $PSScriptRoot
try {
    if ($SourcePath) { & $runtimePath -m library_importer.main $SourcePath }
    else { & $runtimePath -m library_importer.main }
} finally { Pop-Location }
