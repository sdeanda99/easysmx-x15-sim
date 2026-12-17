# X15 closed-loop verification

Generated 2026-12-17T01:49:25Z from 1 iteration(s).

Score **100.0%** — 27 passed, 0 failed, 0 skipped.

- Simulator: `started` (`/home/slientbob/Projects/easysmx-x15-sim/build/x15-sim`)
- Socket: `/tmp/easysmx-x15-sim.sock`
- UDP telemetry: `127.0.0.1:45822`
- xbox-dj-midi: `/home/slientbob/Projects/xbox-dj-midi`
- Scenarios: `/home/slientbob/Projects/easysmx-x15-sim/scenarios`

## Remediation

No failed oracles. Nothing to change in the simulator or the DJ mapper.

## Oracles

| Status | Oracle | Detail |
| --- | --- | --- |
| pass | sim connect/disconnect | reconnect + reset round-trip on the unix socket |
| pass | sim 1000Hz Hall-effect axis bounds | sticks clamped to [-1, 1], triggers to [0, 1], hz=1000, udp packets=3 |
| pass | sim M1/M2 remap fidelity | M1/M2 table round-trips and held paddles assert their targets |
| pass | sim mode switch | dongle_24g/bluetooth/usb_c and pc_xinput/switch round-trip |
| pass | sim fault injection and recovery | disconnect drops the link; usbc_rumble_loop latches; fault none + dongle_24g restores it |
| pass | invariant: no stuck NoteOn on rapid A/HC/Cue release | holdable notes 37/39-42 closed; NoteOff stayed on the pressed channel |
| pass | invariant: LB+RB+R3 resets 7 CCs including Volume 100, no mirror jump | one burst CC 1/2/3/4/5/10=64 and CC 7=100 on deck 1; focus stayed Vol D1 |
| pass | invariant: M1 -> Volume zone jump | D-pad Left jumped to Vol D1 then, on deck 2, to Vol D2 |
| pass | invariant: R3 hotcue clear notes 51-54 | Hc1..Hc4 on both decks emitted paired notes 51-54; R3 on Cue was silent |
| pass | invariant: X hold + LStick loop resize never fires Track Load note 44 | notes 48/49 fired; deck-channel note 44 did not fire on X release |
| pass | scenario:deck_reset_chord.json | 40 steps |
| pass | scenario:dj_mix_full.json | 81 steps |
| pass | scenario:hotcue_clear_and_juggle.json | 31 steps |
| pass | scenario:m1_m2_paddles.json | 23 steps |
| pass | scenario:stress_1000hz_fuzz.json | 121 steps |
| pass | scenario:usbc_fault_recovery.json | 13 steps |
| pass | fuzz: simulator contract | 6 adversarial rounds, 0 contract violations |
| pass | fuzz: DJ invariant mash | 24 random pad traces left no stuck notes and no X-hold Track Load |
| pass | xbox-dj-midi ctest | 100% tests passed out of 1 |
| pass | xbox-dj-midi --self-test + aseqdump | 50/50 checks passed |
| pass | node tests/test_mixxx_mapping.mjs | 67/67 |
| pass | capture: no stuck NoteOn | cue/hotcue NoteOn balances to NoteOff across the ALSA capture |
| pass | capture: ultimate reset Volume 100 | ALSA capture contains the 7-CC burst including CC 7 = 100 and P7c passed |
| pass | capture: R3 hotcue clear 51-54 | notes 51-54 are paired NoteOn/NoteOff pulses |
| pass | capture: X-hold suppresses Track Load | P4X 'no Load' rows passed (note 44 is absent after loop resize) |
| pass | capture: M1 volume zone (self-test/ctest evidence) | no failing Volume-focus rows in the self-test report; ctest covers M1->Vol directly |
| pass | xbox-dj-midi verify_e2e.py | 7/7 checks passed |

## Iteration scores

- Iteration 1: 100.0% (27 pass / 0 fail / 0 skip)

