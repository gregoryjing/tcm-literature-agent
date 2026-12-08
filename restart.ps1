# 重启本地服务：先停掉本项目的旧实例，再自动选择空闲端口启动。
$ErrorActionPreference = 'Stop'
$dir = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $dir

function Test-Free($port) {
    try {
        $listener = New-Object System.Net.Sockets.TcpListener([System.Net.IPAddress]::Loopback, $port)
        $listener.Start()
        $listener.Stop()
        return $true
    } catch {
        return $false
    }
}

Write-Host ''
Write-Host '  本地服务重启'
Write-Host '  ----------------------------------------'

# 停掉运行本项目 api_server.py 的旧进程
$procs = Get-CimInstance Win32_Process -Filter "Name='python.exe'" -ErrorAction SilentlyContinue
$stopped = 0
foreach ($proc in $procs) {
    if ($proc.CommandLine -and $proc.CommandLine -match 'api_server\.py') {
        Write-Host ('  停止旧实例 PID ' + $proc.ProcessId)
        Stop-Process -Id $proc.ProcessId -Force -ErrorAction SilentlyContinue
        $stopped++
    }
}
if ($stopped -eq 0) {
    Write-Host '  没有发现正在运行的旧实例'
}
Start-Sleep -Milliseconds 600

# 选择 Python：优先 PATH 中的 python，再回退 py -3
$py = $null
$candidates = @(
    @{ Name = 'python'; Args = @() },
    @{ Name = 'py'; Args = @('-3') }
)
foreach ($c in $candidates) {
    if (Get-Command $c.Name -ErrorAction SilentlyContinue) {
        $checkArgs = @($c.Args) + @('-c', 'import fastapi, uvicorn')
        & $c.Name @checkArgs 2>$null
        if ($LASTEXITCODE -eq 0) {
            $py = $c
            break
        }
    }
}
if (-not $py) {
    Write-Host '  [ERROR] 未找到可用的 Python，或缺少 fastapi / uvicorn。'
    Write-Host '  请先运行: pip install -r requirements.txt'
    Read-Host '  按回车退出'
    exit 1
}

# 选择空闲端口：优先 8790，再尝试 8765-8785
$ports = @(8790) + (8765..8785 | Where-Object { $_ -ne 8790 })
$port = $null
foreach ($p in $ports) {
    if (Test-Free $p) {
        $port = $p
        break
    }
}
if (-not $port) {
    Write-Host '  [ERROR] 8765-8790 范围内没有空闲端口'
    Read-Host '  按回车退出'
    exit 1
}

Write-Host ''
Write-Host ("  启动中，浏览器访问 http://127.0.0.1:$port/")
Write-Host ''
$pyArgs = @($py.Args) + @('scripts\api_server.py', '--port', "$port")
& $py.Name @pyArgs
Write-Host ''
Write-Host '  服务已退出。'
