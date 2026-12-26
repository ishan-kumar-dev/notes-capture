# Saves the image on the Windows clipboard (e.g. from Win+Shift+S) to a PNG file.
# Usage: powershell -NoProfile -STA -File scripts\save_clipboard_image.ps1 -OutFile <path.png>
# Prints the saved path, or exits 1 if the clipboard holds no image.
param([Parameter(Mandatory = $true)][string]$OutFile)

if ([System.IO.Path]::GetExtension($OutFile) -ne '.png') {
    Write-Error "OutFile must end in .png"
    exit 1
}
if (Test-Path -LiteralPath $OutFile) {
    Write-Error "OutFile already exists; refusing to overwrite it: $OutFile"
    exit 1
}

Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing

$image = [System.Windows.Forms.Clipboard]::GetImage()
if ($null -eq $image) {
    Write-Error "The clipboard doesn't contain an image."
    exit 1
}
$dir = Split-Path -Parent $OutFile
if ($dir -and -not (Test-Path $dir)) { New-Item -ItemType Directory -Path $dir | Out-Null }
$image.Save($OutFile, [System.Drawing.Imaging.ImageFormat]::Png)
$image.Dispose()
Write-Output (Resolve-Path $OutFile).Path
