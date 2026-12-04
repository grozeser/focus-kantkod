param(
    [string]$Payload = 'local/base-payload',
    [string]$ModelManifest = (Join-Path $PSScriptRoot 'model-base.json')
)

$ErrorActionPreference = 'Stop'
$model = Get-Content -Raw -Encoding utf8 -LiteralPath $ModelManifest | ConvertFrom-Json
$root = (New-Item -ItemType Directory -Force -Path $Payload).FullName
$manifestPath = Join-Path $root 'model.json'
if (Test-Path -LiteralPath $manifestPath) {
    $current = Get-Content -Raw -Encoding utf8 -LiteralPath $manifestPath | ConvertFrom-Json
    if ($current.version -ne $model.version) {
        throw "The payload already uses $($current.version). Choose another -Payload directory."
    }
}

function Test-Hash([string]$Path, [string]$Expected) {
    (Test-Path -PathType Leaf -LiteralPath $Path) -and ((Get-FileHash -LiteralPath $Path).Hash -eq $Expected)
}

function Get-VerifiedFile([string]$Url, [string]$Path, [string]$Expected) {
    if (Test-Hash $Path $Expected) {
        return
    }
    if (!$Url) {
        throw "Place the verified file at $Path. Then rerun this script."
    }
    $download = "$Path.part"
    & curl.exe -fsSL --retry 2 --output $download $Url
    if ($LASTEXITCODE -ne 0 -or -not (Test-Hash $download $Expected)) {
        throw "Download or SHA-256 verification failed: $Url"
    }
    Move-Item -LiteralPath $download -Destination $Path -Force
}

$llamaDir = Join-Path $root 'llama'
$engine = Join-Path $llamaDir $model.files.engine.filename
$neededDlls = @('ggml.dll', 'ggml-base.dll', 'ggml-cpu-x64.dll', 'llama.dll', 'mtmd.dll', 'libomp140.x86_64.dll')
$missingDlls = @($neededDlls | Where-Object { !(Test-Path -PathType Leaf -LiteralPath (Join-Path $llamaDir $_)) })
if ($missingDlls.Count -or -not (Test-Hash $engine $model.files.engine.sha256)) {
    $archive = Join-Path $root 'llama-b8188.zip'
    Get-VerifiedFile $model.files.engine_archive.url $archive $model.files.engine_archive.sha256
    Expand-Archive -LiteralPath $archive -DestinationPath $llamaDir -Force
    if (-not (Test-Hash $engine $model.files.engine.sha256)) {
        throw 'Incorrect SHA-256 for llama-server.exe.'
    }
    Remove-Item -LiteralPath $archive
}

$null = New-Item -ItemType Directory -Force -Path (Join-Path $root 'weights')
$checksums = @{engine = $model.files.engine.sha256}
foreach ($key in @('model', 'projector')) {
    $file = $model.files.$key
    $url = $file.url
    if (!$url -and $model.gguf_repo -and $model.gguf_revision) {
        $url = "https://huggingface.co/$($model.gguf_repo)/resolve/$($model.gguf_revision)/$($file.filename)?download=true"
    }
    Get-VerifiedFile $url (Join-Path $root "weights/$($file.filename)") $file.sha256
    $checksums[$key] = $file.sha256
}
$manifest = @{
    version = $model.version
    adapter = $model.adapter
    engine = "llama/$($model.files.engine.filename)"
    model = "weights/$($model.files.model.filename)"
    projector = "weights/$($model.files.projector.filename)"
    sha256 = $checksums
}
$manifest | ConvertTo-Json | Set-Content -Encoding utf8 -LiteralPath "$manifestPath.part"
Move-Item -LiteralPath "$manifestPath.part" -Destination $manifestPath -Force
Write-Output "$($model.version) payload ready at $root"
