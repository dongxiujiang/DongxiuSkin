Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType=WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Foundation, ContentType=WindowsRuntime]
$null = [Windows.Storage.StorageFile, Windows.Foundation, ContentType=WindowsRuntime]
$null = [Windows.Globalization.Language, Windows.Foundation, ContentType=WindowsRuntime]

$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
})[0]

function Await-WinRt($WinRtTask, $ResultType) {
    $netTask = $asTaskGeneric.MakeGenericMethod($ResultType).Invoke($null, @($WinRtTask))
    $netTask.Wait(-1) | Out-Null
    return $netTask.Result
}

[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
[Console]::InputEncoding = [System.Text.Encoding]::UTF8

$engine = $null
try {
    $lang = [Windows.Globalization.Language]::new('zh-Hans-CN')
    $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage($lang)
} catch {
    $engine = $null
}
if ($null -eq $engine) {
    try {
        $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
    } catch {
        $engine = $null
    }
}

if ($null -eq $engine) {
    [Console]::WriteLine('UNAVAILABLE')
    exit 1
}

try {
    [System.Diagnostics.Process]::GetCurrentProcess().PriorityClass = [System.Diagnostics.ProcessPriorityClass]::BelowNormal
} catch {}

[Console]::WriteLine('READY')

while (($line = [Console]::ReadLine()) -ne $null) {
    $payload = $line.Trim()
    if ($payload -eq 'EXIT') { break }
    if (-not $payload) {
        [Console]::WriteLine('[]')
        continue
    }
    $ms = $null
    $stream = $null
    $bmp = $null
    try {
        if ($payload.StartsWith('B64:')) {
            $bytes = [Convert]::FromBase64String($payload.Substring(4))
            $ms = New-Object System.IO.MemoryStream (,$bytes)
            $stream = [System.IO.WindowsRuntimeStreamExtensions]::AsRandomAccessStream($ms)
        } else {
            if (-not (Test-Path -LiteralPath $payload)) {
                [Console]::WriteLine('[]')
                continue
            }
            $file = Await-WinRt ([Windows.Storage.StorageFile]::GetFileFromPathAsync($payload)) ([Windows.Storage.StorageFile])
            $stream = Await-WinRt ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
        }
        $decoder = Await-WinRt ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
        $bmp = Await-WinRt ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
        $res = Await-WinRt ($engine.RecognizeAsync($bmp)) ([Windows.Media.Ocr.OcrResult])
        $items = New-Object System.Collections.ArrayList
        foreach ($ln in $res.Lines) {
            $minX = 999999.0; $minY = 999999.0; $maxX = 0.0; $maxY = 0.0
            foreach ($w in $ln.Words) {
                $r = $w.BoundingRect
                if ($r.X -lt $minX) { $minX = $r.X }
                if ($r.Y -lt $minY) { $minY = $r.Y }
                if (($r.X + $r.Width) -gt $maxX) { $maxX = $r.X + $r.Width }
                if (($r.Y + $r.Height) -gt $maxY) { $maxY = $r.Y + $r.Height }
            }
            if ($maxX -gt $minX -and $maxY -gt $minY) {
                $null = $items.Add(@{
                    text = $ln.Text
                    box  = @([math]::Round($minX, 1), [math]::Round($minY, 1), [math]::Round($maxX, 1), [math]::Round($maxY, 1))
                })
            }
        }
        if ($items.Count -eq 0) {
            [Console]::WriteLine('[]')
        } else {
            $json = ConvertTo-Json -Compress -InputObject @($items)
            [Console]::WriteLine($json)
        }
    } catch {
        [Console]::WriteLine('[]')
    } finally {
        if ($null -ne $bmp) { try { $bmp.Dispose() } catch {} }
        if ($null -ne $stream) { try { $stream.Dispose() } catch {} }
        if ($null -ne $ms) { try { $ms.Dispose() } catch {} }
    }
}
