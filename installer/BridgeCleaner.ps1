# Embedded in UpdateBridge. The parent passes only data through the environment.
& {
    $ErrorActionPreference = 'Stop'
    $path = [IO.Path]::GetFullPath($env:TAGEXPLORER_CLEANUP_PATH)
    if ([IO.Path]::GetFileName($path) -ne 'TagExplorer_new.exe') { return }
    try {
        $bridge = [Diagnostics.Process]::GetProcessById([int]$env:TAGEXPLORER_CLEANUP_PID)
        if (!$bridge.WaitForExit(60000)) { return }
    } catch [ArgumentException] { } # Already exited.
    for ($attempt = 0; $attempt -lt 30; $attempt++) {
        if (![IO.File]::Exists($path)) { return }
        if ([IO.File]::GetAttributes($path) -band [IO.FileAttributes]::ReparsePoint) { return }
        try {
            $stream = [IO.File]::OpenRead($path)
            $sha = [Security.Cryptography.SHA256]::Create()
            try { $hash = [BitConverter]::ToString($sha.ComputeHash($stream)).Replace('-', '') }
            finally { $stream.Dispose(); $sha.Dispose() }
            if ($hash -ne $env:TAGEXPLORER_CLEANUP_SHA256) { return }
            [IO.File]::Delete($path)
            return
        } catch [IO.IOException] { [Threading.Thread]::Sleep(500) }
          catch [UnauthorizedAccessException] { [Threading.Thread]::Sleep(500) }
    }
}
