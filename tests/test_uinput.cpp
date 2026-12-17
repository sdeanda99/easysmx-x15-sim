#include "harness.hpp"

#include "x15/hall.hpp"
#include "x15/uinput_pad.hpp"

TEST(evdev_map_matches_xpad_ranges_and_switch_swap) {
    x15::DeviceReport report;
    report.buttons[x15::indexOf(x15::Button::A)] = 1;
    report.buttons[x15::indexOf(x15::Button::X)] = 1;
    report.buttons[x15::indexOf(x15::Button::Lb)] = 1;
    report.buttons[x15::indexOf(x15::Button::Guide)] = 1;
    report.buttons[x15::indexOf(x15::Button::DpadUp)] = 1;
    report.buttons[x15::indexOf(x15::Button::DpadLeft)] = 1;
    report.buttons[x15::indexOf(x15::Button::DpadRight)] = 1;
    report.axes.lx = -1;
    report.axes.ly = 1;
    report.axes.lt = 1;
    report.axes.rt = 0.5;
    report.layout = x15::Layout::PcXInput;

    const x15::EvdevState pc = x15::mapToEvdev(report);
    EXPECT_EQ(pc.btn_a, 1);
    EXPECT_EQ(pc.btn_b, 0);
    EXPECT_EQ(pc.btn_x, 1);
    EXPECT_EQ(pc.btn_y, 0);
    EXPECT_EQ(pc.btn_lb, 1);
    EXPECT_EQ(pc.btn_guide, 1);
    EXPECT_EQ(pc.abs_x, -32768);
    EXPECT_EQ(pc.abs_y, 32767);
    EXPECT_EQ(pc.abs_z, 255);
    EXPECT_EQ(pc.abs_rz, 128);
    EXPECT_EQ(pc.hat0x, 0);
    EXPECT_EQ(pc.hat0y, -1);

    report.layout = x15::Layout::Switch;
    const x15::EvdevState sw = x15::mapToEvdev(report);
    EXPECT_EQ(sw.btn_a, 0);
    EXPECT_EQ(sw.btn_b, 1);
    EXPECT_EQ(sw.btn_x, 0);
    EXPECT_EQ(sw.btn_y, 1);
    EXPECT_EQ(sw.btn_lb, 1);
}

TEST(rumble_magnitude_scales_to_xinput_bytes) {
    EXPECT_EQ(x15::magnitudeToUinput(0), 0);
    EXPECT_EQ(x15::magnitudeToUinput(65535), 255);
    EXPECT_EQ(x15::magnitudeToUinput(32768), 127);
}

TEST(uinput_open_fails_soft_when_the_node_is_not_writable) {
    x15::UinputPad pad;
    std::string error;
    const bool opened = pad.open(&error);
    if (!opened) {
        EXPECT(!pad.active());
        EXPECT(!error.empty());
        return;
    }
    EXPECT(pad.active());
    x15::DeviceReport report;
    pad.sync(report);
    int left = -1;
    int right = -1;
    pad.poll(left, right);
    EXPECT_EQ(left, 0);
    EXPECT_EQ(right, 0);
    pad.close();
    EXPECT(!pad.active());
}
