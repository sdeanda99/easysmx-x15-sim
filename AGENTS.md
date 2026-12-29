# Developing easysmx-x15-sim

Directions for people and coding agents working on Linux, macOS or Windows.

## Status

| System | State |
| --- | --- |
| Linux | Supported, including the virtual `/dev/uinput` pad. |
| macOS | Control socket and UDP telemetry only. No virtual pad. |
| Windows | Not ported. |

## Linux and macOS

```bash
cmake -S . -B build && cmake --build build -j && ctest --test-dir build --output-on-failure
./build/x15-sim --headless
```

Needs CMake and a C++20 compiler. Warnings are errors. On Linux, `scripts/install-uinput-rule.sh` grants access to `/dev/uinput`. On macOS, add `--no-uinput` and drive [xbox-dj-midi](https://github.com/sdeanda99/xbox-dj-midi) with `--sim-udp`.

## Where platform code lives

- `src/uinput_pad.cpp`: the virtual pad (Linux only; a stub elsewhere).
- `include/x15/compat.hpp`: socket flags macOS lacks.
- `src/socket_server.cpp`: `ppoll` on Linux, `poll` elsewhere.

## Porting to Windows

1. Sockets: move to Winsock. The control socket is a Unix socket at `/tmp/easysmx-x15-sim.sock`; use loopback TCP or a named pipe.
2. `WSAPoll` in place of `poll`.
3. Virtual pad: optional. It would need a driver such as ViGEmBus. Telemetry is enough to test the bridge.
4. MSVC warning flags in `CMakeLists.txt`, then `windows-latest` in CI.

## Rules for every change

- Keep Linux, macOS and Windows in mind. Put platform code in its own file or behind a platform guard; keep shared logic free of it.
- A change is done when the CI checks pass. Say which systems you actually ran it on.
- Commit and push finished work, so the other machines can pull it. Pull before you start.
- When you add a dependency or a platform file, update this guide and the workflow in `.github/workflows/`.
