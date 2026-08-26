[CmdletBinding()]
param(
    [string]$EdgePath = ""
)

$ErrorActionPreference = "Stop"
$projectRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$svgPath = Join-Path $projectRoot "assets\streamsave-icon.svg"
$previewPath = Join-Path $projectRoot "assets\streamsave-icon-256.png"
$icoPath = Join-Path $projectRoot "streamsave.ico"

if (-not (Test-Path -LiteralPath $svgPath)) {
    throw "Icon source not found: $svgPath"
}

if (-not $EdgePath) {
    $edgeCandidates = @(
        (Join-Path ${env:ProgramFiles(x86)} "Microsoft\Edge\Application\msedge.exe"),
        (Join-Path $env:ProgramFiles "Microsoft\Edge\Application\msedge.exe"),
        (Join-Path $env:LOCALAPPDATA "Microsoft\Edge\Application\msedge.exe")
    )
    $EdgePath = $edgeCandidates | Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1
}

if (-not $EdgePath -or -not (Test-Path -LiteralPath $EdgePath)) {
    throw "Microsoft Edge was not found. Pass its path with -EdgePath."
}

$tempRoot = [System.IO.Path]::GetFullPath([System.IO.Path]::GetTempPath())
$tempDir = Join-Path $tempRoot ("streamsave-icon-" + [Guid]::NewGuid().ToString("N"))
[System.IO.Directory]::CreateDirectory($tempDir) | Out-Null

try {
    $sizes = @(16, 24, 32, 48, 64, 128, 256)
    $images = @()
    $svgUri = [Uri]::new($svgPath).AbsoluteUri

    foreach ($size in $sizes) {
        $pngPath = Join-Path $tempDir "icon-$size.png"
        $htmlPath = Join-Path $tempDir "icon-$size.html"
        $html = @"
<!doctype html>
<html>
<head>
  <meta charset="utf-8">
  <style>
    html, body { width: ${size}px; height: ${size}px; margin: 0; overflow: hidden; background: transparent; }
    img { display: block; width: ${size}px; height: ${size}px; }
  </style>
</head>
<body><img src="$svgUri" alt=""></body>
</html>
"@
        [System.IO.File]::WriteAllText($htmlPath, $html, [System.Text.UTF8Encoding]::new($false))
        $htmlUri = [Uri]::new($htmlPath).AbsoluteUri
        $arguments = @(
            "--headless=new",
            "--disable-gpu",
            "--hide-scrollbars",
            "--force-device-scale-factor=1",
            "--default-background-color=00000000",
            "--window-size=$size,$size",
            "--screenshot=$pngPath",
            $htmlUri
        )
        $process = Start-Process -FilePath $EdgePath -ArgumentList $arguments -WindowStyle Hidden -Wait -PassThru
        if ($process.ExitCode -ne 0 -or -not (Test-Path -LiteralPath $pngPath)) {
            throw "Failed to render the ${size}px icon."
        }

        $pngBytes = [System.IO.File]::ReadAllBytes($pngPath)
        if ($pngBytes.Length -lt 24) {
            throw "The ${size}px icon output is not a valid PNG."
        }

        $width = ([UInt32]$pngBytes[16] -shl 24) -bor ([UInt32]$pngBytes[17] -shl 16) -bor ([UInt32]$pngBytes[18] -shl 8) -bor [UInt32]$pngBytes[19]
        $height = ([UInt32]$pngBytes[20] -shl 24) -bor ([UInt32]$pngBytes[21] -shl 16) -bor ([UInt32]$pngBytes[22] -shl 8) -bor [UInt32]$pngBytes[23]
        if ($width -ne $size -or $height -ne $size) {
            throw "Expected ${size}x${size}, got ${width}x${height}."
        }

        $images += [PSCustomObject]@{
            Size = $size
            Path = $pngPath
            Bytes = $pngBytes
        }
    }

    $stream = [System.IO.MemoryStream]::new()
    $writer = [System.IO.BinaryWriter]::new($stream)
    try {
        $writer.Write([UInt16]0)
        $writer.Write([UInt16]1)
        $writer.Write([UInt16]$images.Count)

        $offset = 6 + (16 * $images.Count)
        foreach ($image in $images) {
            $dimension = if ($image.Size -eq 256) { 0 } else { $image.Size }
            $writer.Write([Byte]$dimension)
            $writer.Write([Byte]$dimension)
            $writer.Write([Byte]0)
            $writer.Write([Byte]0)
            $writer.Write([UInt16]1)
            $writer.Write([UInt16]32)
            $writer.Write([UInt32]$image.Bytes.Length)
            $writer.Write([UInt32]$offset)
            $offset += $image.Bytes.Length
        }

        foreach ($image in $images) {
            $writer.Write($image.Bytes)
        }

        $writer.Flush()
        [System.IO.File]::WriteAllBytes($icoPath, $stream.ToArray())
    }
    finally {
        $writer.Dispose()
        $stream.Dispose()
    }

    Copy-Item -LiteralPath ($images | Where-Object Size -eq 256).Path -Destination $previewPath -Force
    Write-Host "Generated: $icoPath"
    Write-Host "Preview:   $previewPath"
}
finally {
    $resolvedTempDir = [System.IO.Path]::GetFullPath($tempDir)
    if ($resolvedTempDir.StartsWith($tempRoot, [System.StringComparison]::OrdinalIgnoreCase) -and [System.IO.Directory]::Exists($resolvedTempDir)) {
        [System.IO.Directory]::Delete($resolvedTempDir, $true)
    }
}
