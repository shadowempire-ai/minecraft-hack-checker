$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

py -3 -m pip install -r requirements-build.txt
if ($LASTEXITCODE -ne 0) {
    throw "Could not install the Windows build requirements."
}

py -3 -m PyInstaller `
    --noconfirm `
    --clean `
    --onefile `
    --windowed `
    --name "Minecraft Hack Checker" `
    --add-data "$PSScriptRoot\assets;assets" `
    --distpath "dist" `
    --workpath "build\pyinstaller" `
    --specpath "build" `
    "app.py"
if ($LASTEXITCODE -ne 0) {
    throw "The Windows executable build failed."
}

$compiler = (Get-Command ISCC.exe -ErrorAction SilentlyContinue).Source
if (-not $compiler) {
    $compilerCandidates = @(
        (Join-Path $env:LOCALAPPDATA "Programs\Inno Setup 6\ISCC.exe"),
        (Join-Path ${env:ProgramFiles(x86)} "Inno Setup 6\ISCC.exe"),
        (Join-Path $env:ProgramFiles "Inno Setup 6\ISCC.exe")
    )
    $compiler = $compilerCandidates | Where-Object { Test-Path $_ } | Select-Object -First 1
}
if (-not $compiler) {
    throw "Inno Setup 6 is required to build the installer."
}

& $compiler "/Qp" "installer.iss"
if ($LASTEXITCODE -ne 0) {
    throw "The Windows installer build failed."
}

Write-Host "Built: $PSScriptRoot\dist\installer\Minecraft-Hack-Checker-Setup.exe"
