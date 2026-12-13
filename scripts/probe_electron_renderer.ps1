param(
    [int]$Port = 9228,
    [Parameter(Mandatory = $true)][string]$Expression,
    [int]$Width = 0,
    [int]$Height = 0,
    [string]$ScreenshotPath = "",
    [switch]$ClearMetrics
)

$ErrorActionPreference = "Stop"
$Targets = Invoke-RestMethod -Uri "http://127.0.0.1:$Port/json" -TimeoutSec 5
$Target = $Targets | Where-Object type -eq "page" | Select-Object -First 1
if (-not $Target) { throw "No Electron renderer target is available on port $Port." }

$Socket = [Net.WebSockets.ClientWebSocket]::new()
$Cancellation = [Threading.CancellationToken]::None
$Socket.ConnectAsync([Uri]$Target.webSocketDebuggerUrl, $Cancellation).GetAwaiter().GetResult() | Out-Null
$NextId = 0

function Send-CdpCommand([string]$Method, [hashtable]$Params = @{}) {
    $script:NextId += 1
    $Payload = @{id = $script:NextId; method = $Method; params = $Params} | ConvertTo-Json -Compress -Depth 12
    $Bytes = [Text.Encoding]::UTF8.GetBytes($Payload)
    $Socket.SendAsync(
        [ArraySegment[byte]]::new($Bytes),
        [Net.WebSockets.WebSocketMessageType]::Text,
        $true,
        $Cancellation
    ).GetAwaiter().GetResult() | Out-Null
    return $script:NextId
}

function Receive-CdpMessage {
    $Buffer = New-Object byte[] 65536
    $Builder = [Text.StringBuilder]::new()
    do {
        $Result = $Socket.ReceiveAsync([ArraySegment[byte]]::new($Buffer), $Cancellation).GetAwaiter().GetResult()
        if ($Result.MessageType -eq [Net.WebSockets.WebSocketMessageType]::Close) { return $null }
        [void]$Builder.Append([Text.Encoding]::UTF8.GetString($Buffer, 0, $Result.Count))
    } while (-not $Result.EndOfMessage)
    return $Builder.ToString() | ConvertFrom-Json
}

[void](Send-CdpCommand "Runtime.enable")
[void](Send-CdpCommand "Log.enable")
if ($ClearMetrics) {
    [void](Send-CdpCommand "Emulation.clearDeviceMetricsOverride")
}
if ($Width -gt 0 -and $Height -gt 0) {
    [void](Send-CdpCommand "Emulation.setDeviceMetricsOverride" @{
        width = $Width
        height = $Height
        deviceScaleFactor = 1
        mobile = $false
    })
}
$EvaluationId = Send-CdpCommand "Runtime.evaluate" @{
    expression = $Expression
    awaitPromise = $true
    returnByValue = $true
}
$EvaluationComplete = $false
while (-not $EvaluationComplete) {
    $Message = Receive-CdpMessage
    if (-not $Message) { continue }
    if ($Message.id -eq $EvaluationId) {
        $Message.result.result | ConvertTo-Json -Depth 12
        $EvaluationComplete = $true
    }
    $ImportantConsole = $Message.method -eq "Runtime.consoleAPICalled" -and $Message.params.type -in @("error", "warning")
    $ImportantLog = $Message.method -eq "Log.entryAdded" -and $Message.params.entry.level -in @("error", "warning")
    if ($Message.method -eq "Runtime.exceptionThrown" -or $ImportantConsole -or $ImportantLog) {
        $Message | ConvertTo-Json -Depth 12
    }
}
if ($ScreenshotPath) {
    $ScreenshotId = Send-CdpCommand "Page.captureScreenshot" @{format = "png"; fromSurface = $true}
    while ($true) {
        $Message = Receive-CdpMessage
        if ($Message.id -ne $ScreenshotId) { continue }
        $Destination = [IO.Path]::GetFullPath($ScreenshotPath)
        [IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($Destination)) | Out-Null
        [IO.File]::WriteAllBytes($Destination, [Convert]::FromBase64String($Message.result.data))
        Write-Output "Screenshot: $Destination"
        break
    }
}
if ($Width -gt 0 -and $Height -gt 0) {
    [void](Send-CdpCommand "Emulation.clearDeviceMetricsOverride")
}
$Socket.Dispose()
