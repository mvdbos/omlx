# Agent notes

## Rebuild and launch the macOS app

For source-only changes, reuse a known-good app bundle as the Python-layer donor. This avoids the 5–10 minute venvstacks export rebuild. Always pass `--with-custom-kernel`; without it, the build excludes native extensions and Metal libraries from the bundle.

Native extensions must be built with the same Python minor version as the bundled CPython 3.11. The default Homebrew Python may lack nanobind, while the project `.venv` may use a newer Python and produce unloadable `cpython-313` extensions. Use a dedicated 3.11 build venv with the nanobind version pinned in `pyproject.toml`:

If a build was attempted with the wrong Python, remove its generated artifacts before retrying; otherwise differently tagged extensions can remain in-tree and be copied into the bundle.

```bash
find omlx/custom_kernels -mindepth 2 -maxdepth 2 -type f \
  \( -name '*.so' -o -name '*.dylib' -o -name '*.metallib' \) -delete
uv venv --python 3.11 .venv-build
uv pip install --python .venv-build/bin/python 'nanobind==2.15.0'

DONOR_APP=/Users/matthijs/Projects/oMLX-fix5/apps/omlx-mac/build/Stage/oMLX.app
OMLX_DONOR_APP="$DONOR_APP" PYTHON_BIN="$PWD/.venv-build/bin/python" \
  rtk proxy apps/omlx-mac/Scripts/build.sh release --with-custom-kernel
rtk proxy codesign --verify --deep --strict apps/omlx-mac/build/Stage/oMLX.app
```

Use a donor outside this worktree: the build replaces `apps/omlx-mac/build/Stage/oMLX.app`. Omit `rtk proxy` when the RTK shell hook is not active. After the build, verify bundled extension names end in `cpython-311-darwin.so`; another ABI tag means the wrong build Python was used.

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
