#pragma once

#include "x15/protocol.hpp"

#include <cstdint>
#include <string>
#include <string_view>

namespace x15 {

// Single-threaded device model. The daemon calls it from one thread.
// Sim time advances only through tick(). Commands apply immediately so the
// JSON reply already reflects the new state.
class Simulator {
public:
    Simulator();

    void setPollingHz(int hz);
    void setDrift(const Axes& drift);
    const Axes& drift() const { return drift_; }
    void setUinputActive(bool on);
    void setRumble(int left, int right);

    void tick(std::uint32_t dt_us);
    std::uint64_t nowUs() const { return now_us_; }
    std::uint64_t generation() const { return generation_; }

    std::string handleLine(std::string_view line);

    Telemetry telemetry() const;
    // Increments seq and returns the datagram body (no newline).
    std::string publishTelemetry();
    DeviceReport deviceReport() const;

private:
    std::string apply(const Command& command);
    int baseDown(Button button) const;
    int sourceLevel(Button button) const;
    int output(Button button) const;
    Axes outputAxes() const;
    void releaseMomentaries();
    void advanceTurbo(std::uint32_t dt_us);
    void advanceRainbow(std::uint32_t dt_us);
    void recomputeLink(std::uint32_t dt_us, bool from_tick);
    void pollCombo();
    void refresh();
    void clearMomentary(Button button);
    bool rumbleActive() const { return rumble_left_ > 0 || rumble_right_ > 0; }

    int hz_ = kDefaultHz;
    Axes commanded_{};
    Axes drift_{};
    std::array<int, kButtonCount> latched_{};
    std::array<int, kButtonCount> momentary_{};
    std::array<std::uint64_t, kButtonCount> release_us_{};

    LinkMode mode_ = LinkMode::Dongle24g;
    Layout layout_ = Layout::PcXInput;
    Fault fault_ = Fault::None;
    Button remap_m1_ = Button::DpadLeft;
    Button remap_m2_ = Button::DpadRight;

    int turbo_button_ = -1;
    int turbo_speed_ = 0;
    std::uint64_t turbo_phase_us_ = 0;
    bool turbo_on_ = true;

    RgbMode rgb_mode_ = RgbMode::Solid;
    std::string rgb_color_ = kDefaultRgb;
    std::string rgb_shown_ = kDefaultRgb;
    double rainbow_hue_ = 0;

    int rumble_left_ = 0;
    int rumble_right_ = 0;
    bool uinput_active_ = false;
    bool connected_ = true;
    bool link_down_ = false;
    std::uint32_t down_remaining_us_ = 0;
    std::uint32_t grace_remaining_us_ = 0;
    bool combo_down_ = false;

    std::uint64_t now_us_ = 0;
    std::uint64_t seq_ = 0;
    std::uint64_t generation_ = 1;
    bool baselined_ = false;
    std::string fingerprint_;
};

}  // namespace x15
