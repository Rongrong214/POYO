$ErrorActionPreference = "Stop"
$ui = $PSScriptRoot
$dist = "$ui\dist\Poyo"
if (Test-Path "$ui\dist") { Remove-Item -Recurse -Force "$ui\dist" }
New-Item -ItemType Directory -Force "$dist\resources\app\renderer\fonts" | Out-Null
New-Item -ItemType Directory -Force "$dist\resources\app\renderer\locales" | Out-Null
Copy-Item -Recurse -Force "$ui\node_modules\electron\dist\*" $dist
Rename-Item "$dist\electron.exe" "Poyo.exe"
if ((Test-Path "$ui\rcedit.exe") -and (Test-Path "$ui\app.ico")) {
  & "$ui\rcedit.exe" "$dist\Poyo.exe" --set-icon "$ui\app.ico" --set-version-string "ProductName" "POYO Desktop AI Companion" --set-version-string "FileDescription" "POYO Desktop AI Companion"
}
Copy-Item -Force "$ui\main.js", "$ui\preload.js", "$ui\package.json" "$dist\resources\app\"
if (Test-Path "$ui\app.ico") { Copy-Item -Force "$ui\app.ico" "$dist\resources\app\" }
if (Test-Path "$ui\tray.png") { Copy-Item -Force "$ui\tray.png" "$dist\resources\app\" }
Copy-Item -Force "$ui\renderer\index.html", "$ui\renderer\settings.html", "$ui\renderer\shell.css", "$ui\renderer\i18n.js" "$dist\resources\app\renderer\"
if (Test-Path "$ui\renderer\locales") { Copy-Item -Recurse -Force "$ui\renderer\locales\*" "$dist\resources\app\renderer\locales\" }
if (Test-Path "$ui\renderer\fonts") { Copy-Item -Recurse -Force "$ui\renderer\fonts\*" "$dist\resources\app\renderer\fonts\" }
Write-Host "DIST_OK -> $dist"
