#include "x15/compat.hpp"
#include "x15/json.hpp"
#include "x15/protocol.hpp"

#include <cerrno>
#include <charconv>
#include <cstdio>
#include <cstring>
#include <iostream>
#include <string>
#include <string_view>
#include <system_error>
#include <vector>

#include <sys/socket.h>
#include <sys/time.h>
#include <sys/un.h>
#include <unistd.h>

namespace {

void usage(std::ostream& out) {
    out << "x15-ctl " << x15::kVersion << " — EasySMX X15 emulator client\n"
        << "Usage: x15-ctl [--socket PATH] <command> [args]\n"
        << "  state\n"
        << "  reset\n"
        << "  press <button> [ms]\n"
        << "  mode <dongle_24g|bluetooth|usb_c>\n"
        << "  layout <pc_xinput|switch>\n"
        << "  fault <none|usbc_rumble_loop|disconnect>\n"
        << "  remap <m1-button> <m2-button>\n"
        << "  turbo <button> <speed 0..3>\n"
        << "  rgb <rainbow|solid|off> [#RRGGBB]\n"
        << "  rumble <left 0..255> <right 0..255>\n"
        << "  set <button=0|1> ... <axis=float> ...\n";
}

bool parseInt(std::string_view text, int& out) {
    int value = 0;
    const auto parsed = std::from_chars(text.data(), text.data() + text.size(), value);
    if (parsed.ec != std::errc() || parsed.ptr != text.data() + text.size()) {
        return false;
    }
    out = value;
    return true;
}

bool parseDouble(std::string_view text, double& out) {
    double value = 0;
    const auto parsed = std::from_chars(text.data(), text.data() + text.size(), value);
    if (parsed.ec != std::errc() || parsed.ptr != text.data() + text.size()) {
        return false;
    }
    out = value;
    return true;
}

std::string quote(std::string_view text) {
    return "\"" + x15::jsonEscape(text) + "\"";
}

bool sendAll(int fd, std::string_view data) {
    while (!data.empty()) {
        const ssize_t n = ::send(fd, data.data(), data.size(), MSG_NOSIGNAL);
        if (n < 0) {
            if (errno == EINTR) {
                continue;
            }
            return false;
        }
        data.remove_prefix(static_cast<std::size_t>(n));
    }
    return true;
}

bool readLine(int fd, std::string& out) {
    out.clear();
    char buf[1024];
    while (out.size() < 1024 * 1024) {
        const ssize_t n = ::recv(fd, buf, sizeof(buf), 0);
        if (n < 0) {
            if (errno == EINTR) {
                continue;
            }
            return false;
        }
        if (n == 0) {
            return !out.empty();
        }
        out.append(buf, static_cast<std::size_t>(n));
        const auto pos = out.find('\n');
        if (pos != std::string::npos) {
            out.resize(pos);
            return true;
        }
    }
    return false;
}

}  // namespace

int main(int argc, char** argv) {
    std::string socket_path = x15::kDefaultSocket;
    std::vector<std::string> args;
    for (int i = 1; i < argc; ++i) {
        const std::string_view arg = argv[i];
        if (arg == "--help" || arg == "-h") {
            usage(std::cout);
            return 0;
        }
        if (arg == "--socket") {
            if (i + 1 >= argc) {
                usage(std::cerr);
                return 2;
            }
            socket_path = argv[++i];
            continue;
        }
        args.emplace_back(arg);
    }
    if (args.empty()) {
        usage(std::cerr);
        return 2;
    }

    const std::string& cmd = args[0];
    std::string line;
    if (cmd == "state") {
        line = "{\"cmd\":\"state\"}";
    } else if (cmd == "reset") {
        line = "{\"cmd\":\"reset\"}";
    } else if (cmd == "press") {
        if (args.size() < 2 || args.size() > 3) {
            usage(std::cerr);
            return 2;
        }
        line = "{\"cmd\":\"press\",\"button\":" + quote(args[1]);
        if (args.size() == 3) {
            int ms = 0;
            if (!parseInt(args[2], ms)) {
                std::cerr << "invalid ms\n";
                return 2;
            }
            line += ",\"ms\":" + std::to_string(ms);
        }
        line += "}";
    } else if (cmd == "mode" || cmd == "layout") {
        if (args.size() != 2) {
            usage(std::cerr);
            return 2;
        }
        line = "{\"cmd\":" + quote(cmd) + ",\"" + cmd + "\":" + quote(args[1]) + "}";
    } else if (cmd == "fault") {
        if (args.size() != 2) {
            usage(std::cerr);
            return 2;
        }
        line = "{\"cmd\":\"fault\",\"type\":" + quote(args[1]) + "}";
    } else if (cmd == "remap") {
        if (args.size() != 3) {
            usage(std::cerr);
            return 2;
        }
        line = "{\"cmd\":\"remap\",\"m1\":" + quote(args[1]) + ",\"m2\":" + quote(args[2]) + "}";
    } else if (cmd == "turbo") {
        if (args.size() != 3) {
            usage(std::cerr);
            return 2;
        }
        int speed = 0;
        if (!parseInt(args[2], speed)) {
            std::cerr << "invalid speed\n";
            return 2;
        }
        line = "{\"cmd\":\"turbo\",\"button\":" + quote(args[1]) + ",\"speed\":" + std::to_string(speed) +
               "}";
    } else if (cmd == "rgb") {
        if (args.size() < 2 || args.size() > 3) {
            usage(std::cerr);
            return 2;
        }
        line = "{\"cmd\":\"rgb\",\"mode\":" + quote(args[1]);
        if (args.size() == 3) {
            line += ",\"color\":" + quote(args[2]);
        }
        line += "}";
    } else if (cmd == "rumble") {
        if (args.size() != 3) {
            usage(std::cerr);
            return 2;
        }
        int left = 0;
        int right = 0;
        if (!parseInt(args[1], left) || !parseInt(args[2], right)) {
            std::cerr << "invalid rumble\n";
            return 2;
        }
        line = "{\"cmd\":\"rumble\",\"left\":" + std::to_string(left) + ",\"right\":" +
               std::to_string(right) + "}";
    } else if (cmd == "set") {
        if (args.size() < 2) {
            usage(std::cerr);
            return 2;
        }
        std::string buttons;
        std::string axes;
        for (std::size_t i = 1; i < args.size(); ++i) {
            const auto eq = args[i].find('=');
            if (eq == std::string::npos || eq == 0) {
                std::cerr << "expected key=value, got " << args[i] << "\n";
                return 2;
            }
            const std::string key = args[i].substr(0, eq);
            const std::string value = args[i].substr(eq + 1);
            if (x15::buttonFromName(key)) {
                int down = 0;
                if (!parseInt(value, down)) {
                    std::cerr << "invalid button value\n";
                    return 2;
                }
                if (!buttons.empty()) {
                    buttons += ',';
                }
                buttons += quote(key) + ":" + std::to_string(down);
            } else if (x15::axisFromName(key)) {
                double axis = 0;
                if (!parseDouble(value, axis)) {
                    std::cerr << "invalid axis value\n";
                    return 2;
                }
                if (!axes.empty()) {
                    axes += ',';
                }
                axes += quote(key) + ":" + x15::formatNumber(axis);
            } else {
                std::cerr << "unknown control " << key << "\n";
                return 2;
            }
        }
        line = "{\"cmd\":\"set\"";
        if (!buttons.empty()) {
            line += ",\"buttons\":{" + buttons + "}";
        }
        if (!axes.empty()) {
            line += ",\"axes\":{" + axes + "}";
        }
        line += "}";
    } else {
        usage(std::cerr);
        return 2;
    }

    const int fd = X15_SOCKET(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0);
    if (fd < 0) {
        std::cerr << "socket: " << std::strerror(errno) << "\n";
        return 1;
    }
    sockaddr_un addr{};
    addr.sun_family = AF_UNIX;
    if (socket_path.size() >= sizeof(addr.sun_path)) {
        std::cerr << "socket path is too long\n";
        ::close(fd);
        return 1;
    }
    std::snprintf(addr.sun_path, sizeof(addr.sun_path), "%s", socket_path.c_str());
    if (::connect(fd, reinterpret_cast<sockaddr*>(&addr), sizeof(addr)) < 0) {
        std::cerr << "connect " << socket_path << ": " << std::strerror(errno) << "\n";
        ::close(fd);
        return 1;
    }
    timeval tv{};
    tv.tv_sec = 2;
    ::setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof(tv));
    ::setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &tv, sizeof(tv));

    line.push_back('\n');
    if (!sendAll(fd, line)) {
        std::cerr << "send failed\n";
        ::close(fd);
        return 1;
    }
    std::string reply;
    if (!readLine(fd, reply)) {
        std::cerr << "no reply\n";
        ::close(fd);
        return 1;
    }
    ::close(fd);
    std::cout << reply << "\n";
    const auto parsed = x15::parseJson(reply);
    if (!parsed.ok || !parsed.value.isObject()) {
        return 1;
    }
    const x15::Json* ok = parsed.value.find("ok");
    if (ok != nullptr && ok->isBool() && !ok->b) {
        return 1;
    }
    return 0;
}
