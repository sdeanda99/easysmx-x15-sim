#pragma once

#include "x15/types.hpp"

#include <optional>
#include <string>
#include <string_view>

namespace x15 {

const char* buttonName(Button button);
std::optional<Button> buttonFromName(std::string_view name);

const char* modeName(LinkMode mode);
std::optional<LinkMode> modeFromName(std::string_view name);

const char* layoutName(Layout layout);
std::optional<Layout> layoutFromName(std::string_view name);

const char* faultName(Fault fault);
std::optional<Fault> faultFromName(std::string_view name);

const char* rgbName(RgbMode mode);
std::optional<RgbMode> rgbFromName(std::string_view name);

const char* axisName(Axis axis);
std::optional<Axis> axisFromName(std::string_view name);

struct Command {
    enum class Type {
        Set,
        Press,
        Mode,
        Layout,
        Fault,
        Remap,
        Turbo,
        Rgb,
        Rumble,
        Reset,
        State
    };

    Type type = Type::State;
    std::array<std::optional<int>, kButtonCount> buttons{};
    std::array<std::optional<double>, kAxisCount> axes{};
    Button press_button = Button::A;
    int press_ms = 80;
    LinkMode mode = LinkMode::Dongle24g;
    Layout layout = Layout::PcXInput;
    Fault fault = Fault::None;
    Button remap_m1 = Button::DpadLeft;
    Button remap_m2 = Button::DpadRight;
    Button turbo_button = Button::A;
    int turbo_speed = 0;
    RgbMode rgb_mode = RgbMode::Solid;
    std::optional<std::string> rgb_color;
    int rumble_left = 0;
    int rumble_right = 0;
};

// One JSON command per line. Returns false and sets error on reject.
bool parseCommand(std::string_view line, Command& out, std::string& error);

std::string serializeTelemetry(const Telemetry& telemetry);
std::string okReply(const Telemetry& telemetry);
std::string errorReply(std::string_view error, const Telemetry& telemetry);

bool validColor(std::string_view color);
std::string normalizeColor(std::string_view color);

}  // namespace x15
