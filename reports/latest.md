# X15 closed-loop verification

Generated 2026-12-21T18:24:23Z from 1 iteration(s).

Score **100.0%** — 37 passed, 0 failed, 0 skipped.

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
| pass | invariant: no stuck NoteOn on rapid A/HC/Cue release | holdable notes 37/39-42/57-60 closed; NoteOff stayed on the pressed channel |
| pass | invariant: LB+RB+R3 resets 5 CCs, pulses syncOff 65, preserves Gain & Rate | one burst CC 2/3/4/5=64 and CC 7=100 + note 65 on deck 1; Gain=83 Rate=83 kept; focus stayed Vol D1 |
| pass | invariant: M1 -> Volume zone jump | D-pad Left jumped to Vol D1 then, on deck 2, to Vol D2 |
| pass | invariant: R3 hotcue clear notes 51-54 and 61-64 | Hc1..Hc8 on both decks emitted paired notes 51-54 and 61-64; R3 on Cue was silent |
| pass | invariant: X hold + LStick loop resize never fires Track Load note 44 | notes 48/49 fired; deck-channel note 44 did not fire on X release |
| pass | invariant: bumper scratch note 56 / CC 11; L3/R3 do not scratch | RB + CCW NoteOn 56 and CC 11 > 64; CW CC 11 < 64; release NoteOff 56; L3 jumped to Hc1 |
| pass | invariant: 3-stage library browser and DeckPick load | Start opens Tracks; Sidebar and DeckPick walk with B-back; A loads the picked deck |
| pass | invariant: LB+RB+RightStick dual-volume lever swap | 6 opposite-direction ch0/ch1 CC 7 pairs; nav frozen; no mirror jump on release |
| pass | invariant: X+B/X+A drop-cut combos suppress Load & Beatloop | all 4 drop-cuts paired notes 66/67, cut CC 7 0/100, centered CC 8=64, mirrored focus; no 44/46 |
| pass | invariant: relative CC 10 tempo/rate lever + R3 reset 64 | D1 ticks=[67, 67, 67, 67, 67, 68]->64; D2 ticks=[61, 61, 61, 61, 61, 60]->64; non-dedup and rate_accum reset |
| pass | scenario:deck_reset_chord.json | 40 steps |
| pass | scenario:dj_mix_full.json | 81 steps |
| pass | scenario:hotcue_clear_and_juggle.json | 31 steps |
| pass | scenario:m1_m2_paddles.json | 23 steps |
| pass | scenario:stress_1000hz_fuzz.json | 121 steps |
| pass | scenario:usbc_fault_recovery.json | 13 steps |
| pass | fuzz: simulator contract | 6 adversarial rounds, 0 contract violations |
| pass | fuzz: DJ invariant mash | 24 random pad traces left no stuck notes and no X-hold Track Load |
| pass | xbox-dj-midi ctest | 100% tests passed out of 1 |
| pass | xbox-dj-midi --self-test + aseqdump | 78/78 checks passed |
| pass | node tests/test_mixxx_mapping.mjs | 99/99 |
| pass | capture: no stuck NoteOn | cue/hotcue NoteOn balances to NoteOff across the ALSA capture |
| pass | capture: ultimate reset Volume 100 & syncOff 65 | ALSA capture contains the 5-CC burst (CC 7=100, no CC 1/10) with paired note 65 on ch0/ch1; P7c passed |
| pass | capture: R3 hotcue clear 51-54 and 61-64 | notes 51-54 and 61-64 are paired NoteOn/NoteOff pulses |
| pass | capture: X-hold suppresses Track Load | P4X 'no Load' rows passed (note 44 is absent after loop resize) |
| pass | capture: M1 volume zone (self-test/ctest evidence) | no failing Volume-focus rows in the self-test report; ctest covers M1->Vol directly |
| pass | capture: bumper scratch note 56 / CC 11 | Note 56 is paired and CC 11 moves both sides of 64; P13 scratch rows passed |
| pass | capture: 3-stage library and DeckPick load | P13 library rows passed and ch2 notes 48-52 are in the ALSA capture |
| pass | capture: LB+RB+RightStick dual-volume swap | Vol Swap row passed and capture shows 5 opposite-direction ch0/ch1 CC 7 pair(s) |
| pass | capture: X+B/X+A drop-cut combos | all 4 Drop Cut rows passed; notes 66/67 paired on ch0/ch1 with CC 7 0/100 and ch2 CC 8=64 |
| pass | capture: relative CC 10 tempo/rate + R3 reset | v3.8 relative CC10 row passed; capture shows repeated <64 ticks and explicit R3 reset 64 |
| pass | xbox-dj-midi verify_e2e.py | 7/7 checks passed |

## Iteration scores

- Iteration 1: 100.0% (37 pass / 0 fail / 0 skip)

