#include "x15/protocol.hpp"

#include "x15/json.hpp"

#include <cmath>

namespace x15 {
namespace {

bool integral(double value, int& out) {
    if (!std::isfinite(value)) {
        return false;
    }
    const double rounded = std::round(value);
    if (std::fabs(value - rounded) > 1e-9) {
        return false;
    }
    if (rounded < -1000000.0 || rounded > 1000000.0) {
        return false;
    }
    out = static_cast<int>(rounded);
    return true;
}

bool buttonValue(const Json& json, int& out) {
    if (json.isBool()) {
        out = json.b ? 1 : 0;
        return true;
    }
    if (!json.isNumber() || !std::isfinite(json.number)) {
        return false;
    }
    out = json.number != 0.0 ? 1 : 0;
    return true;
}

}  // namespace

const char* buttonName(Button button) {
    return kButtonNames[indexOf(button)];
}

std::optional<Button> buttonFromName(std::string_view name) {
    for (std::size_t i = 0; i < kButtonCount; ++i) {
        if (name == kButtonNames[i]) {
            return static_cast<Button>(i);
        }
    }
    return std::nullopt;
}

const char* modeName(LinkMode mode) {
    switch (mode) {
    case LinkMode::Dongle24g: return "dongle_24g";
    case LinkMode::Bluetooth: return "bluetooth";
    case LinkMode::UsbC: return "usb_c";
    }
    return "dongle_24g";
}

std::optional<LinkMode> modeFromName(std::string_view name) {
    if (name == "dongle_24g") return LinkMode::Dongle24g;
    if (name == "bluetooth") return LinkMode::Bluetooth;
    if (name == "usb_c") return LinkMode::UsbC;
    return std::nullopt;
}

const char* layoutName(Layout layout) {
    switch (layout) {
    case Layout::PcXInput: return "pc_xinput";
    case Layout::Switch: return "switch";
    }
    return "pc_xinput";
}

std::optional<Layout> layoutFromName(std::string_view name) {
    if (name == "pc_xinput") return Layout::PcXInput;
    if (name == "switch") return Layout::Switch;
    return std::nullopt;
}

const char* faultName(Fault fault) {
    switch (fault) {
    case Fault::None: return "none";
    case Fault::UsbcRumbleLoop: return "usbc_rumble_loop";
    case Fault::Disconnect: return "disconnect";
    }
    return "none";
}

std::optional<Fault> faultFromName(std::string_view name) {
    if (name == "none") return Fault::None;
    if (name == "usbc_rumble_loop") return Fault::UsbcRumbleLoop;
    if (name == "disconnect") return Fault::Disconnect;
    return std::nullopt;
}

const char* rgbName(RgbMode mode) {
    switch (mode) {
    case RgbMode::Rainbow: return "rainbow";
    case RgbMode::Solid: return "solid";
    case RgbMode::Off: return "off";
    }
    return "solid";
}

std::optional<RgbMode> rgbFromName(std::string_view name) {
    if (name == "rainbow") return RgbMode::Rainbow;
    if (name == "solid") return RgbMode::Solid;
    if (name == "off") return RgbMode::Off;
    return std::nullopt;
}

const char* axisName(Axis axis) {
    switch (axis) {
    case Axis::Lx: return "lx";
    case Axis::Ly: return "ly";
    case Axis::Rx: return "rx";
    case Axis::Ry: return "ry";
    case Axis::Lt: return "lt";
    case Axis::Rt: return "rt";
    }
    return "lx";
}

std::optional<Axis> axisFromName(std::string_view name) {
    if (name == "lx") return Axis::Lx;
    if (name == "ly") return Axis::Ly;
    if (name == "rx") return Axis::Rx;
    if (name == "ry") return Axis::Ry;
    if (name == "lt") return Axis::Lt;
    if (name == "rt") return Axis::Rt;
    return std::nullopt;
}

bool validColor(std::string_view color) {
    if (color.size() != 7 || color[0] != '#') {
        return false;
    }
    for (std::size_t i = 1; i < 7; ++i) {
        const char c = color[i];
        const bool hex = (c >= '0' && c <= '9') || (c >= 'a' && c <= 'f') || (c >= 'A' && c <= 'F');
        if (!hex) {
            return false;
        }
    }
    return true;
}

std::string normalizeColor(std::string_view color) {
    std::string out(color);
    for (std::size_t i = 1; i < out.size(); ++i) {
        if (out[i] >= 'A' && out[i] <= 'F') {
            out[i] = static_cast<char>(out[i] - 'A' + 'a');
        }
    }
    return out;
}

bool parseCommand(std::string_view line, Command& out, std::string& error) {
    while (!line.empty() && (line.back() == '\n' || line.back() == '\r' || line.back() == ' ' ||
                             line.back() == '\t')) {
        line.remove_suffix(1);
    }
    std::size_t begin = 0;
    while (begin < line.size()) {
        const char c = line[begin];
        if (c != ' ' && c != '\t') {
            break;
        }
        ++begin;
    }
    line.remove_prefix(begin);
    if (line.empty()) {
        error = "empty command";
        return false;
    }

    const JsonParse parsed = parseJson(line);
    if (!parsed.ok || !parsed.value.isObject()) {
        error = "invalid json";
        return false;
    }
    const Json& root = parsed.value;
    const Json* cmd = root.find("cmd");
    if (cmd == nullptr) {
        error = "missing cmd";
        return false;
    }
    if (!cmd->isString()) {
        error = "invalid cmd";
        return false;
    }

    Command command;
    const std::string& name = cmd->str;
    if (name == "set") {
        command.type = Command::Type::Set;
        if (const Json* buttons = root.find("buttons")) {
            if (!buttons->isObject()) {
                error = "invalid buttons";
                return false;
            }
            for (const auto& [key, value] : buttons->obj) {
                const auto button = buttonFromName(key);
                if (!button) {
                    error = "invalid button";
                    return false;
                }
                int down = 0;
                if (!buttonValue(value, down)) {
                    error = "invalid button";
                    return false;
                }
                command.buttons[indexOf(*button)] = down;
            }
        }
        if (const Json* axes = root.find("axes")) {
            if (!axes->isObject()) {
                error = "invalid axes";
                return false;
            }
            for (const auto& [key, value] : axes->obj) {
                const auto axis = axisFromName(key);
                if (!axis) {
                    error = "invalid axis";
                    return false;
                }
                if (!value.isNumber() || !std::isfinite(value.number)) {
                    error = "invalid axis";
                    return false;
                }
                command.axes[static_cast<std::size_t>(*axis)] = value.number;
            }
        }
    } else if (name == "press") {
        command.type = Command::Type::Press;
        const Json* button = root.find("button");
        if (button == nullptr || !button->isString()) {
            error = "missing button";
            return false;
        }
        const auto id = buttonFromName(button->str);
        if (!id) {
            error = "invalid button";
            return false;
        }
        command.press_button = *id;
        command.press_ms = 80;
        if (const Json* ms = root.find("ms")) {
            int value = 0;
            if (!ms->isNumber() || !integral(ms->number, value) || value < 0 || value > 60000) {
                error = "invalid ms";
                return false;
            }
            command.press_ms = value;
        }
    } else if (name == "mode") {
        command.type = Command::Type::Mode;
        const Json* mode = root.find("mode");
        if (mode == nullptr || !mode->isString()) {
            error = "missing mode";
            return false;
        }
        const auto id = modeFromName(mode->str);
        if (!id) {
            error = "invalid mode";
            return false;
        }
        command.mode = *id;
    } else if (name == "layout") {
        command.type = Command::Type::Layout;
        const Json* layout = root.find("layout");
        if (layout == nullptr || !layout->isString()) {
            error = "missing layout";
            return false;
        }
        const auto id = layoutFromName(layout->str);
        if (!id) {
            error = "invalid layout";
            return false;
        }
        command.layout = *id;
    } else if (name == "fault") {
        command.type = Command::Type::Fault;
        const Json* type = root.find("type");
        if (type == nullptr || !type->isString()) {
            error = "missing fault";
            return false;
        }
        const auto id = faultFromName(type->str);
        if (!id) {
            error = "invalid fault";
            return false;
        }
        command.fault = *id;
    } else if (name == "remap") {
        command.type = Command::Type::Remap;
        const Json* m1 = root.find("m1");
        const Json* m2 = root.find("m2");
        if (m1 == nullptr || m2 == nullptr || !m1->isString() || !m2->isString()) {
            error = "missing remap";
            return false;
        }
        const auto a = buttonFromName(m1->str);
        const auto b = buttonFromName(m2->str);
        if (!a || !b) {
            error = "invalid button";
            return false;
        }
        command.remap_m1 = *a;
        command.remap_m2 = *b;
    } else if (name == "turbo") {
        command.type = Command::Type::Turbo;
        const Json* speed = root.find("speed");
        int value = 0;
        if (speed == nullptr || !speed->isNumber() || !integral(speed->number, value) || value < 0 ||
            value > 3) {
            error = "invalid speed";
            return false;
        }
        command.turbo_speed = value;
        if (value == 0) {
            command.turbo_button = Button::A;
        } else {
            const Json* button = root.find("button");
            if (button == nullptr || !button->isString()) {
                error = "missing button";
                return false;
            }
            const auto id = buttonFromName(button->str);
            if (!id) {
                error = "invalid button";
                return false;
            }
            command.turbo_button = *id;
        }
    } else if (name == "rgb") {
        command.type = Command::Type::Rgb;
        const Json* mode = root.find("mode");
        if (mode == nullptr || !mode->isString()) {
            error = "missing mode";
            return false;
        }
        const auto id = rgbFromName(mode->str);
        if (!id) {
            error = "invalid rgb mode";
            return false;
        }
        command.rgb_mode = *id;
        if (const Json* color = root.find("color")) {
            if (!color->isString() || !validColor(color->str)) {
                error = "invalid color";
                return false;
            }
            command.rgb_color = normalizeColor(color->str);
        }
    } else if (name == "rumble") {
        command.type = Command::Type::Rumble;
        const Json* left = root.find("left");
        const Json* right = root.find("right");
        int l = 0;
        int r = 0;
        if (left == nullptr || right == nullptr || !left->isNumber() || !right->isNumber() ||
            !integral(left->number, l) || !integral(right->number, r) || l < 0 || l > 255 || r < 0 ||
            r > 255) {
            error = "invalid rumble";
            return false;
        }
        command.rumble_left = l;
        command.rumble_right = r;
    } else if (name == "reset") {
        command.type = Command::Type::Reset;
    } else if (name == "state") {
        command.type = Command::Type::State;
    } else {
        error = "unknown command";
        return false;
    }

    out = command;
    return true;
}

std::string serializeTelemetry(const Telemetry& t) {
    std::string o;
    o.reserve(768);
    o += "{\"model\":\"";
    o += jsonEscape(t.model);
    o += "\",\"vid\":\"";
    o += jsonEscape(t.vid);
    o += "\",\"pid\":\"";
    o += jsonEscape(t.pid);
    o += "\",\"dongle\":\"";
    o += jsonEscape(t.dongle);
    o += "\",\"mode\":\"";
    o += jsonEscape(t.mode);
    o += "\",\"layout\":\"";
    o += jsonEscape(t.layout);
    o += "\",\"connected\":";
    o += t.connected ? "true" : "false";
    o += ",\"hz\":";
    o += std::to_string(t.hz);
    o += ",\"seq\":";
    o += std::to_string(t.seq);
    o += ",\"fault\":\"";
    o += jsonEscape(t.fault);
    o += "\",\"rumble\":{\"left\":";
    o += std::to_string(t.rumble_left);
    o += ",\"right\":";
    o += std::to_string(t.rumble_right);
    o += "},\"turbo\":{\"button\":\"";
    o += jsonEscape(t.turbo_button);
    o += "\",\"speed\":";
    o += std::to_string(t.turbo_speed);
    o += "},\"rgb\":{\"mode\":\"";
    o += jsonEscape(t.rgb_mode);
    o += "\",\"color\":\"";
    o += jsonEscape(t.rgb_color);
    o += "\"},\"buttons\":{";
    for (std::size_t i = 0; i < kButtonCount; ++i) {
        if (i != 0) {
            o += ',';
        }
        o += '"';
        o += kButtonNames[i];
        o += "\":";
        o += std::to_string(t.buttons[i]);
    }
    o += "},\"axes\":{\"lx\":";
    o += formatNumber(t.axes.lx);
    o += ",\"ly\":";
    o += formatNumber(t.axes.ly);
    o += ",\"rx\":";
    o += formatNumber(t.axes.rx);
    o += ",\"ry\":";
    o += formatNumber(t.axes.ry);
    o += ",\"lt\":";
    o += formatNumber(t.axes.lt);
    o += ",\"rt\":";
    o += formatNumber(t.axes.rt);
    o += "},\"remap\":{\"m1\":\"";
    o += jsonEscape(t.remap_m1);
    o += "\",\"m2\":\"";
    o += jsonEscape(t.remap_m2);
    o += "\"},\"uinput_active\":";
    o += t.uinput_active ? "true" : "false";
    o += '}';
    return o;
}

std::string okReply(const Telemetry& telemetry) {
    std::string o = "{\"ok\":true,\"state\":";
    o += serializeTelemetry(telemetry);
    o += '}';
    return o;
}

std::string errorReply(std::string_view error, const Telemetry& telemetry) {
    std::string o = "{\"ok\":false,\"error\":\"";
    o += jsonEscape(error);
    o += "\",\"state\":";
    o += serializeTelemetry(telemetry);
    o += '}';
    return o;
}

}  // namespace x15
