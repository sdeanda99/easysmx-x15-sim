#include "harness.hpp"

#include "x15/hall.hpp"
#include "x15/simulator.hpp"

#include <string>

namespace {

int button(const x15::Simulator& sim, x15::Button id) {
    return sim.telemetry().buttons[x15::indexOf(id)];
}

bool okReply(std::string_view reply) {
    return reply.find("\"ok\":true") != std::string_view::npos &&
           reply.find("\"ok\":false") == std::string_view::npos;
}

}  // namespace

TEST(simulator_boots_on_the_published_defaults) {
    x15::Simulator sim;
    const auto t = sim.telemetry();
    EXPECT_EQ(t.model, std::string(x15::kModel));
    EXPECT_EQ(t.vid, std::string("045e"));
    EXPECT_EQ(t.pid, std::string("028e"));
    EXPECT_EQ(t.dongle, std::string("1a34:f517"));
    EXPECT_EQ(t.mode, std::string("dongle_24g"));
    EXPECT_EQ(t.layout, std::string("pc_xinput"));
    EXPECT(t.connected);
    EXPECT_EQ(t.hz, 1000);
    EXPECT_EQ(t.seq, static_cast<std::uint64_t>(0));
    EXPECT_EQ(t.fault, std::string("none"));
    EXPECT_EQ(t.rgb_mode, std::string("solid"));
    EXPECT_EQ(t.rgb_color, std::string("#22d3ee"));
    EXPECT_EQ(t.remap_m1, std::string("dpad_left"));
    EXPECT_EQ(t.remap_m2, std::string("dpad_right"));
    EXPECT(!t.uinput_active);
    EXPECT_EQ(t.axes.lx, 0.0);
    EXPECT_EQ(x15::stickToHall(t.axes.lx), 0);
    EXPECT_EQ(x15::triggerToHall(t.axes.lt), 0);
}

TEST(set_is_partial_and_clamps_axes) {
    x15::Simulator sim;
    auto reply = sim.handleLine(R"({"cmd":"set","buttons":{"a":1},"axes":{"lx":0.5,"ly":2,"lt":-4}})");
    EXPECT(okReply(reply));
    EXPECT_EQ(button(sim, x15::Button::A), 1);
    EXPECT_EQ(button(sim, x15::Button::B), 0);
    EXPECT_EQ(sim.telemetry().axes.lx, 0.5);
    EXPECT_EQ(sim.telemetry().axes.ly, 1.0);
    EXPECT_EQ(sim.telemetry().axes.lt, 0.0);
    reply = sim.handleLine(R"({"cmd":"set","buttons":{"b":1}})");
    EXPECT_EQ(button(sim, x15::Button::A), 1);
    EXPECT_EQ(button(sim, x15::Button::B), 1);
    EXPECT_EQ(sim.telemetry().axes.lx, 0.5);
}

TEST(press_holds_for_the_requested_sim_time) {
    x15::Simulator sim;
    sim.handleLine(R"({"cmd":"press","button":"m1","ms":80})");
    EXPECT_EQ(button(sim, x15::Button::M1), 1);
    EXPECT_EQ(button(sim, x15::Button::DpadLeft), 1);
    sim.tick(79999);
    EXPECT_EQ(button(sim, x15::Button::M1), 1);
    sim.tick(1);
    EXPECT_EQ(button(sim, x15::Button::M1), 0);
    EXPECT_EQ(button(sim, x15::Button::DpadLeft), 0);
}

TEST(set_cancels_a_running_press) {
    x15::Simulator sim;
    sim.handleLine(R"({"cmd":"press","button":"a","ms":5000})");
    EXPECT_EQ(button(sim, x15::Button::A), 1);
    sim.handleLine(R"({"cmd":"set","buttons":{"a":0}})");
    EXPECT_EQ(button(sim, x15::Button::A), 0);
    sim.tick(1000);
    EXPECT_EQ(button(sim, x15::Button::A), 0);
}

TEST(mode_layout_and_combo_toggle) {
    x15::Simulator sim;
    sim.handleLine(R"({"cmd":"mode","mode":"bluetooth"})");
    EXPECT_EQ(sim.telemetry().mode, std::string("bluetooth"));
    sim.handleLine(R"({"cmd":"mode","mode":"usb_c"})");
    EXPECT_EQ(sim.telemetry().mode, std::string("usb_c"));
    sim.handleLine(R"({"cmd":"layout","layout":"switch"})");
    EXPECT_EQ(sim.telemetry().layout, std::string("switch"));

    sim.handleLine(R"({"cmd":"reset"})");
    EXPECT_EQ(sim.telemetry().layout, std::string("pc_xinput"));
    sim.handleLine(R"({"cmd":"set","buttons":{"b":1,"back":1,"start":1}})");
    EXPECT_EQ(sim.telemetry().layout, std::string("switch"));
    sim.tick(5000);
    EXPECT_EQ(sim.telemetry().layout, std::string("switch"));
    sim.handleLine(R"({"cmd":"set","buttons":{"b":0}})");
    EXPECT_EQ(sim.telemetry().layout, std::string("switch"));
    sim.handleLine(R"({"cmd":"set","buttons":{"b":1}})");
    EXPECT_EQ(sim.telemetry().layout, std::string("pc_xinput"));
}

TEST(remap_rewrites_back_buttons_onto_targets) {
    x15::Simulator sim;
    sim.handleLine(R"({"cmd":"remap","m1":"a","m2":"rb"})");
    EXPECT_EQ(sim.telemetry().remap_m1, std::string("a"));
    EXPECT_EQ(sim.telemetry().remap_m2, std::string("rb"));
    sim.handleLine(R"({"cmd":"set","buttons":{"m1":1,"m2":1}})");
    EXPECT_EQ(button(sim, x15::Button::M1), 1);
    EXPECT_EQ(button(sim, x15::Button::A), 1);
    EXPECT_EQ(button(sim, x15::Button::Rb), 1);
    EXPECT_EQ(button(sim, x15::Button::DpadLeft), 0);
}

TEST(turbo_three_speeds_gate_the_held_button) {
    x15::Simulator sim;
    sim.handleLine(R"({"cmd":"set","buttons":{"a":1}})");
    sim.handleLine(R"({"cmd":"turbo","button":"a","speed":3})");
    EXPECT_EQ(sim.telemetry().turbo_speed, 3);
    EXPECT_EQ(sim.telemetry().turbo_button, std::string("a"));
    EXPECT_EQ(button(sim, x15::Button::A), 1);
    sim.tick(x15::kTurboHalfUs[3]);
    EXPECT_EQ(button(sim, x15::Button::A), 0);
    sim.tick(x15::kTurboHalfUs[3]);
    EXPECT_EQ(button(sim, x15::Button::A), 1);

    sim.handleLine(R"({"cmd":"turbo","button":"a","speed":1})");
    EXPECT_EQ(button(sim, x15::Button::A), 1);
    sim.tick(x15::kTurboHalfUs[1]);
    EXPECT_EQ(button(sim, x15::Button::A), 0);

    sim.handleLine(R"({"cmd":"turbo","button":"a","speed":0})");
    EXPECT_EQ(sim.telemetry().turbo_speed, 0);
    EXPECT_EQ(sim.telemetry().turbo_button, std::string(""));
    EXPECT_EQ(button(sim, x15::Button::A), 1);
}

TEST(turbo_on_m1_rapid_fires_the_remap_target) {
    x15::Simulator sim;
    sim.handleLine(R"({"cmd":"set","buttons":{"m1":1}})");
    sim.handleLine(R"({"cmd":"turbo","button":"m1","speed":2})");
    EXPECT_EQ(button(sim, x15::Button::M1), 1);
    EXPECT_EQ(button(sim, x15::Button::DpadLeft), 1);
    sim.tick(x15::kTurboHalfUs[2]);
    EXPECT_EQ(button(sim, x15::Button::M1), 0);
    EXPECT_EQ(button(sim, x15::Button::DpadLeft), 0);
    sim.tick(x15::kTurboHalfUs[2]);
    EXPECT_EQ(button(sim, x15::Button::DpadLeft), 1);
}

TEST(disconnect_fault_drops_the_link_until_cleared) {
    x15::Simulator sim;
    sim.handleLine(R"({"cmd":"fault","type":"disconnect"})");
    EXPECT(!sim.telemetry().connected);
    EXPECT_EQ(sim.telemetry().fault, std::string("disconnect"));
    sim.tick(2000000);
    EXPECT(!sim.telemetry().connected);
    sim.handleLine(R"({"cmd":"fault","type":"none"})");
    EXPECT(sim.telemetry().connected);
}

TEST(usbc_rumble_loop_is_1_5s_and_repeats_while_rumble_holds) {
    EXPECT_EQ(x15::kUsbcRumbleDropUs, static_cast<std::uint32_t>(1500000));
    EXPECT_EQ(x15::kUsbcRumbleGraceUs, static_cast<std::uint32_t>(50000));
    x15::Simulator sim;
    sim.handleLine(R"({"cmd":"fault","type":"usbc_rumble_loop"})");
    EXPECT(!sim.telemetry().connected);
    EXPECT_EQ(sim.telemetry().rumble_left, 255);
    EXPECT_EQ(sim.telemetry().rumble_right, 255);
    sim.handleLine(R"({"cmd":"rumble","left":200,"right":10})");
    EXPECT(!sim.telemetry().connected);
    EXPECT_EQ(sim.telemetry().rumble_left, 200);
    EXPECT_EQ(sim.telemetry().rumble_right, 10);
    sim.tick(x15::kUsbcRumbleDropUs - 1000);
    EXPECT(!sim.telemetry().connected);
    sim.tick(1000);
    EXPECT(sim.telemetry().connected);
    sim.tick(x15::kUsbcRumbleGraceUs - 1000);
    EXPECT(sim.telemetry().connected);
    sim.tick(1000);
    EXPECT(!sim.telemetry().connected);
}

TEST(clearing_rumble_ends_the_loop_after_the_current_outage) {
    x15::Simulator sim;
    sim.handleLine(R"({"cmd":"fault","type":"usbc_rumble_loop"})");
    sim.handleLine(R"({"cmd":"rumble","left":40,"right":0})");
    EXPECT(!sim.telemetry().connected);
    sim.handleLine(R"({"cmd":"rumble","left":0,"right":0})");
    EXPECT(!sim.telemetry().connected);
    sim.tick(x15::kUsbcRumbleDropUs);
    EXPECT(sim.telemetry().connected);
    sim.tick(x15::kUsbcRumbleGraceUs);
    EXPECT(sim.telemetry().connected);
    EXPECT_EQ(sim.telemetry().fault, std::string("usbc_rumble_loop"));
}

TEST(rgb_rainbow_cycles_and_solid_keeps_the_color) {
    x15::Simulator sim;
    sim.handleLine(R"({"cmd":"rgb","mode":"rainbow","color":"#112233"})");
    EXPECT_EQ(sim.telemetry().rgb_mode, std::string("rainbow"));
    EXPECT_EQ(sim.telemetry().rgb_color, std::string("#ff0000"));
    sim.tick(x15::kRainbowCycleUs / 2);
    EXPECT_EQ(sim.telemetry().rgb_color, std::string("#00ffff"));
    sim.handleLine(R"({"cmd":"rgb","mode":"solid","color":"#ABCDEF"})");
    EXPECT_EQ(sim.telemetry().rgb_mode, std::string("solid"));
    EXPECT_EQ(sim.telemetry().rgb_color, std::string("#abcdef"));
    sim.handleLine(R"({"cmd":"rgb","mode":"off"})");
    EXPECT_EQ(sim.telemetry().rgb_mode, std::string("off"));
    EXPECT_EQ(sim.telemetry().rgb_color, std::string("#abcdef"));
}

TEST(zero_drift_is_exact_and_injected_drift_adds_then_clamps) {
    x15::Simulator sim;
    EXPECT_EQ(sim.drift().lx, 0.0);
    EXPECT_EQ(x15::stickToHall(sim.telemetry().axes.lx), 0);
    x15::Axes drift;
    drift.lx = 0.25;
    drift.lt = 0.5;
    sim.setDrift(drift);
    EXPECT_EQ(sim.telemetry().axes.lx, 0.25);
    EXPECT_EQ(sim.telemetry().axes.lt, 0.5);
    EXPECT_EQ(x15::stickToHall(0.25), x15::stickToHall(sim.telemetry().axes.lx));
    sim.handleLine(R"({"cmd":"set","axes":{"lx":0.9,"lt":0.9}})");
    EXPECT_EQ(sim.telemetry().axes.lx, 1.0);
    EXPECT_EQ(sim.telemetry().axes.lt, 1.0);
    EXPECT_EQ(x15::stickToHall(1.0), 32767);
    EXPECT_EQ(x15::stickToHall(-1.0), -32768);
    EXPECT_EQ(x15::triggerToHall(1.0), 32767);
    EXPECT_EQ(x15::triggerToUinput(1.0), 255);
    EXPECT_EQ(x15::stickToEvdevY(1.0), 32767);
    EXPECT_EQ(x15::stickToEvdevY(-1.0), -32768);
    EXPECT_EQ(x15::stickToEvdevY(0.0), 0);
}

TEST(reset_restores_play_state_and_keeps_drift_hz_and_seq) {
    x15::Simulator sim;
    sim.setPollingHz(250);
    x15::Axes drift;
    drift.ly = -0.2;
    sim.setDrift(drift);
    sim.setUinputActive(true);
    sim.publishTelemetry();
    sim.handleLine(R"({"cmd":"set","buttons":{"guide":1},"axes":{"rx":0.2}})");
    sim.handleLine(R"({"cmd":"mode","mode":"bluetooth"})");
    sim.handleLine(R"({"cmd":"fault","type":"disconnect"})");
    sim.handleLine(R"({"cmd":"turbo","button":"x","speed":2})");
    sim.handleLine(R"({"cmd":"reset"})");
    const auto t = sim.telemetry();
    EXPECT_EQ(t.mode, std::string("dongle_24g"));
    EXPECT_EQ(t.layout, std::string("pc_xinput"));
    EXPECT(t.connected);
    EXPECT_EQ(t.fault, std::string("none"));
    EXPECT_EQ(t.buttons[x15::indexOf(x15::Button::Guide)], 0);
    EXPECT_EQ(t.axes.ly, -0.2);
    EXPECT_EQ(t.axes.rx, 0.0);
    EXPECT_EQ(t.hz, 250);
    EXPECT(t.uinput_active);
    EXPECT_EQ(t.turbo_speed, 0);
    EXPECT_EQ(t.seq, static_cast<std::uint64_t>(1));
    EXPECT_EQ(t.remap_m1, std::string("dpad_left"));
    EXPECT_EQ(t.rgb_color, std::string("#22d3ee"));
}

TEST(publish_increments_seq_and_state_does_not) {
    x15::Simulator sim;
    const auto first = sim.publishTelemetry();
    EXPECT(first.find("\"seq\":1") != std::string::npos);
    const auto second = sim.publishTelemetry();
    EXPECT(second.find("\"seq\":2") != std::string::npos);
    const auto reply = sim.handleLine(R"({"cmd":"state"})");
    EXPECT(reply.find("\"seq\":2") != std::string::npos);
    const auto before = sim.generation();
    sim.handleLine(R"({"cmd":"state"})");
    EXPECT_EQ(sim.generation(), before);
    sim.handleLine(R"({"cmd":"set","buttons":{"x":1}})");
    EXPECT(sim.generation() != before);
}

TEST(bad_command_does_not_mutate_state) {
    x15::Simulator sim;
    sim.handleLine(R"({"cmd":"set","buttons":{"a":1}})");
    const auto reply = sim.handleLine(R"({"cmd":"mode","mode":"satellite"})");
    EXPECT(reply.find("\"ok\":false") != std::string::npos);
    EXPECT_EQ(button(sim, x15::Button::A), 1);
    EXPECT_EQ(sim.telemetry().mode, std::string("dongle_24g"));
}
