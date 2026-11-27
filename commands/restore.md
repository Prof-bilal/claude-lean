---
description: Put your MCP servers back into Claude's config (run before uninstalling lean)
disable-model-invocation: true
---

Run this command and show me its output. Then remind me to open a new chat.

```bash
python3 "${CLAUDE_PLUGIN_ROOT}/gateway.py" --restore
```
