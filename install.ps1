# Installs bb on Windows:
#   irm https://raw.githubusercontent.com/davidmaniliuc/bb/main/install.ps1 | iex
#
# $env:BB_VERSION      the version to install, such as 0.1.0 (default: the latest)
# $env:BB_INSTALL_DIR  where to put it (default: %LOCALAPPDATA%\Programs\bb)
# $env:BB_SKILL = 1    also install the skill that teaches AI agents to use bb

# A script block keeps these settings out of the session that runs it. Windows PowerShell 5.1 has to manage too.
& {
    $ErrorActionPreference = 'Stop'
    $ProgressPreference = 'SilentlyContinue'
    [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12

    if (-not [Environment]::Is64BitOperatingSystem) { throw 'bb: there is no build for 32-bit Windows' }
    if (-not (Get-Command curl.exe -ErrorAction SilentlyContinue)) { throw 'bb: this needs curl.exe, which comes with Windows 10 version 1803 and later' }

    $name = 'bb-windows-x86_64'
    $releases = 'https://github.com/davidmaniliuc/bb/releases'
    $from = if ($env:BB_VERSION -and $env:BB_VERSION -ne 'latest') { "$releases/download/v$($env:BB_VERSION -replace '^v', '')" } else { "$releases/latest/download" }
    # For testing the script.
    if ($env:BB_DOWNLOAD_URL) { $from = $env:BB_DOWNLOAD_URL }

    $tmp = Join-Path ([IO.Path]::GetTempPath()) "bb-$([guid]::NewGuid())"
    New-Item -ItemType Directory $tmp | Out-Null
    try {
        Write-Host "Downloading $name from $from"
        foreach ($file in "$name.zip", 'SHA256SUMS') {
            curl.exe -fsSL --retry 3 "$from/$file" -o "$tmp\$file"
            if ($LASTEXITCODE -ne 0) { throw "bb: couldn't download $from/$file" }
        }
        $line = Get-Content "$tmp\SHA256SUMS" | Where-Object { ($_ -split '\s+')[1] -eq "$name.zip" }
        $got = (Get-FileHash "$tmp\$name.zip" -Algorithm SHA256).Hash
        if (-not $line -or ($line -split '\s+')[0] -ne $got) { throw "bb: the download is damaged: its checksum doesn't match" }

        Expand-Archive "$tmp\$name.zip" $tmp
        $version = & "$tmp\$name\bb.exe" --version
        if ($LASTEXITCODE -ne 0) { throw 'bb: this build does not run here. It may need the Visual C++ runtime: https://aka.ms/vs/17/release/vc_redist.x64.exe' }

        $dir = if ($env:BB_INSTALL_DIR) { $env:BB_INSTALL_DIR } else { Join-Path $env:LOCALAPPDATA 'Programs\bb' }
        New-Item -ItemType Directory -Force $dir | Out-Null
        # Windows won't replace a program that is running, but it will rename it.
        Remove-Item "$dir\bb.old.exe" -Force -ErrorAction SilentlyContinue
        if (Test-Path "$dir\bb.exe") { Move-Item "$dir\bb.exe" "$dir\bb.old.exe" -Force }
        Copy-Item "$tmp\$name\bb.exe" "$dir\bb.exe"
        Remove-Item "$dir\bb.old.exe" -Force -ErrorAction SilentlyContinue
        Write-Host "Installed $version in $dir"

        if ($env:BB_SKILL -eq '1') {
            # Claude Code reads the first folder, and most other agents the second.
            foreach ($skills in "$HOME\.claude\skills", "$HOME\.agents\skills") {
                New-Item -ItemType Directory -Force "$skills\bb" | Out-Null
                Copy-Item "$tmp\$name\skills\bb\SKILL.md" "$skills\bb\SKILL.md"
                Write-Host "Installed the skill in $skills\bb"
            }
        }

        # `bb update` runs this too, and needs neither the PATH nor advice.
        if ($env:BB_UPDATING -eq '1') { return }

        # Read the user's PATH unexpanded, so that entries such as %USERPROFILE%\bin stay as they are.
        $key = [Microsoft.Win32.Registry]::CurrentUser.OpenSubKey('Environment', $true)
        try {
            $path = [string]$key.GetValue('Path', '', 'DoNotExpandEnvironmentNames')
            if (($path -split ';') -notcontains $dir) {
                $key.SetValue('Path', (@($path.TrimEnd(';'), $dir) | Where-Object { $_ }) -join ';', 'ExpandString')
                # Setting a variable this way tells running programs that the environment changed.
                [Environment]::SetEnvironmentVariable('BB_INSTALLED', $null, 'User')
                Write-Host "Added $dir to your PATH. Terminals that are already open need a restart."
            }
        } finally { $key.Close() }
        if (($env:Path -split ';') -notcontains $dir) { $env:Path = "$env:Path;$dir" }

        if (-not (Get-Command git -ErrorAction SilentlyContinue)) { Write-Host "bb also needs git: https://git-scm.com/downloads/win" }
        Write-Host 'Next, log in: bb auth login'
        if ($env:BB_SKILL -ne '1') { Write-Host 'To teach your AI agents to use bb: bb skill install' }
    } finally {
        Remove-Item $tmp -Recurse -Force -ErrorAction SilentlyContinue
    }
}
