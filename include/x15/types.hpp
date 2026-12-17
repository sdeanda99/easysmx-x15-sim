#pragma once

#include <array>
#include <cstdint>
#include <string>

namespace x15 {

inline constexpr const char* kVersion = "1.0.0";
inline constexpr const char* kModel = "EasySMX-X15";
inline constexpr const char* kVid = "045e";
inline constexpr const char* kPid = "028e";
inline constexpr const char* kDongle = "1a34:f517";
inline constexpr const char* kDefaultRgb = "#22d3ee";
inline constexpr const char* kDefaultSocket = "/tmp/easysmx-x15-sim.sock";
inline constexpr const char* kDefaultUdpHost = "127.0.0.1";
inline constexpr const char* kEvdevName = "Microsoft X-Box 360 pad";

inline constexpr std::uint16_t kVendorId = 0x045e;
inline constexpr std::uint16_t kProductId = 0x028e;
inline constexpr std::uint16_t kProductVersion = 0x0114;
inline constexpr std::uint16_t kDongleVendor = 0x1a34;
inline constexpr std::uint16_t kDongleProduct = 0xf517;
inline constexpr int kDefaultHz = 1000;
inline constexpr std::uint16_t kTelemetryPort = 45822;
inline constexpr int kDefaultHeartbeatMs = 100;

// USB-C xpad magic-message path returns -110 (ETIMEDOUT) and the device
// drops for 1.5s. After it reappears, a short grace keeps the link up long
// enough for a host to resend rumble and trip the loop again.
inline constexpr std::uint32_t kUsbcRumbleDropUs = 1500000;
inline constexpr std::uint32_t kUsbcRumbleGraceUs = 50000;

// Turbo half-periods: speed 1 = 5 Hz, 2 = 10 Hz, 3 = 20 Hz.
inline constexpr std::uint32_t kTurboHalfUs[4] = {0, 100000, 50000, 25000};
inline constexpr std::uint32_t kRainbowCycleUs = 3000000;

enum class Button : std::uint8_t {
    A = 0,
    B,
    X,
    Y,
    Lb,
    Rb,
    Back,
    Start,
    Guide,
    L3,
    R3,
    DpadUp,
    DpadDown,
    DpadLeft,
    DpadRight,
    M1,
    M2
};

inline constexpr std::size_t kButtonCount = 17;

inline constexpr std::array<const char*, kButtonCount> kButtonNames = {
    "a",        "b",         "x",        "y",         "lb",        "rb",
    "back",     "start",     "guide",    "l3",        "r3",        "dpad_up",
    "dpad_down", "dpad_left", "dpad_right", "m1",     "m2"};

enum class Axis : std::uint8_t { Lx = 0, Ly, Rx, Ry, Lt, Rt };
inline constexpr std::size_t kAxisCount = 6;

enum class LinkMode { Dongle24g, Bluetooth, UsbC };
enum class Layout { PcXInput, Switch };
enum class Fault { None, UsbcRumbleLoop, Disconnect };
enum class RgbMode { Solid, Rainbow, Off };

struct Axes {
    double lx = 0;
    double ly = 0;
    double rx = 0;
    double ry = 0;
    double lt = 0;
    double rt = 0;

    bool operator==(const Axes& o) const = default;

    double get(Axis axis) const {
        switch (axis) {
        case Axis::Lx: return lx;
        case Axis::Ly: return ly;
        case Axis::Rx: return rx;
        case Axis::Ry: return ry;
        case Axis::Lt: return lt;
        case Axis::Rt: return rt;
        }
        return 0;
    }

    void set(Axis axis, double value) {
        switch (axis) {
        case Axis::Lx: lx = value; break;
        case Axis::Ly: ly = value; break;
        case Axis::Rx: rx = value; break;
        case Axis::Ry: ry = value; break;
        case Axis::Lt: lt = value; break;
        case Axis::Rt: rt = value; break;
        }
    }
};

inline constexpr std::size_t indexOf(Button button) {
    return static_cast<std::size_t>(button);
}

struct Telemetry {
    std::string model = kModel;
    std::string vid = kVid;
    std::string pid = kPid;
    std::string dongle = kDongle;
    std::string mode = "dongle_24g";
    std::string layout = "pc_xinput";
    bool connected = true;
    int hz = kDefaultHz;
    std::uint64_t seq = 0;
    std::string fault = "none";
    int rumble_left = 0;
    int rumble_right = 0;
    std::string turbo_button;
    int turbo_speed = 0;
    std::string rgb_mode = "solid";
    std::string rgb_color = kDefaultRgb;
    std::array<int, kButtonCount> buttons{};
    Axes axes{};
    std::string remap_m1 = "dpad_left";
    std::string remap_m2 = "dpad_right";
    bool uinput_active = false;
};

// Snapshot pushed to the virtual Xbox 360 pad. Buttons are post-remap and
// post-turbo. Axes are normalized (sticks -1..1, triggers 0..1) after drift.
struct DeviceReport {
    std::array<int, kButtonCount> buttons{};
    Axes axes{};
    Layout layout = Layout::PcXInput;
    bool connected = true;
};

}  // namespace x15
