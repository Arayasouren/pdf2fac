# Run project scripts with UTF-8 in this process and all Python children.
$python = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
$before = $env:PYTHONUTF8
try {
    $env:PYTHONUTF8 = '1'
    & $python @args
    $code = $LASTEXITCODE
} finally {
    $env:PYTHONUTF8 = $before
}
exit $code
