# Builds build\installer\NotesCaptureSetup-<version>.exe. Needs Python 3.13 and Inno Setup 6 (winget install JRSoftware.InnoSetup).
$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot -Parent
$python = "$root\build\venv\Scripts\python.exe"
function Check { if ($LASTEXITCODE) { throw "The last step failed with code $LASTEXITCODE." } }

$iscc = "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe", "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe" |
    Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $iscc) { throw 'Inno Setup 6 is not installed. Run: winget install JRSoftware.InnoSetup' }

if (-not (Test-Path $python)) {
    python -m venv "$root\build\venv"; Check
    & $python -m pip install --disable-pip-version-check -r "$PSScriptRoot\requirements.txt"; Check
}
Push-Location $root
try {
    & $python -c "from notes_capture.app.tray import icon_image; from PIL import Image; icon_image().resize((256, 256), Image.LANCZOS).save('build/NotesCapture.ico', sizes=[(s, s) for s in (16, 24, 32, 48, 64, 128, 256)])"; Check
    $version = & $python -c "import notes_capture; print(notes_capture.__version__)"; Check
    & $python -m PyInstaller --noconfirm --log-level ERROR --distpath build\dist --workpath build\work packaging\NotesCapture.spec; Check
    & $iscc /Qp "/DAppVersion=$version" packaging\NotesCapture.iss; Check
    Get-Item "build\installer\NotesCaptureSetup-$version.exe" | Select-Object FullName, @{n = 'MB'; e = { [math]::Round($_.Length / 1MB, 1) } } | Format-List
}
finally { Pop-Location }
