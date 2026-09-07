# Agent notes

## Rebuild and launch the macOS app

For source-only changes, reuse a known-good app bundle as the Python-layer donor. This avoids the 5–10 minute venvstacks export rebuild:

```bash
DONOR_APP=/Users/matthijs/Projects/oMLX-fix5/apps/omlx-mac/build/Stage/oMLX.app
OMLX_DONOR_APP="$DONOR_APP" rtk proxy apps/omlx-mac/Scripts/build.sh release
rtk proxy codesign --verify --deep --strict apps/omlx-mac/build/Stage/oMLX.app
```

Use a donor outside this worktree: the build replaces `apps/omlx-mac/build/Stage/oMLX.app`. Omit `rtk proxy` when the RTK shell hook is not active.

To replace the local server on port 8888, stop the existing app (not only its restartable server child), ensure the port is free, then launch the rebuilt executable:

```bash
APP="$PWD/apps/omlx-mac/build/Stage/oMLX.app"
SERVER_PID=$(lsof -tiTCP:8888 -sTCP:LISTEN || true)
if [ -n "$SERVER_PID" ]; then
  APP_PID=$(ps -o ppid= -p "$SERVER_PID" | tr -d ' ')
  kill "$APP_PID" 2>/dev/null || kill "$SERVER_PID"
fi
while lsof -tiTCP:8888 -sTCP:LISTEN >/dev/null; do sleep 1; done
OMLX_PORT=8888 nohup "$APP/Contents/MacOS/oMLX" >/tmp/omlx-8888.log 2>&1 &
```
