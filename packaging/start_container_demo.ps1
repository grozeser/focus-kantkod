param(
    [Parameter(Mandatory)][string]$FocusExe,
    [Parameter(Mandatory)][string]$ModelPackage,
    [string]$Profile = (Join-Path $env:LOCALAPPDATA 'Focus\ContainerModelDemo'),
    [string]$FFmpeg
)

$ErrorActionPreference = 'Stop'
$exe = (Resolve-Path -LiteralPath $FocusExe).Path
$package = (Resolve-Path -LiteralPath $ModelPackage).Path
$profilePath = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Profile)
$arguments = @('--real', '--data-dir', $profilePath)
if ($FFmpeg) {
    $arguments += @('--ffmpeg', (Resolve-Path -LiteralPath $FFmpeg).Path)
}

$manifest = Get-Content -LiteralPath (Join-Path $package 'model.json') -Raw | ConvertFrom-Json
if ($manifest.version -ne 'focus-032-container-lora-512') {
    throw 'Select the extracted focus-032-container-lora-512 package.'
}
New-Item -ItemType Directory -Force -Path $profilePath | Out-Null
$cameraFile = Join-Path $profilePath 'cameras.json'
if (!(Test-Path -LiteralPath $cameraFile)) {
    $cameraConfig = @'
[
  {
    "id": "container-pilot-import",
    "name": "Контейнеры · пилот LoRA",
    "agents": ["overflowing_container"]
  }
]
'@
    [IO.File]::WriteAllText($cameraFile, $cameraConfig)
}

$pointer = Join-Path $profilePath 'models\active.json'
$active = if (Test-Path -LiteralPath $pointer) {
    (Get-Content -LiteralPath $pointer -Raw | ConvertFrom-Json).version
}
if ($active -ne $manifest.version) {
    & $exe @arguments --install-model $package
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
}
& $exe @arguments
exit $LASTEXITCODE
