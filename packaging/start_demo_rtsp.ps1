param(
    [Parameter(Mandatory)][string]$FFmpeg,
    [Parameter(Mandatory)][string]$MediaMTX,
    [Parameter(Mandatory)][string]$Image,
    [ValidateRange(1024, 65535)][int]$Port = 8554
)

$ErrorActionPreference = 'Stop'
$encoder = (Resolve-Path -LiteralPath $FFmpeg).Path
$server = (Resolve-Path -LiteralPath $MediaMTX).Path
$photo = (Resolve-Path -LiteralPath $Image).Path
$target = "rtsp://127.0.0.1:$Port/focus"
$config = New-TemporaryFile
$process = $null
try {
    @"
logLevel: warn
rtspAddress: 127.0.0.1:$Port
rtspTransports: [tcp]
rtmp: no
hls: no
webrtc: no
srt: no
moq: no
paths:
  focus:
    source: publisher
"@ | Set-Content -LiteralPath $config.FullName -Encoding ascii
    $bound = [Net.Sockets.TcpListener]::new([Net.IPAddress]::Loopback, $Port)
    $bound.Start()
    $bound.Stop()
    $process = Start-Process -FilePath $server -ArgumentList ('"' + $config.FullName + '"') -WindowStyle Hidden -PassThru
    $deadline = (Get-Date).AddSeconds(6)
    do {
        if ($process.HasExited) { throw 'MediaMTX failed to start.' }
        $socket = [Net.Sockets.TcpClient]::new()
        try {
            $socket.Connect('127.0.0.1', $Port)
            $online = $true
        } catch [Net.Sockets.SocketException] {
            Start-Sleep -Milliseconds 150
        } finally {
            $socket.Dispose()
        }
    } until ($online -or (Get-Date) -ge $deadline)
    if (!$online) { throw 'MediaMTX did not open the local port.' }
    Write-Output $target
    & $encoder -nostdin -hide_banner -loglevel warning -re -loop 1 -framerate 5 -i $photo -an -vf 'scale=trunc(iw/2)*2:trunc(ih/2)*2' -c:v libx264 -pix_fmt yuv420p -tune zerolatency -preset ultrafast -g 5 -rtsp_transport tcp -f rtsp $target
    if ($LASTEXITCODE -ne 0) { throw "FFmpeg exit code $LASTEXITCODE" }
} finally {
    if ($process -and !$process.HasExited) { Stop-Process -Id $process.Id }
    Remove-Item -LiteralPath $config.FullName -ErrorAction SilentlyContinue
}
