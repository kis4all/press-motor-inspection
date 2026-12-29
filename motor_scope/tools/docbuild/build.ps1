# Markdown 매뉴얼 -> .docx + .pdf 변환
# 사용법:  .\build.ps1                      (기본: ..\..\GiJCY-0618_매뉴얼_한국어.md)
#          .\build.ps1 -Md "C:\경로\문서.md"
param(
    [string]$Md = (Join-Path $PSScriptRoot "..\..\GiJCY-0618_매뉴얼_한국어.md")
)
$ErrorActionPreference = "Stop"

$Md   = (Resolve-Path $Md).Path
$base = [IO.Path]::ChangeExtension($Md, $null).TrimEnd('.')
$docx = "$base.docx"
$pdf  = "$base.pdf"
$html = Join-Path $PSScriptRoot "_preview.html"

# 1) Markdown -> DOCX + HTML
node (Join-Path $PSScriptRoot "build.js") $Md $docx $html
if ($LASTEXITCODE -ne 0) { throw "build.js 실패" }

# 2) HTML -> PDF (Edge 헤드리스 인쇄)
$edge = @(
    "C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    "C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    "C:\Program Files\Google\Chrome\Application\chrome.exe"
) | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $edge) { throw "Edge 또는 Chrome을 찾을 수 없습니다." }

if (Test-Path $pdf) { Remove-Item $pdf }   # 열려 있으면 여기서 오류: PDF 뷰어를 닫고 다시 실행
$profile = Join-Path $env:TEMP "docbuild_edge_profile"
$url = "file:///" + ($html -replace '\\', '/')
& $edge --headless --disable-gpu --no-pdf-header-footer "--user-data-dir=$profile" "--print-to-pdf=$pdf" $url 2>&1 | Out-Null

# 브라우저가 파일을 다 쓸 때까지 잠시 대기
for ($i = 0; $i -lt 20 -and -not (Test-Path $pdf); $i++) { Start-Sleep -Milliseconds 500 }

Get-Item $docx, $pdf | Select-Object Name, Length, LastWriteTime
