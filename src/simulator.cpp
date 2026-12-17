#include "x15/simulator.hpp"

#include "x15/hall.hpp"

#include <algorithm>
#include <utility>

namespace x15 {
namespace {

int clampByte(int value) {
    if (value < 0) {
        return 0;
    }
    if (value > 255) {
        return 255;
    }
    return value;
}

std::string hsvColor(double hue) {
    while (hue < 0.0) {
        hue += 360.0;
    }
    while (hue >= 360.0) {
        hue -= 360.0;
    }
    const double hp = hue / 60.0;
    const double x = 1.0 - std::fabs(std::fmod(hp, 2.0) - 1.0);
    double r = 0;
    double g = 0;
    double b = 0;
    const int seg = static_cast<int>(hp);
    switch (seg) {
    case 0: r = 1; g = x; b = 0; break;
    case 1: r = x; g = 1; b = 0; break;
    case 2: r = 0; g = 1; b = x; break;
    case 3: r = 0; g = x; b = 1; break;
    case 4: r = x; g = 0; b = 1; break;
    default: r = 1; g = 0; b = x; break;
    }
    const int ri = static_cast<int>(std::llround(r * 255.0));
    const int gi = static_cast<int>(std::llround(g * 255.0));
    const int bi = static_cast<int>(std::llround(b * 255.0));
    constexpr char hex[] = "0123456789abcdef";
    std::string out = "#000000";
    auto put = [&](int byte, int offset) {
        const int v = std::clamp(byte, 0, 255);
        out[static_cast<std::size_t>(offset)] = hex[(v >> 4) & 0xF];
        out[static_cast<std::size_t>(offset + 1)] = hex[v & 0xF];
    };
    put(ri, 1);
    put(gi, 3);
    put(bi, 5);
    return out;
}

}  // namespace

Simulator::Simulator() { refresh(); }

void Simulator::setPollingHz(int hz) {
    if (hz < 1) {
        hz = 1;
    }
    if (hz > 8000) {
        hz = 8000;
    }
    hz_ = hz;
    refresh();
}

void Simulator::setDrift(const Axes& drift) {
    drift_ = drift;
    refresh();
}

void Simulator::setUinputActive(bool on) {
    uinput_active_ = on;
    refresh();
}

void Simulator::setRumble(int left, int right) {
    rumble_left_ = clampByte(left);
    rumble_right_ = clampByte(right);
    recomputeLink(0, false);
    refresh();
}

void Simulator::tick(std::uint32_t dt_us) {
    now_us_ += dt_us;
    releaseMomentaries();
    advanceTurbo(dt_us);
    advanceRainbow(dt_us);
    recomputeLink(dt_us, true);
    pollCombo();
    refresh();
}

std::string Simulator::handleLine(std::string_view line) {
    Command command;
    std::string error;
    if (!parseCommand(line, command, error)) {
        return errorReply(error, telemetry());
    }
    error = apply(command);
    if (!error.empty()) {
        return errorReply(error, telemetry());
    }
    return okReply(telemetry());
}

std::string Simulator::apply(const Command& command) {
    switch (command.type) {
    case Command::Type::Set:
        for (std::size_t i = 0; i < kButtonCount; ++i) {
            if (!command.buttons[i]) {
                continue;
            }
            latched_[i] = *command.buttons[i];
            clearMomentary(static_cast<Button>(i));
        }
        for (std::size_t i = 0; i < kAxisCount; ++i) {
            if (!command.axes[i]) {
                continue;
            }
            const Axis axis = static_cast<Axis>(i);
            double value = *command.axes[i];
            if (axis == Axis::Lt || axis == Axis::Rt) {
                value = clampUnit(value, 0.0, 1.0);
            } else {
                value = clampUnit(value, -1.0, 1.0);
            }
            commanded_.set(axis, value);
        }
        break;
    case Command::Type::Press: {
        const std::size_t i = indexOf(command.press_button);
        momentary_[i] = 1;
        const auto hold = static_cast<std::uint64_t>(command.press_ms) * static_cast<std::uint64_t>(1000);
        release_us_[i] = now_us_ + hold;
        break;
    }
    case Command::Type::Mode:
        mode_ = command.mode;
        break;
    case Command::Type::Layout:
        layout_ = command.layout;
        break;
    case Command::Type::Fault:
        fault_ = command.fault;
        // The reference fault arms both motors so the rumble meters show the
        // xpad -110 loop immediately. Clearing the fault releases them.
        if (fault_ == Fault::UsbcRumbleLoop) {
            rumble_left_ = 255;
            rumble_right_ = 255;
        } else if (fault_ == Fault::None) {
            rumble_left_ = 0;
            rumble_right_ = 0;
        }
        recomputeLink(0, false);
        break;
    case Command::Type::Remap:
        remap_m1_ = command.remap_m1;
        remap_m2_ = command.remap_m2;
        break;
    case Command::Type::Turbo:
        if (command.turbo_speed <= 0) {
            turbo_speed_ = 0;
            turbo_button_ = -1;
            turbo_phase_us_ = 0;
            turbo_on_ = true;
        } else {
            turbo_speed_ = command.turbo_speed;
            turbo_button_ = static_cast<int>(command.turbo_button);
            turbo_phase_us_ = 0;
            turbo_on_ = true;
        }
        break;
    case Command::Type::Rgb:
        rgb_mode_ = command.rgb_mode;
        if (command.rgb_color) {
            rgb_color_ = *command.rgb_color;
        }
        if (rgb_mode_ == RgbMode::Rainbow) {
            rainbow_hue_ = 0;
            rgb_shown_ = hsvColor(rainbow_hue_);
        } else {
            rgb_shown_ = rgb_color_;
        }
        break;
    case Command::Type::Rumble:
        rumble_left_ = command.rumble_left;
        rumble_right_ = command.rumble_right;
        recomputeLink(0, false);
        break;
    case Command::Type::Reset:
        commanded_ = {};
        latched_.fill(0);
        momentary_.fill(0);
        release_us_.fill(0);
        mode_ = LinkMode::Dongle24g;
        layout_ = Layout::PcXInput;
        fault_ = Fault::None;
        remap_m1_ = Button::DpadLeft;
        remap_m2_ = Button::DpadRight;
        turbo_speed_ = 0;
        turbo_button_ = -1;
        turbo_phase_us_ = 0;
        turbo_on_ = true;
        rgb_mode_ = RgbMode::Solid;
        rgb_color_ = kDefaultRgb;
        rgb_shown_ = kDefaultRgb;
        rainbow_hue_ = 0;
        rumble_left_ = 0;
        rumble_right_ = 0;
        link_down_ = false;
        down_remaining_us_ = 0;
        grace_remaining_us_ = 0;
        connected_ = true;
        combo_down_ = false;
        break;
    case Command::Type::State:
        break;
    }
    pollCombo();
    refresh();
    return {};
}

int Simulator::baseDown(Button button) const {
    const std::size_t i = indexOf(button);
    return (latched_[i] || momentary_[i]) ? 1 : 0;
}

int Simulator::sourceLevel(Button button) const {
    int down = baseDown(button);
    if (turbo_speed_ > 0 && turbo_button_ == static_cast<int>(button)) {
        down = (down && turbo_on_) ? 1 : 0;
    }
    return down;
}

int Simulator::output(Button button) const {
    int down = baseDown(button);
    if (button != Button::M1 && sourceLevel(Button::M1) && remap_m1_ == button) {
        down = 1;
    }
    if (button != Button::M2 && sourceLevel(Button::M2) && remap_m2_ == button) {
        down = 1;
    }
    if (turbo_speed_ > 0 && turbo_button_ == static_cast<int>(button)) {
        down = (down && turbo_on_) ? 1 : 0;
    }
    return down;
}

Axes Simulator::outputAxes() const {
    Axes out;
    const Axis sticks[] = {Axis::Lx, Axis::Ly, Axis::Rx, Axis::Ry};
    for (Axis axis : sticks) {
        out.set(axis, clampUnit(commanded_.get(axis) + drift_.get(axis), -1.0, 1.0));
    }
    out.lt = clampUnit(commanded_.lt + drift_.lt, 0.0, 1.0);
    out.rt = clampUnit(commanded_.rt + drift_.rt, 0.0, 1.0);
    return out;
}

void Simulator::releaseMomentaries() {
    for (std::size_t i = 0; i < kButtonCount; ++i) {
        if (momentary_[i] && now_us_ >= release_us_[i]) {
            momentary_[i] = 0;
        }
    }
}

void Simulator::advanceTurbo(std::uint32_t dt_us) {
    if (turbo_speed_ <= 0 || turbo_speed_ > 3) {
        return;
    }
    const std::uint32_t half = kTurboHalfUs[turbo_speed_];
    if (half == 0) {
        return;
    }
    const std::uint64_t total = turbo_phase_us_ + dt_us;
    const std::uint64_t steps = total / half;
    turbo_phase_us_ = total % half;
    if ((steps % 2ULL) != 0ULL) {
        turbo_on_ = !turbo_on_;
    }
}

void Simulator::advanceRainbow(std::uint32_t dt_us) {
    if (rgb_mode_ != RgbMode::Rainbow || dt_us == 0) {
        return;
    }
    rainbow_hue_ += 360.0 * (static_cast<double>(dt_us) / static_cast<double>(kRainbowCycleUs));
    while (rainbow_hue_ >= 360.0) {
        rainbow_hue_ -= 360.0;
    }
    rgb_shown_ = hsvColor(rainbow_hue_);
}

void Simulator::recomputeLink(std::uint32_t dt_us, bool from_tick) {
    if (fault_ == Fault::None) {
        link_down_ = false;
        down_remaining_us_ = 0;
        grace_remaining_us_ = 0;
        connected_ = true;
        return;
    }
    if (fault_ == Fault::Disconnect) {
        link_down_ = true;
        connected_ = false;
        return;
    }

    if (from_tick && link_down_) {
        if (dt_us >= down_remaining_us_) {
            link_down_ = false;
            down_remaining_us_ = 0;
            grace_remaining_us_ = kUsbcRumbleGraceUs;
        } else {
            down_remaining_us_ -= dt_us;
        }
    } else if (from_tick && grace_remaining_us_ > 0) {
        if (dt_us >= grace_remaining_us_) {
            grace_remaining_us_ = 0;
        } else {
            grace_remaining_us_ -= dt_us;
        }
    }

    if (!link_down_ && grace_remaining_us_ == 0 && rumbleActive()) {
        link_down_ = true;
        down_remaining_us_ = kUsbcRumbleDropUs;
    }
    connected_ = !link_down_;
}

void Simulator::pollCombo() {
    // B + Minus (back) + Plus (start), edge triggered on the physical chord.
    const bool held = baseDown(Button::B) && baseDown(Button::Back) && baseDown(Button::Start);
    if (held && !combo_down_) {
        layout_ = layout_ == Layout::PcXInput ? Layout::Switch : Layout::PcXInput;
    }
    combo_down_ = held;
}

void Simulator::refresh() {
    Telemetry snap = telemetry();
    snap.seq = 0;
    std::string key = serializeTelemetry(snap);
    if (!baselined_) {
        fingerprint_ = std::move(key);
        baselined_ = true;
        return;
    }
    if (key != fingerprint_) {
        fingerprint_ = std::move(key);
        ++generation_;
    }
}

void Simulator::clearMomentary(Button button) {
    const std::size_t i = indexOf(button);
    momentary_[i] = 0;
    release_us_[i] = 0;
}

Telemetry Simulator::telemetry() const {
    Telemetry t;
    t.mode = modeName(mode_);
    t.layout = layoutName(layout_);
    t.connected = connected_;
    t.hz = hz_;
    t.seq = seq_;
    t.fault = faultName(fault_);
    t.rumble_left = rumble_left_;
    t.rumble_right = rumble_right_;
    t.turbo_speed = turbo_speed_;
    t.turbo_button = turbo_button_ >= 0 ? buttonName(static_cast<Button>(turbo_button_)) : "";
    t.rgb_mode = rgbName(rgb_mode_);
    t.rgb_color = rgb_shown_;
    for (std::size_t i = 0; i < kButtonCount; ++i) {
        t.buttons[i] = output(static_cast<Button>(i));
    }
    t.axes = outputAxes();
    t.remap_m1 = buttonName(remap_m1_);
    t.remap_m2 = buttonName(remap_m2_);
    t.uinput_active = uinput_active_;
    return t;
}

std::string Simulator::publishTelemetry() {
    ++seq_;
    return serializeTelemetry(telemetry());
}

DeviceReport Simulator::deviceReport() const {
    DeviceReport report;
    for (std::size_t i = 0; i < kButtonCount; ++i) {
        report.buttons[i] = output(static_cast<Button>(i));
    }
    report.axes = outputAxes();
    report.layout = layout_;
    report.connected = connected_;
    return report;
}

}  // namespace x15
