# EasySMX X15 hardware emulator

Developing on Linux, macOS or Windows: see [AGENTS.md](AGENTS.md).

Headless C++20 model of an EasySMX X15 gamepad. It speaks the shared socket and UDP contract, and it creates a real Linux Xbox 360 pad on `/dev/uinput` when that node is writable.

The PC XInput identity is the ZhiXu clone id the pad uses on Linux: USB vendor `045e`, product `028e`. The 2.4G dongle id is `1a34:f517`. The virtual evdev name is `Microsoft X-Box 360 pad` so SDL and the xpad clients match a wired Xbox 360 controller.

## Build

```bash
cmake -S . -B build -DCMAKE_BUILD_TYPE=Release
cmake --build build -j
ctest --test-dir build --output-on-failure
```

Binaries: `build/x15-sim` and `build/x15-ctl`.

## Run

```bash
./build/x15-sim --headless --hz 1000 --socket /tmp/easysmx-x15-sim.sock
./build/x15-ctl state
./build/x15-ctl set a=1 lx=0.5
./build/x15-ctl press m1 80
```

`x15-sim` is single-threaded. `--headless` is accepted and is the only mode. `--no-uinput` skips the kernel pad. Stick drift is optional, for example `--drift-lx 0.02`. Resting hall values are exact zero unless drift is injected.

If `/dev/uinput` is root-only the process keeps going. The Unix socket and UDP telemetry stay up, and `uinput_active` is false.

```bash
sudo ./scripts/install-uinput-rule.sh
```

That installs one udev rule:

```
KERNEL=="uinput", SUBSYSTEM=="misc", MODE="0660", GROUP="input", TAG+="uaccess", OPTIONS+="static_node=uinput"
```

## Interactive Digital EasySMX X15 TUI

Curses pad. It listens for UDP telemetry on `127.0.0.1:45822` and sends commands on the sim socket. Start `x15-sim` first.

```bash
python3 ui/x15_pad_tui.py
```

`--demo` prints frames and exits. `--self-check` runs render and key checks with no TTY and no simulator.

## DJ Scenario Player

Validates or replays the six DJ scenario files in `scenarios/`.

```bash
python3 ui/play_scenario.py --validate-all
python3 ui/play_scenario.py scenarios/*.json
```

`--validate-all` checks every JSON file and does not connect. Passing scenario paths replays them against a running `x15-sim`. `--dry-run` prints the steps without a socket.

## Recursive self-improvement loop

Closed-loop harness. It runs the simulator oracles, the six DJ scenarios, fuzzing, and the xbox-dj-midi end-to-end checks. A failing oracle makes the script exit non-zero.

```bash
./loop/run_loop.sh
```

It writes `reports/latest.md` and `reports/latest.json`.

## Device model

| Item | Behavior |
| --- | --- |
| Link modes | `dongle_24g` (default), `bluetooth`, `usb_c` |
| Layouts | `pc_xinput` (default), `switch` |
| Layout chord | B + Back (Minus) + Start (Plus), rising edge, toggles the layout |
| Sticks | Hall, wire `-1..1`, raw `-32768..32767`. `+lx` / `+rx` right, `+ly` / `+ry` down |
| Triggers | Hall, wire `0..1`, raw `0..32767` |
| Buttons | `a b x y lb rb back start guide l3 r3 dpad_up dpad_down dpad_left dpad_right m1 m2` |
| Back buttons | `m1` defaults to `dpad_left`, `m2` defaults to `dpad_right` |
| Poll | 1000 Hz. Sim time tracks the daemon clock |
| Turbo | One button. Speed 0 off, 1 = 5 Hz, 2 = 10 Hz, 3 = 20 Hz. The button must be held |
| RGB | `solid` `#22d3ee` by default. `rainbow` cycles hue over 3 s. `off` keeps the last color |
| Rumble | Left and right motors, `0..255` (XInput bytes) |

Switch layout swaps A↔B and X↔Y on the virtual Xbox pad only. Telemetry button names stay on the protocol names.

### Faults

* `none` — link up. Clears both motors.
* `disconnect` — link stays down until the fault is cleared.
* `usbc_rumble_loop` — models the Linux xpad USB magic-message failure (`-110` / `ETIMEDOUT`). Selecting it drives both motors to 255 and drops the link for 1.5 s. The pad then returns for 50 ms and drops again while either motor is still non-zero. `fault none` clears the motors and restores the link. Input commands still update the model during the outage.

`{"cmd":"rumble","left":0,"right":0}` sets the motors without a kernel force-feedback client. A real game can also drive them through the uinput `FF_RUMBLE` effect (strong = left, weak = right).

## Socket

Unix stream socket, default `/tmp/easysmx-x15-sim.sock`, mode `0666`. One JSON command per line. One JSON reply per command, ending in `\n`.

```json
{"cmd":"set","buttons":{"a":1},"axes":{"lx":0.5,"ly":0.0,"rx":0.0,"ry":0.0,"lt":0.0,"rt":0.0}}
{"cmd":"press","button":"m1","ms":80}
{"cmd":"mode","mode":"dongle_24g"}
{"cmd":"layout","layout":"pc_xinput"}
{"cmd":"fault","type":"none"}
{"cmd":"remap","m1":"dpad_left","m2":"dpad_right"}
{"cmd":"turbo","button":"a","speed":0}
{"cmd":"rgb","mode":"solid","color":"#22d3ee"}
{"cmd":"rumble","left":0,"right":0}
{"cmd":"reset"}
{"cmd":"state"}
```

`mode` is `dongle_24g`, `bluetooth`, or `usb_c`. `layout` is `pc_xinput` or `switch`. `fault` `type` is `none`, `usbc_rumble_loop`, or `disconnect`. Turbo `speed` is `0`, `1`, `2`, or `3`. RGB `mode` is `rainbow`, `solid`, or `off`. `set` may send `buttons`, `axes`, or both, and only the keys that are present change. `press` defaults to 80 ms. `reset` restores play state. It keeps the polling rate, injected drift, the `uinput_active` flag, and the telemetry sequence number.

Success:

```json
{"ok":true,"state":{ ...telemetry object... }}
```

Failure:

```json
{"ok":false,"error":"invalid mode","state":{ ...telemetry object... }}
```

## UDP telemetry

Datagrams go to `127.0.0.1:45822`. One packet is sent when the published state changes, and a heartbeat is sent every 100 ms while it is idle (`--heartbeat-ms`). `seq` starts at 0 and increments by 1 for each datagram. The `state` command reports the current `seq` and does not increment it.

```json
{"model":"EasySMX-X15","vid":"045e","pid":"028e","dongle":"1a34:f517","mode":"dongle_24g","layout":"pc_xinput","connected":true,"hz":1000,"seq":123,"fault":"none","rumble":{"left":0,"right":0},"turbo":{"button":"","speed":0},"rgb":{"mode":"solid","color":"#22d3ee"},"buttons":{"a":0,"b":0,"x":0,"y":0,"lb":0,"rb":0,"back":0,"start":0,"guide":0,"l3":0,"r3":0,"dpad_up":0,"dpad_down":0,"dpad_left":0,"dpad_right":0,"m1":0,"m2":0},"axes":{"lx":0.0,"ly":0.0,"rx":0.0,"ry":0.0,"lt":0.0,"rt":0.0},"remap":{"m1":"dpad_left","m2":"dpad_right"},"uinput_active":false}
```

Axis numbers always contain a decimal point. Button values are `0` or `1`.

## Layout

* `include/x15/` — device model, JSON, socket, UDP, uinput
* `src/main_sim.cpp` — `x15-sim`
* `src/main_ctl.cpp` — `x15-ctl`
* `tests/` — `ctest` target `x15_tests`
* `scripts/install-uinput-rule.sh` — optional udev rule
* `ui/` — curses pad (`x15_pad_tui.py`) and scenario player (`play_scenario.py`)
* `scenarios/` — six DJ scenario JSON files
* `loop/` — oracle and self-improvement harness (`run_loop.sh`)
* `reports/` — latest loop report (`latest.md`, `latest.json`)
