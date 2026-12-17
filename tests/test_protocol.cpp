#include "harness.hpp"

#include "x15/protocol.hpp"

namespace {

const char* kDefaultTelemetry =
    "{\"model\":\"EasySMX-X15\",\"vid\":\"045e\",\"pid\":\"028e\",\"dongle\":\"1a34:f517\","
    "\"mode\":\"dongle_24g\",\"layout\":\"pc_xinput\",\"connected\":true,\"hz\":1000,\"seq\":0,"
    "\"fault\":\"none\",\"rumble\":{\"left\":0,\"right\":0},\"turbo\":{\"button\":\"\",\"speed\":0},"
    "\"rgb\":{\"mode\":\"solid\",\"color\":\"#22d3ee\"},\"buttons\":{\"a\":0,\"b\":0,\"x\":0,\"y\":0,"
    "\"lb\":0,\"rb\":0,\"back\":0,\"start\":0,\"guide\":0,\"l3\":0,\"r3\":0,\"dpad_up\":0,"
    "\"dpad_down\":0,\"dpad_left\":0,\"dpad_right\":0,\"m1\":0,\"m2\":0},\"axes\":{\"lx\":0.0,"
    "\"ly\":0.0,\"rx\":0.0,\"ry\":0.0,\"lt\":0.0,\"rt\":0.0},\"remap\":{\"m1\":\"dpad_left\","
    "\"m2\":\"dpad_right\"},\"uinput_active\":false}";

}  // namespace

TEST(default_telemetry_matches_wire_contract) {
    EXPECT_EQ(x15::serializeTelemetry(x15::Telemetry{}), std::string(kDefaultTelemetry));
}

TEST(ok_and_error_replies_are_single_line_objects) {
    const std::string ok = x15::okReply(x15::Telemetry{});
    EXPECT(ok.find('\n') == std::string::npos);
    EXPECT(ok.rfind("{\"ok\":true,\"state\":", 0) == 0);
    EXPECT_EQ(ok.back(), '}');
    const std::string err = x15::errorReply("invalid mode", x15::Telemetry{});
    EXPECT(err.find("{\"ok\":false,\"error\":\"invalid mode\",\"state\":{") == 0);
    EXPECT(err.find("\"model\":\"EasySMX-X15\"") != std::string::npos);
}

TEST(parse_every_command) {
    x15::Command command;
    std::string error;
    EXPECT(x15::parseCommand(
        R"({"cmd":"set","buttons":{"a":1,"m2":0},"axes":{"lx":0.5,"rt":1}})", command, error));
    EXPECT(command.type == x15::Command::Type::Set);
    EXPECT_EQ(*command.buttons[x15::indexOf(x15::Button::A)], 1);
    EXPECT_EQ(*command.axes[static_cast<std::size_t>(x15::Axis::Lx)], 0.5);

    EXPECT(x15::parseCommand(R"({"cmd":"press","button":"m1","ms":80})", command, error));
    EXPECT(command.press_button == x15::Button::M1);
    EXPECT_EQ(command.press_ms, 80);

    EXPECT(x15::parseCommand(R"({"cmd":"press","button":"a"})", command, error));
    EXPECT_EQ(command.press_ms, 80);

    EXPECT(x15::parseCommand(R"({"cmd":"mode","mode":"usb_c"})", command, error));
    EXPECT(command.mode == x15::LinkMode::UsbC);
    EXPECT(x15::parseCommand(R"({"cmd":"layout","layout":"switch"})", command, error));
    EXPECT(command.layout == x15::Layout::Switch);
    EXPECT(x15::parseCommand(R"({"cmd":"fault","type":"usbc_rumble_loop"})", command, error));
    EXPECT(command.fault == x15::Fault::UsbcRumbleLoop);
    EXPECT(x15::parseCommand(R"({"cmd":"remap","m1":"a","m2":"b"})", command, error));
    EXPECT(command.remap_m1 == x15::Button::A);
    EXPECT(command.remap_m2 == x15::Button::B);
    EXPECT(x15::parseCommand(R"({"cmd":"turbo","button":"a","speed":3})", command, error));
    EXPECT_EQ(command.turbo_speed, 3);
    EXPECT(x15::parseCommand(R"({"cmd":"rgb","mode":"rainbow","color":"#22D3EE"})", command, error));
    EXPECT(command.rgb_mode == x15::RgbMode::Rainbow);
    EXPECT_EQ(*command.rgb_color, std::string("#22d3ee"));
    EXPECT(x15::parseCommand(R"({"cmd":"rumble","left":128,"right":0})", command, error));
    EXPECT_EQ(command.rumble_left, 128);
    EXPECT(x15::parseCommand(R"({"cmd":"reset"})", command, error));
    EXPECT(command.type == x15::Command::Type::Reset);
    EXPECT(x15::parseCommand(R"({"cmd":"state"})", command, error));
    EXPECT(command.type == x15::Command::Type::State);
}

TEST(parse_rejects_bad_commands) {
    x15::Command command;
    std::string error;
    EXPECT(!x15::parseCommand("", command, error));
    EXPECT_EQ(error, std::string("empty command"));
    EXPECT(!x15::parseCommand("{", command, error));
    EXPECT_EQ(error, std::string("invalid json"));
    EXPECT(!x15::parseCommand(R"({"cmd":"nope"})", command, error));
    EXPECT_EQ(error, std::string("unknown command"));
    EXPECT(!x15::parseCommand(R"({"cmd":"mode","mode":"wifi"})", command, error));
    EXPECT_EQ(error, std::string("invalid mode"));
    EXPECT(!x15::parseCommand(R"({"cmd":"fault","type":"explode"})", command, error));
    EXPECT_EQ(error, std::string("invalid fault"));
    EXPECT(!x15::parseCommand(R"({"cmd":"turbo","button":"a","speed":4})", command, error));
    EXPECT_EQ(error, std::string("invalid speed"));
    EXPECT(!x15::parseCommand(R"({"cmd":"rgb","mode":"solid","color":"red"})", command, error));
    EXPECT_EQ(error, std::string("invalid color"));
    EXPECT(!x15::parseCommand(R"({"cmd":"set","buttons":{"nope":1}})", command, error));
    EXPECT_EQ(error, std::string("invalid button"));
    EXPECT(!x15::parseCommand(R"({"cmd":"remap","m1":"a"})", command, error));
    EXPECT_EQ(error, std::string("missing remap"));
    EXPECT(!x15::parseCommand(R"({"nope":1})", command, error));
    EXPECT_EQ(error, std::string("missing cmd"));
}

TEST(button_names_cover_the_contract) {
    EXPECT_EQ(x15::kButtonCount, static_cast<std::size_t>(17));
    EXPECT_EQ(std::string(x15::buttonName(x15::Button::M1)), std::string("m1"));
    EXPECT_EQ(std::string(x15::buttonName(x15::Button::DpadRight)), std::string("dpad_right"));
    EXPECT(x15::buttonFromName("guide") == x15::Button::Guide);
    EXPECT(!x15::buttonFromName("lt").has_value());
    EXPECT(x15::validColor("#22d3ee"));
    EXPECT(x15::validColor("#AABBCC"));
    EXPECT(!x15::validColor("#22d3e"));
    EXPECT(!x15::validColor("22d3ee"));
}
