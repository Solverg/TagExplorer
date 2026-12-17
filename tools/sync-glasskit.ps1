param([Parameter(Mandatory)][string]$GlassKitRoot)

$ErrorActionPreference = 'Stop'
$kit = (Resolve-Path -LiteralPath $GlassKitRoot).Path
$lib = Join-Path $kit 'dist\lib'
$target = Join-Path (Split-Path -Parent $PSScriptRoot) 'web\vendor\glasskit'
$metadata = Get-Content -Raw -LiteralPath (Join-Path $kit 'package.json') | ConvertFrom-Json
if ($metadata.name -ne 'glasskit' -or -not (Test-Path -LiteralPath (Join-Path $lib 'styles.css'))) {
    throw 'Expected a built GlassKit checkout. Run npm.cmd run check there first.'
}
New-Item -ItemType Directory -Force -Path (Join-Path $target 'components') | Out-Null
Copy-Item -Path "$lib\*.css","$lib\*.js" -Destination $target -Force
Copy-Item -Path "$lib\components\*.css" -Destination (Join-Path $target 'components') -Force
Copy-Item -LiteralPath (Join-Path $kit 'LICENSE'),(Join-Path $kit 'playground\public\backdrops\mountain-lake.webp') -Destination $target -Force
Write-Host "Imported GlassKit $($metadata.version). Review removed files and update THIRD_PARTY_NOTICES.md."
