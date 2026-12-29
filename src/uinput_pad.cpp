#include "x15/uinput_pad.hpp"

#include <cerrno>
#include <cstring>
#include <utility>

#include <fcntl.h>
#ifdef __linux__
#include <linux/uinput.h>
#endif
#include <poll.h>
#include <unistd.h>

namespace x15 {
#ifdef __linux__
namespace {

int xioctl(int fd, unsigned long request, int value) {
    int rc = 0;
    do {
        rc = ::ioctl(fd, request, value);
    } while (rc < 0 && errno == EINTR);
    return rc;
}

template <typename T>
int xioctl(int fd, unsigned long request, T* value) {
    int rc = 0;
    do {
        rc = ::ioctl(fd, request, value);
    } while (rc < 0 && errno == EINTR);
    return rc;
}

bool setupAbs(int fd, int code, int min, int max, int fuzz, int flat, std::string* error) {
    uinput_abs_setup setup{};
    setup.code = static_cast<__u16>(code);
    setup.absinfo.minimum = min;
    setup.absinfo.maximum = max;
    setup.absinfo.fuzz = fuzz;
    setup.absinfo.flat = flat;
    if (xioctl(fd, UI_ABS_SETUP, &setup) < 0) {
        if (error != nullptr) {
            *error = std::string("UI_ABS_SETUP: ") + std::strerror(errno);
        }
        return false;
    }
    return true;
}

}  // namespace
#endif

EvdevState mapToEvdev(const DeviceReport& report) {
    EvdevState out;
    int a = report.buttons[indexOf(Button::A)];
    int b = report.buttons[indexOf(Button::B)];
    int x = report.buttons[indexOf(Button::X)];
    int y = report.buttons[indexOf(Button::Y)];
    // Switch face cluster is rotated relative to Xbox: bottom is B, right is A.
    if (report.layout == Layout::Switch) {
        std::swap(a, b);
        std::swap(x, y);
    }
    out.btn_a = a ? 1 : 0;
    out.btn_b = b ? 1 : 0;
    out.btn_x = x ? 1 : 0;
    out.btn_y = y ? 1 : 0;
    out.btn_lb = report.buttons[indexOf(Button::Lb)] ? 1 : 0;
    out.btn_rb = report.buttons[indexOf(Button::Rb)] ? 1 : 0;
    out.btn_back = report.buttons[indexOf(Button::Back)] ? 1 : 0;
    out.btn_start = report.buttons[indexOf(Button::Start)] ? 1 : 0;
    out.btn_guide = report.buttons[indexOf(Button::Guide)] ? 1 : 0;
    out.btn_l3 = report.buttons[indexOf(Button::L3)] ? 1 : 0;
    out.btn_r3 = report.buttons[indexOf(Button::R3)] ? 1 : 0;

    out.abs_x = stickToEvdevX(report.axes.lx);
    out.abs_y = stickToEvdevY(report.axes.ly);
    out.abs_rx = stickToEvdevX(report.axes.rx);
    out.abs_ry = stickToEvdevY(report.axes.ry);
    out.abs_z = triggerToUinput(report.axes.lt);
    out.abs_rz = triggerToUinput(report.axes.rt);

    const int left = report.buttons[indexOf(Button::DpadLeft)] ? 1 : 0;
    const int right = report.buttons[indexOf(Button::DpadRight)] ? 1 : 0;
    const int up = report.buttons[indexOf(Button::DpadUp)] ? 1 : 0;
    const int down = report.buttons[indexOf(Button::DpadDown)] ? 1 : 0;
    if (left != right) {
        out.hat0x = right ? 1 : -1;
    }
    if (up != down) {
        out.hat0y = down ? 1 : -1;
    }
    return out;
}

#ifdef __linux__
UinputPad::~UinputPad() { close(); }

bool UinputPad::open(std::string* error) {
    close();
    fd_ = ::open("/dev/uinput", O_RDWR | O_NONBLOCK | O_CLOEXEC);
    if (fd_ < 0) {
        if (error != nullptr) {
            *error = std::string("/dev/uinput: ") + std::strerror(errno);
        }
        return false;
    }

    const int ev_bits[] = {EV_KEY, EV_ABS, EV_FF};
    for (int bit : ev_bits) {
        if (xioctl(fd_, UI_SET_EVBIT, bit) < 0) {
            if (error != nullptr) {
                *error = std::string("UI_SET_EVBIT: ") + std::strerror(errno);
            }
            close();
            return false;
        }
    }
    const int keys[] = {BTN_A, BTN_B,     BTN_X,      BTN_Y,      BTN_TL,     BTN_TR,
                        BTN_SELECT, BTN_START, BTN_MODE, BTN_THUMBL, BTN_THUMBR};
    for (int key : keys) {
        if (xioctl(fd_, UI_SET_KEYBIT, key) < 0) {
            if (error != nullptr) {
                *error = std::string("UI_SET_KEYBIT: ") + std::strerror(errno);
            }
            close();
            return false;
        }
    }
    if (xioctl(fd_, UI_SET_FFBIT, FF_RUMBLE) < 0) {
        if (error != nullptr) {
            *error = std::string("UI_SET_FFBIT: ") + std::strerror(errno);
        }
        close();
        return false;
    }

    const char* phys = "easysmx/x15/xinput";
    if (xioctl(fd_, UI_SET_PHYS, phys) < 0) {
        // PHYS is optional; keep going when the kernel rejects it.
    }

    auto failAbs = [&](int code, int min, int max, int fuzz, int flat) {
        if (!setupAbs(fd_, code, min, max, fuzz, flat, error)) {
            close();
            return true;
        }
        return false;
    };
    if (failAbs(ABS_X, -32768, 32767, 16, 128) || failAbs(ABS_Y, -32768, 32767, 16, 128) ||
        failAbs(ABS_RX, -32768, 32767, 16, 128) || failAbs(ABS_RY, -32768, 32767, 16, 128) ||
        failAbs(ABS_Z, 0, 255, 0, 0) || failAbs(ABS_RZ, 0, 255, 0, 0) ||
        failAbs(ABS_HAT0X, -1, 1, 0, 0) || failAbs(ABS_HAT0Y, -1, 1, 0, 0)) {
        return false;
    }

    uinput_setup setup{};
    setup.id.bustype = BUS_USB;
    setup.id.vendor = kVendorId;
    setup.id.product = kProductId;
    setup.id.version = kProductVersion;
    setup.ff_effects_max = 16;
    std::strncpy(setup.name, kEvdevName, UINPUT_MAX_NAME_SIZE - 1);
    if (xioctl(fd_, UI_DEV_SETUP, &setup) < 0) {
        if (error != nullptr) {
            *error = std::string("UI_DEV_SETUP: ") + std::strerror(errno);
        }
        close();
        return false;
    }
    if (xioctl(fd_, UI_DEV_CREATE, 0) < 0) {
        if (error != nullptr) {
            *error = std::string("UI_DEV_CREATE: ") + std::strerror(errno);
        }
        close();
        return false;
    }
    primed_ = false;
    last_ = {};
    left_ = 0;
    right_ = 0;
    effects_.clear();
    return true;
}

void UinputPad::close() noexcept {
    if (fd_ < 0) {
        return;
    }
    xioctl(fd_, UI_DEV_DESTROY, 0);
    ::close(fd_);
    fd_ = -1;
    primed_ = false;
    effects_.clear();
    left_ = 0;
    right_ = 0;
}

bool UinputPad::writeAll(const void* data, std::size_t size) {
    const auto* bytes = static_cast<const char*>(data);
    std::size_t off = 0;
    while (off < size) {
        const ssize_t n = ::write(fd_, bytes + off, size - off);
        if (n > 0) {
            off += static_cast<std::size_t>(n);
            continue;
        }
        if (n < 0 && errno == EINTR) {
            continue;
        }
        if (n < 0 && (errno == EAGAIN || errno == EWOULDBLOCK)) {
            pollfd pfd{fd_, POLLOUT, 0};
            ::poll(&pfd, 1, 5);
            continue;
        }
        return false;
    }
    return true;
}

void UinputPad::emit(unsigned short type, unsigned short code, int value) {
    input_event ev{};
    ev.type = type;
    ev.code = code;
    ev.value = value;
    writeAll(&ev, sizeof(ev));
}

void UinputPad::onUpload(int request_id, bool& changed) {
    uinput_ff_upload upload{};
    upload.request_id = static_cast<__u32>(request_id);
    if (xioctl(fd_, UI_BEGIN_FF_UPLOAD, &upload) < 0) {
        return;
    }
    if (upload.effect.type == FF_RUMBLE && upload.effect.id >= 0) {
        Effect effect;
        effect.strong = upload.effect.u.rumble.strong_magnitude;
        effect.weak = upload.effect.u.rumble.weak_magnitude;
        effects_[upload.effect.id] = effect;
    }
    static_cast<void>(changed);
    upload.retval = 0;
    xioctl(fd_, UI_END_FF_UPLOAD, &upload);
}

void UinputPad::onErase(int request_id, bool& changed) {
    uinput_ff_erase erase{};
    erase.request_id = static_cast<__u32>(request_id);
    if (xioctl(fd_, UI_BEGIN_FF_ERASE, &erase) < 0) {
        return;
    }
    effects_.erase(static_cast<int>(erase.effect_id));
    erase.retval = 0;
    xioctl(fd_, UI_END_FF_ERASE, &erase);
    if (effects_.empty() && (left_ != 0 || right_ != 0)) {
        left_ = 0;
        right_ = 0;
        changed = true;
    }
}

bool UinputPad::poll(int& left, int& right) {
    bool changed = false;
    if (fd_ < 0) {
        left = 0;
        right = 0;
        return false;
    }
    for (;;) {
        input_event ev{};
        const ssize_t n = ::read(fd_, &ev, sizeof(ev));
        if (n < 0) {
            if (errno == EINTR) {
                continue;
            }
            break;
        }
        if (n != static_cast<ssize_t>(sizeof(ev))) {
            break;
        }
        if (ev.type == EV_UINPUT && ev.code == UI_FF_UPLOAD) {
            onUpload(ev.value, changed);
        } else if (ev.type == EV_UINPUT && ev.code == UI_FF_ERASE) {
            onErase(ev.value, changed);
        } else if (ev.type == EV_FF) {
            if (ev.value != 0) {
                const auto it = effects_.find(ev.code);
                if (it != effects_.end()) {
                    const int l = magnitudeToUinput(it->second.strong);
                    const int r = magnitudeToUinput(it->second.weak);
                    if (l != left_ || r != right_) {
                        left_ = l;
                        right_ = r;
                        changed = true;
                    }
                }
            } else if (left_ != 0 || right_ != 0) {
                left_ = 0;
                right_ = 0;
                changed = true;
            }
        }
    }
    left = left_;
    right = right_;
    return changed;
}

void UinputPad::sync(const DeviceReport& report) {
    if (fd_ < 0 || !report.connected) {
        return;
    }
    const EvdevState now = mapToEvdev(report);
    bool any = !primed_;
    auto key = [&](int& last, int cur, int code) {
        if (!primed_ || last != cur) {
            emit(EV_KEY, static_cast<unsigned short>(code), cur ? 1 : 0);
            last = cur;
            any = true;
        }
    };
    auto axis = [&](int& last, int cur, int code) {
        if (!primed_ || last != cur) {
            emit(EV_ABS, static_cast<unsigned short>(code), cur);
            last = cur;
            any = true;
        }
    };
    key(last_.btn_a, now.btn_a, BTN_A);
    key(last_.btn_b, now.btn_b, BTN_B);
    key(last_.btn_x, now.btn_x, BTN_X);
    key(last_.btn_y, now.btn_y, BTN_Y);
    key(last_.btn_lb, now.btn_lb, BTN_TL);
    key(last_.btn_rb, now.btn_rb, BTN_TR);
    key(last_.btn_back, now.btn_back, BTN_SELECT);
    key(last_.btn_start, now.btn_start, BTN_START);
    key(last_.btn_guide, now.btn_guide, BTN_MODE);
    key(last_.btn_l3, now.btn_l3, BTN_THUMBL);
    key(last_.btn_r3, now.btn_r3, BTN_THUMBR);
    axis(last_.abs_x, now.abs_x, ABS_X);
    axis(last_.abs_y, now.abs_y, ABS_Y);
    axis(last_.abs_rx, now.abs_rx, ABS_RX);
    axis(last_.abs_ry, now.abs_ry, ABS_RY);
    axis(last_.abs_z, now.abs_z, ABS_Z);
    axis(last_.abs_rz, now.abs_rz, ABS_RZ);
    axis(last_.hat0x, now.hat0x, ABS_HAT0X);
    axis(last_.hat0y, now.hat0y, ABS_HAT0Y);
    if (any) {
        emit(EV_SYN, SYN_REPORT, 0);
    }
    primed_ = true;
}

#else  // no /dev/uinput: telemetry and the control socket still work
UinputPad::~UinputPad() { close(); }
bool UinputPad::open(std::string* error) {
    if (error != nullptr) *error = "uinput is Linux only";
    return false;
}
void UinputPad::close() noexcept { fd_ = -1; }
bool UinputPad::poll(int& left, int& right) {
    left = right = 0;
    return false;
}
void UinputPad::sync(const DeviceReport&) {}
#endif

}  // namespace x15
