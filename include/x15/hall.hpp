#pragma once

#include "x15/types.hpp"

#include <cmath>
#include <cstdint>

namespace x15 {

// Hall sticks are -32768..32767. Hall triggers are 0..32767.
// Wire and evdev share a sign: +X is right, +Y is down (evdev -Y is up).
// The virtual Xbox 360 pad reports triggers as 0..255.

inline double clampUnit(double value, double lo, double hi) {
    if (value < lo) {
        return lo;
    }
    if (value > hi) {
        return hi;
    }
    return value;
}

inline int stickToHall(double value) {
    value = clampUnit(value, -1.0, 1.0);
    if (value >= 0.0) {
        return static_cast<int>(std::llround(value * 32767.0));
    }
    return static_cast<int>(std::llround(value * 32768.0));
}

inline int triggerToHall(double value) {
    value = clampUnit(value, 0.0, 1.0);
    return static_cast<int>(std::llround(value * 32767.0));
}

inline int triggerToUinput(double value) {
    value = clampUnit(value, 0.0, 1.0);
    return static_cast<int>(std::llround(value * 255.0));
}

inline int stickToEvdevX(double value) { return stickToHall(value); }

// +Y on the wire is down, which is already the evdev ABS_Y sign.
inline int stickToEvdevY(double value) { return stickToHall(value); }

inline int magnitudeToUinput(unsigned magnitude) {
    return static_cast<int>((static_cast<unsigned long>(magnitude) * 255ul) / 65535ul);
}

}  // namespace x15
