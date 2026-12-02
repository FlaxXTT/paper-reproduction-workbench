# Install the agent plugin for the explicitly selected host, or print an MCP configuration.
[CmdletBinding()]
param([ValidateSet('codex','claude','mcp')][string]$HostName = 'mcp')
$ErrorActionPreference = 'Stop'
$uv = Get-Command uv -CommandType Application -ErrorAction Stop | Select-Object -First 1
& $uv.Source run --no-project --python '>=3.11' (Join-Path $PSScriptRoot 'install_plugin.py') $HostName
exit $LASTEXITCODE
