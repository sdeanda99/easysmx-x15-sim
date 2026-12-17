#include "x15/simulator.hpp"
#include "x15/socket_server.hpp"
#include "x15/udp_telemetry.hpp"
#include "x15/uinput_pad.hpp"

#include <charconv>
#include <chrono>
#include <cmath>
#include <csignal>
#include <cstring>
#include <iostream>
#include <string>
#include <string_view>
#include <system_error>

namespace {

volatile std::sig_atomic_t g_stop = 0;

void onSignal(int) { g_stop = 1; }

void usage(std::ostream& out) {
    out << "x15-sim " << x15::kVersion << " — EasySMX X15 headless hardware emulator\n"
        << "Usage: x15-sim [options]\n"
        << "  --headless              Run without a UI (default)\n"
        << "  --hz N                  Polling rate, 1..8000 (default 1000)\n"
        << "  --socket PATH           Unix command socket (default " << x15::kDefaultSocket << ")\n"
        << "  --udp-host ADDR         Telemetry IPv4 host (default 127.0.0.1)\n"
        << "  --udp-port N            Telemetry UDP port (default 45822)\n"
        << "  --heartbeat-ms N        Telemetry keepalive when state is idle (default 100)\n"
        << "  --no-uinput             Do not open /dev/uinput\n"
        << "  --drift-lx/-ly/-rx/-ry  Injected stick drift, -1..1 (default 0)\n"
        << "  --drift-lt/-rt          Injected trigger drift, 0..1 (default 0)\n"
        << "  --help                  Show this help\n";
}

bool parseInt(std::string_view text, int& out) {
    const char* begin = text.data();
    const char* end = text.data() + text.size();
    int value = 0;
    const auto parsed = std::from_chars(begin, end, value);
    if (parsed.ec != std::errc() || parsed.ptr != end) {
        return false;
    }
    out = value;
    return true;
}

bool parseDouble(std::string_view text, double& out) {
    const char* begin = text.data();
    const char* end = text.data() + text.size();
    double value = 0;
    const auto parsed = std::from_chars(begin, end, value);
    if (parsed.ec != std::errc() || parsed.ptr != end || !std::isfinite(value)) {
        return false;
    }
    out = value;
    return true;
}

struct Options {
    bool headless = true;
    bool no_uinput = false;
    int hz = x15::kDefaultHz;
    int udp_port = x15::kTelemetryPort;
    int heartbeat_ms = x15::kDefaultHeartbeatMs;
    std::string socket = x15::kDefaultSocket;
    std::string udp_host = x15::kDefaultUdpHost;
    x15::Axes drift{};
};

bool parseArgs(int argc, char** argv, Options& opt, bool& help) {
    for (int i = 1; i < argc; ++i) {
        const std::string_view arg = argv[i];
        auto need = [&](std::string& err) -> std::string_view {
            if (i + 1 >= argc) {
                err = std::string(arg) + " needs a value";
                return {};
            }
            ++i;
            return argv[i];
        };
        std::string err;
        if (arg == "--help" || arg == "-h") {
            help = true;
            return true;
        }
        if (arg == "--headless") {
            opt.headless = true;
            continue;
        }
        if (arg == "--no-uinput") {
            opt.no_uinput = true;
            continue;
        }
        if (arg == "--hz" || arg == "--udp-port" || arg == "--heartbeat-ms") {
            const auto value = need(err);
            if (!err.empty()) {
                std::cerr << err << "\n";
                return false;
            }
            int number = 0;
            if (!parseInt(value, number)) {
                std::cerr << "invalid number for " << arg << "\n";
                return false;
            }
            if (arg == "--hz") {
                opt.hz = number;
            } else if (arg == "--udp-port") {
                opt.udp_port = number;
            } else {
                opt.heartbeat_ms = number;
            }
            continue;
        }
        if (arg == "--socket") {
            const auto value = need(err);
            if (!err.empty() || value.empty()) {
                std::cerr << "--socket needs a path\n";
                return false;
            }
            opt.socket = std::string(value);
            continue;
        }
        if (arg == "--udp-host") {
            const auto value = need(err);
            if (!err.empty() || value.empty()) {
                std::cerr << "--udp-host needs an address\n";
                return false;
            }
            opt.udp_host = std::string(value);
            continue;
        }
        if (arg == "--drift-lx" || arg == "--drift-ly" || arg == "--drift-rx" || arg == "--drift-ry" ||
            arg == "--drift-lt" || arg == "--drift-rt") {
            const auto value = need(err);
            if (!err.empty()) {
                std::cerr << err << "\n";
                return false;
            }
            double number = 0;
            if (!parseDouble(value, number)) {
                std::cerr << "invalid drift for " << arg << "\n";
                return false;
            }
            if (arg == "--drift-lx") opt.drift.lx = number;
            else if (arg == "--drift-ly") opt.drift.ly = number;
            else if (arg == "--drift-rx") opt.drift.rx = number;
            else if (arg == "--drift-ry") opt.drift.ry = number;
            else if (arg == "--drift-lt") opt.drift.lt = number;
            else opt.drift.rt = number;
            continue;
        }
        std::cerr << "unknown argument: " << arg << "\n";
        return false;
    }
    if (opt.hz < 1 || opt.hz > 8000) {
        std::cerr << "--hz must be 1..8000\n";
        return false;
    }
    if (opt.udp_port < 1 || opt.udp_port > 65535) {
        std::cerr << "--udp-port must be 1..65535\n";
        return false;
    }
    if (opt.heartbeat_ms < 1 || opt.heartbeat_ms > 60000) {
        std::cerr << "--heartbeat-ms must be 1..60000\n";
        return false;
    }
    return true;
}

}  // namespace

int main(int argc, char** argv) {
    Options opt;
    bool help = false;
    if (!parseArgs(argc, argv, opt, help)) {
        usage(std::cerr);
        return 2;
    }
    if (help) {
        usage(std::cout);
        return 0;
    }

    x15::Simulator sim;
    sim.setPollingHz(opt.hz);
    sim.setDrift(opt.drift);

    try {
        x15::SocketServer server(opt.socket);
        x15::UdpTelemetry udp(opt.udp_host, static_cast<std::uint16_t>(opt.udp_port));
        x15::UinputPad pad;
        bool allow_uinput = !opt.no_uinput;
        bool uinput_warned = false;

        struct sigaction action{};
        action.sa_handler = onSignal;
        ::sigaction(SIGINT, &action, nullptr);
        ::sigaction(SIGTERM, &action, nullptr);
        std::signal(SIGPIPE, SIG_IGN);

        auto servicePad = [&]() {
            if (pad.active()) {
                int left = 0;
                int right = 0;
                if (pad.poll(left, right)) {
                    sim.setRumble(left, right);
                }
            }
            const bool want = allow_uinput && sim.telemetry().connected;
            if (want && !pad.active()) {
                std::string error;
                if (!pad.open(&error)) {
                    if (!uinput_warned) {
                        std::cerr << "x15-sim: uinput unavailable (" << error
                                  << "); socket and UDP stay up\n";
                        uinput_warned = true;
                    }
                    allow_uinput = false;
                    sim.setUinputActive(false);
                } else {
                    std::cerr << "x15-sim: virtual Xbox 360 pad " << x15::kVid << ":" << x15::kPid
                              << " (" << x15::kEvdevName << ")\n";
                    sim.setUinputActive(true);
                }
            } else if (!want && pad.active()) {
                pad.close();
                sim.setUinputActive(false);
            }
            if (pad.active()) {
                pad.sync(sim.deviceReport());
            }
        };

        servicePad();
        if (!udp.send(sim.publishTelemetry())) {
            std::cerr << "x15-sim: udp send failed\n";
        }
        std::uint64_t generation = sim.generation();

        std::cerr << "x15-sim: headless=" << (opt.headless ? "yes" : "no") << " hz=" << opt.hz
                  << " socket=" << opt.socket << " udp=" << opt.udp_host << ":" << opt.udp_port
                  << " uinput=" << (sim.telemetry().uinput_active ? "on" : "off") << "\n";

        using clock = std::chrono::steady_clock;
        const auto period = std::chrono::nanoseconds(1000000000LL / opt.hz);
        const auto heartbeat = std::chrono::milliseconds(opt.heartbeat_ms);
        auto last = clock::now();
        auto next_heartbeat = last + heartbeat;

        while (g_stop == 0) {
            const auto now = clock::now();
            auto wake = last + period;
            if (next_heartbeat < wake) {
                wake = next_heartbeat;
            }
            if (wake > now) {
                server.pollFor(wake - now, [&](std::string_view line) { return sim.handleLine(line); });
            } else {
                server.pollFor(std::chrono::nanoseconds::zero(),
                               [&](std::string_view line) { return sim.handleLine(line); });
            }
            if (g_stop != 0) {
                break;
            }

            const auto ticked = clock::now();
            const auto elapsed = std::chrono::duration_cast<std::chrono::microseconds>(ticked - last);
            if (elapsed.count() > 0) {
                auto us = elapsed.count();
                if (us > 5000000) {
                    us = 5000000;
                }
                sim.tick(static_cast<std::uint32_t>(us));
                last = ticked;
            }
            servicePad();

            const auto after = clock::now();
            if (sim.generation() != generation || after >= next_heartbeat) {
                udp.send(sim.publishTelemetry());
                generation = sim.generation();
                if (after >= next_heartbeat) {
                    next_heartbeat = after + heartbeat;
                }
            }
        }
        std::cerr << "x15-sim: stopped\n";
        return 0;
    } catch (const std::exception& ex) {
        std::cerr << "x15-sim: " << ex.what() << "\n";
        return 1;
    }
}
