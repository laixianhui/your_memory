# Tailscale deployment

Steelhead binds to loopback by default. Do not expose it on the public internet.

1. Install Steelhead on the host and create a dedicated service user.
2. Put the server config in /etc/steelhead.env (do not commit real tokens):
   STEELHEAD_CHAT_TOKEN=replace-with-random-token
   STEELHEAD_WORK_TOKEN=replace-with-another-random-token
   STEELHEAD_CHAT_MAINT_TOKEN=replace-with-another-random-token
3. Start the service:
   sudo systemctl daemon-reload
   sudo systemctl enable --now steelhead-mcp
4. Expose it only through Tailscale Serve:
   tailscale serve --bg https / http://127.0.0.1:8787
   tailscale serve status
5. MCP client URLs:
   - chat: https://HOST.TAILNET.ts.net/mcp
   - work: https://HOST.TAILNET.ts.net/mcp/work
   - chat maintenance: https://HOST.TAILNET.ts.net/mcp/maintenance/chat

Each route has a fixed profile and a separate bearer token. A chat token sent to
the work route must return 403 PROFILE_MISMATCH. Use Tailscale ACLs as the
second layer.

Backup timer:

   sudo systemctl enable --now steelhead-backup.timer
