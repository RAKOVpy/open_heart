# Повторная сборка после изменений в исходных файлах. Нужен PowerShell 7.
$ErrorActionPreference = 'Stop'
Push-Location -LiteralPath $PSScriptRoot
try {
    $out = New-Item -ItemType Directory -Path 'Готово' -Force
    $archive = Join-Path $out.FullName 'open-heart-2027.zip'
    $preview = Join-Path $out.FullName 'Открытое сердце.html'
    $calendar = 'open-heart-2027.ics'
    $files = @('index.html', 'style.css', 'main.js', $calendar, 'assets',
               'compose.yaml', 'Dockerfile', '.dockerignore', '.env.example',
               'server.py', 'export.py', 'requirements.txt', 'README.md',
               'deploy.sh', 'deploy', 'compose.edge.yaml', 'reset.sh', 'reset.py',
               'excel.sh', 'templates')
    Compress-Archive -LiteralPath $files -DestinationPath $archive -Force

    # Одна автономная копия для просмотра и пересылки.
    $html = Get-Content -LiteralPath 'index.html' -Raw -Encoding UTF8
    $css = Get-Content -LiteralPath 'style.css' -Raw -Encoding UTF8
    $js = Get-Content -LiteralPath 'main.js' -Raw -Encoding UTF8
    $html = $html -replace '(?m)^  <meta property="og:image".*\r?\n', ''
    $html = $html.Replace('<link rel="stylesheet" href="style.css">', "<style>$css</style>")
    $html = $html.Replace('<script src="main.js" defer></script>', '')
    $html = $html.Replace('</body>', "<script>$js</script></body>")
    $mime = @{'.png'='image/png'; '.webp'='image/webp'; '.woff2'='font/woff2'; '.ics'='text/calendar'}
    $items = @(Get-ChildItem -LiteralPath 'assets' -File -Recurse) + (Get-Item -LiteralPath $calendar)
    foreach ($item in $items) {
        if ($item.Extension -eq '.txt') {
            $license = Get-Content -LiteralPath $item.FullName -Raw -Encoding UTF8
            $html = $html.Replace('</head>', "<!-- $license -->" + [Environment]::NewLine + '</head>')
            continue
        }
        $relative = [IO.Path]::GetRelativePath($PSScriptRoot, $item.FullName).Replace('\','/')
        $data = [Convert]::ToBase64String([IO.File]::ReadAllBytes($item.FullName))
        $url = 'data:' + $mime[$item.Extension] + ';base64,' + $data
        if ($item.Extension -eq '.ics') {
            $html = $html.Replace('href="' + $relative + '"', 'href="' + $url + '"')
        } else {
            $html = $html.Replace('"' + $relative + '"', '"' + $url + '"')
        }
    }
    [IO.File]::WriteAllText($preview, $html, [Text.UTF8Encoding]::new($false))
    Get-Item -LiteralPath $archive, $preview | Select-Object Name, Length
} finally {
    Pop-Location
}
