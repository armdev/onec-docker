#!/usr/bin/env bash
# make mcp-config: how to connect MCP clients to the MCP server of the stack.
set -euo pipefail
cd "$(dirname "$0")/.."
# shellcheck source=scripts/common.sh
source scripts/common.sh

url="http://localhost:$(env_value MCP_PORT 8000)/mcp"

cat <<EOF
The MCP server of 1C listens on $url (streamable HTTP).

Claude Code:
  claude mcp add --transport http onec $url

Cursor (~/.cursor/mcp.json) and other clients that take a URL:
  {
    "mcpServers": {
      "onec": { "url": "$url" }
    }
  }

Claude Desktop (claude_desktop_config.json) and other clients that only start local
processes, through the mcp-remote bridge (needs Node.js):
  {
    "mcpServers": {
      "onec": { "command": "npx", "args": ["-y", "mcp-remote", "$url"] }
    }
  }

Check it with the MCP Inspector:
  npx @modelcontextprotocol/inspector   (transport: Streamable HTTP, URL: $url)
EOF
