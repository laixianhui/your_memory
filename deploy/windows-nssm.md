# Windows NSSM deployment

Run these commands from an elevated Command Prompt or Git Bash with NSSM on
PATH. Do not use a shared token for multiple routes.

nssm install SteelheadMCP C:\path\to\steelhead\.venv\Scripts\steelhead-mcp.exe
nssm set SteelheadMCP AppParameters "--transport http"
nssm set SteelheadMCP AppEnvironmentExtra STEELHEAD_HOME=C:\Steelhead STEELHEAD_CHAT_TOKEN=... STEELHEAD_WORK_TOKEN=... STEELHEAD_CHAT_MAINT_TOKEN=...
nssm set SteelheadMCP AppDirectory C:\path\to\steelhead
nssm start SteelheadMCP

For daily backups, create a second NSSM service or a Windows Task Scheduler task
that runs:

C:\path\to\steelhead\.venv\Scripts\steelhead.exe --home C:\Steelhead backup

Tailscale Serve can expose the loopback listener; never bind Steelhead directly
to a public interface.
