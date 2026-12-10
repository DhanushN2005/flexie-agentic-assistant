# Flexie MCP server

`interface/mcp_server.py` lets Claude Desktop, VS Code, or any other MCP client use the Flexie that is running on
this PC. It speaks JSON-RPC 2.0 MCP over stdio (one message per line) and has no extra dependency.

Run it by hand to check that it works:

```
cd E:\HACKATHON\flexiee\flexie_v2
python -m interface.mcp_server
```

The server waits for JSON-RPC on stdin. Logs go to stderr. Set `FLEXIE_MCP_LOG=INFO` to see more of them.

## Tools

| Tool | Kind | What it does |
|---|---|---|
| `flexie_status` | read | Whether Flexie is running (it checks `/health` on 127.0.0.1:8768, then how recent the activity log is), and any open questions: a pending "confirm", an email waiting for "send it", or a question from the agent |
| `flexie_doctor` | read | The `core.doctor` self-check summary, with one line per check |
| `flexie_route` | read | Which intent a phrase would be routed to, with its confidence. It runs nothing |
| `flexie_command` | write | Sends a command to the running Flexie and returns what Flexie said within 15 s |

### How `flexie_command` works and its safety rules

1. The command goes to the authenticated REST API (`POST /api/flexie/commands` with the per-run bearer token from
   `.flexie_udp_token`). If the API is not reachable, the server sends a signed UDP datagram
   (`utils.udp_auth.pack`) to 127.0.0.1:9887 instead. Only loopback is used.
2. The reply comes from the "Speaking:" lines that appear in `flexie_activity.log` after the command was sent. The
   server polls the log for up to 15 s and stops about 1.5 s after the last new line.
3. If `core.danger_gate.DangerGate().detect()` flags a command (delete, send, buy, and so on), the server refuses it
   unless the tool call passes `"confirm": true` (a real JSON boolean). Even with that flag, Flexie's controller still
   asks the person at the PC to say "confirm".
4. Bare approvals ("yes", "confirm", "send it", and so on) are always refused. An MCP client can never answer a
   question that is meant for the user.

Note: the pending questions that `flexie_status` reports are a best-effort view from outside the Flexie process. They
come from the recent log and from `flexie_session_state.json`.

## Claude Desktop

Open `%APPDATA%\Claude\claude_desktop_config.json` and add:

```json
{
  "mcpServers": {
    "flexie": {
      "command": "E:\\HACKATHON\\flexiee\\flexie_v2\\.venv\\Scripts\\python.exe",
      "args": ["E:\\HACKATHON\\flexiee\\flexie_v2\\interface\\mcp_server.py"],
      "env": { "PYTHONPATH": "E:\\HACKATHON\\flexiee\\flexie_v2", "PYTHONIOENCODING": "utf-8" }
    }
  }
}
```

Use the Python that runs Flexie. If you have no venv, use `python`. Restart Claude Desktop after you save the
file. Flexie must already be running (`python main.py`) for `flexie_command` to work. The read tools work without it.

## VS Code (`.vscode/mcp.json`)

```json
{
  "servers": {
    "flexie": {
      "type": "stdio",
      "command": "python",
      "args": ["-m", "interface.mcp_server"],
      "cwd": "E:\\HACKATHON\\flexiee\\flexie_v2"
    }
  }
}
```

## Protocol support

The server supports `initialize`, `notifications/initialized`, `ping`, `tools/list`, `tools/call`, and batches.
Unknown methods get -32601, bad JSON gets -32700, and bad params get -32602. When a tool fails, the result has
`isError: true` and the server keeps running.

## Telegram channel (core/features/telegram_bot.py)

1. In Telegram, talk to **@BotFather** and send `/newbot`. Copy the token it gives you.
2. Add `TELEGRAM_BOT_TOKEN=<token>` to `.env`. This file is never committed.
3. Start Flexie, then send `/start` to your bot. It replies "This chat isn't allowed. Ask the owner to add chat id N".
4. Add `TELEGRAM_ALLOWED_CHAT_IDS=N` to `.env` (a comma-separated list for more than one chat) and restart Flexie.
5. Optional: `FLEXIE_TELEGRAM_ALLOW_APPROVALS=1` lets Telegram answer a pending "confirm". By default the chat gets
   "Approve that on the PC" instead.

Voice commands: "telegram status", "turn telegram on", "turn telegram off".

Limits:
- Only text messages of up to 500 characters are accepted.
- Each chat can send at most 10 messages a minute.
- Messages older than 2 minutes are dropped.
- For 20 s after a Telegram command, everything Flexie says is also sent to that chat.
