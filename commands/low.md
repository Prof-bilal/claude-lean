---
description: Run this chat, its agents and commands at low CPU priority ("off" restores)
argument-hint: "[off]"
disable-model-invocation: true
---

Run this command and show me its output.

```bash
python3 -B "${CLAUDE_PLUGIN_ROOT}/low.py" $ARGUMENTS
```
