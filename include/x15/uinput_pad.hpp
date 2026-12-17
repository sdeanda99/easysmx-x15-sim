#pragma once

#include "x15/hall.hpp"

#include <cstddef>
#include <map>
#include <string>

namespace x15 {

// Evdev image of one report. Face buttons follow the active layout:
// Switch swaps A↔B and X↔Y on the virtual Xbox pad. Telemetry keeps the
// protocol names; only this mapping changes.
struct EvdevState {
    int btn_a = 0;
    int btn_b = 0;
    int btn_x = 0;
    int btn_y = 0;
    int btn_lb = 0;
    int btn_rb = 0;
    int btn_back = 0;
    int btn_start = 0;
    int btn_guide = 0;
    int btn_l3 = 0;
    int btn_r3 = 0;
    int abs_x = 0;
    int abs_y = 0;
    int abs_rx = 0;
    int abs_ry = 0;
    int abs_z = 0;
    int abs_rz = 0;
    int hat0x = 0;
    int hat0y = 0;

    bool operator==(const EvdevState& o) const = default;
};

EvdevState mapToEvdev(const DeviceReport& report);

// Virtual Xbox 360 pad (045e:028e) on /dev/uinput. open() fails cleanly when
// the node is missing or root-only; the caller keeps the socket and UDP up.
class UinputPad {
public:
    UinputPad() = default;
    ~UinputPad();

    UinputPad(const UinputPad&) = delete;
    UinputPad& operator=(const UinputPad&) = delete;

    bool open(std::string* error);
    void close() noexcept;
    bool active() const { return fd_ >= 0; }

    // Non-blocking drain of force-feedback uploads. left/right are 0..255.
    // Returns true when the live motor levels changed.
    bool poll(int& left, int& right);

    void sync(const DeviceReport& report);

private:
    struct Effect {
        unsigned strong = 0;
        unsigned weak = 0;
    };

    bool writeAll(const void* data, std::size_t size);
    void emit(unsigned short type, unsigned short code, int value);
    void onUpload(int request_id, bool& changed);
    void onErase(int request_id, bool& changed);

    int fd_ = -1;
    bool primed_ = false;
    EvdevState last_{};
    int left_ = 0;
    int right_ = 0;
    std::map<int, Effect> effects_;
};

}  // namespace x15
