#include "x15/compat.hpp"
#include "harness.hpp"

#include "x15/json.hpp"
#include "x15/simulator.hpp"
#include "x15/socket_server.hpp"
#include "x15/udp_telemetry.hpp"

#include <cerrno>
#include <chrono>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <string>
#include <vector>

#include <arpa/inet.h>
#include <fcntl.h>
#include <netinet/in.h>
#include <signal.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <sys/wait.h>
#include <unistd.h>

namespace {

std::string tempSocket() {
    return "/tmp/easysmx-x15-sim-test-" + std::to_string(::getpid()) + "-" +
           std::to_string(reinterpret_cast<uintptr_t>(&errno)) + ".sock";
}

int udpBind(std::uint16_t& port) {
    const int fd = X15_SOCKET(AF_INET, SOCK_DGRAM | SOCK_CLOEXEC, 0);
    EXPECT(fd >= 0);
    sockaddr_in addr{};
    addr.sin_family = AF_INET;
    addr.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    addr.sin_port = htons(0);
    EXPECT(::bind(fd, reinterpret_cast<sockaddr*>(&addr), sizeof(addr)) == 0);
    socklen_t len = sizeof(addr);
    EXPECT(::getsockname(fd, reinterpret_cast<sockaddr*>(&addr), &len) == 0);
    port = ntohs(addr.sin_port);
    timeval tv{};
    tv.tv_sec = 1;
    ::setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof(tv));
    return fd;
}

bool recvPacket(int fd, std::string& out) {
    char buf[2048];
    const ssize_t n = ::recv(fd, buf, sizeof(buf), 0);
    if (n < 0) {
        return false;
    }
    out.assign(buf, static_cast<std::size_t>(n));
    return true;
}

std::string exeDir() {
    char buf[4096];
    const ssize_t n = ::readlink("/proc/self/exe", buf, sizeof(buf) - 1);
    if (n < 0) {
        return ".";
    }
    buf[n] = '\0';
    const std::string path(buf);
    const auto slash = path.find_last_of('/');
    return slash == std::string::npos ? std::string(".") : path.substr(0, slash);
}

struct Child {
    pid_t pid = -1;
    ~Child() { stop(); }
    void stop() {
        if (pid <= 0) {
            return;
        }
        ::kill(pid, SIGTERM);
        for (int i = 0; i < 50; ++i) {
            int status = 0;
            if (::waitpid(pid, &status, WNOHANG) == pid) {
                pid = -1;
                return;
            }
            ::usleep(20000);
        }
        ::kill(pid, SIGKILL);
        ::waitpid(pid, nullptr, 0);
        pid = -1;
    }
};

}  // namespace

TEST(socket_and_udp_roundtrip_in_process) {
    const std::string path = tempSocket();
    ::unlink(path.c_str());
    std::uint16_t port = 0;
    const int udp_fd = udpBind(port);
    x15::Simulator sim;
    x15::SocketServer server(path);
    x15::UdpTelemetry udp("127.0.0.1", port);

    const int client = X15_SOCKET(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0);
    EXPECT(client >= 0);
    sockaddr_un addr{};
    addr.sun_family = AF_UNIX;
    std::snprintf(addr.sun_path, sizeof(addr.sun_path), "%s", path.c_str());
    EXPECT(::connect(client, reinterpret_cast<sockaddr*>(&addr), sizeof(addr)) == 0);
    const std::string line = "{\"cmd\":\"set\",\"buttons\":{\"a\":1},\"axes\":{\"lx\":0.5}}\n";
    EXPECT(::send(client, line.data(), line.size(), MSG_NOSIGNAL) == static_cast<ssize_t>(line.size()));

    std::string reply;
    for (int i = 0; i < 10 && reply.empty(); ++i) {
        server.pollFor(std::chrono::milliseconds(20),
                       [&](std::string_view text) { return sim.handleLine(text); });
        char buf[2048];
        const ssize_t n = ::recv(client, buf, sizeof(buf), MSG_DONTWAIT);
        if (n > 0) {
            reply.assign(buf, static_cast<std::size_t>(n));
        }
    }
    EXPECT(reply.find("\"ok\":true") != std::string::npos);
    EXPECT(reply.find("\"a\":1") != std::string::npos);
    EXPECT(reply.back() == '\n' || reply.find('\n') != std::string::npos);

    const std::string packet = sim.publishTelemetry();
    EXPECT(udp.send(packet));
    std::string got;
    EXPECT(recvPacket(udp_fd, got));
    EXPECT_EQ(got, packet);
    EXPECT(got.find("\"model\":\"EasySMX-X15\"") != std::string::npos);
    EXPECT(got.find("\"uinput_active\":false") != std::string::npos);

    ::close(client);
    ::close(udp_fd);
}

TEST(daemon_serves_socket_udp_and_ctl) {
    const int before_log = x15test::failures();
    const std::string dir = exeDir();
    const std::string sim_bin = dir + "/x15-sim";
    const std::string ctl_bin = dir + "/x15-ctl";
    EXPECT(::access(sim_bin.c_str(), X_OK) == 0);
    EXPECT(::access(ctl_bin.c_str(), X_OK) == 0);

    std::uint16_t port = 0;
    const int udp_fd = udpBind(port);
    const std::string path = "/tmp/easysmx-x15-sim-daemon-" + std::to_string(::getpid()) + ".sock";
    ::unlink(path.c_str());
    const std::string log_path = "/tmp/easysmx-x15-sim-daemon-" + std::to_string(::getpid()) + ".log";
    const int log_fd = ::open(log_path.c_str(), O_CREAT | O_TRUNC | O_RDWR | O_CLOEXEC, 0644);
    EXPECT(log_fd >= 0);

    Child child;
    child.pid = ::fork();
    EXPECT(child.pid >= 0);
    if (child.pid == 0) {
        ::dup2(log_fd, STDOUT_FILENO);
        ::dup2(log_fd, STDERR_FILENO);
        if (log_fd > 2) {
            ::close(log_fd);
        }
        const std::string port_text = std::to_string(port);
        execl(sim_bin.c_str(), sim_bin.c_str(), "--headless", "--no-uinput", "--hz", "1000",
              "--heartbeat-ms", "200", "--socket", path.c_str(), "--udp-host", "127.0.0.1",
              "--udp-port", port_text.c_str(), static_cast<char*>(nullptr));
        _exit(127);
    }
    if (log_fd >= 0) {
        ::close(log_fd);
    }

    bool up = false;
    for (int i = 0; i < 100; ++i) {
        if (::access(path.c_str(), F_OK) == 0) {
            up = true;
            break;
        }
        ::usleep(20000);
    }
    EXPECT(up);

    const int client = X15_SOCKET(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0);
    sockaddr_un addr{};
    addr.sun_family = AF_UNIX;
    std::snprintf(addr.sun_path, sizeof(addr.sun_path), "%s", path.c_str());
    const int connected = ::connect(client, reinterpret_cast<sockaddr*>(&addr), sizeof(addr));
    EXPECT(connected == 0);
    const char* state = "{\"cmd\":\"state\"}\n";
    EXPECT(::send(client, state, std::strlen(state), MSG_NOSIGNAL) > 0);
    char buf[4096];
    const ssize_t n = ::recv(client, buf, sizeof(buf), 0);
    EXPECT(n > 0);
    const std::string state_reply(buf, static_cast<std::size_t>(n > 0 ? n : 0));
    EXPECT(state_reply.find("\"ok\":true") != std::string::npos);
    EXPECT(state_reply.find("\"model\":\"EasySMX-X15\"") != std::string::npos);
    EXPECT(state_reply.find("\"uinput_active\":false") != std::string::npos);

    std::string first;
    EXPECT(recvPacket(udp_fd, first));
    EXPECT(first.find("\"model\":\"EasySMX-X15\"") != std::string::npos);
    EXPECT(first.find("\"hz\":1000") != std::string::npos);

    const char* set = "{\"cmd\":\"set\",\"buttons\":{\"a\":1}}\n";
    EXPECT(::send(client, set, std::strlen(set), MSG_NOSIGNAL) > 0);
    const ssize_t n2 = ::recv(client, buf, sizeof(buf), 0);
    EXPECT(n2 > 0);

    bool saw = false;
    for (int i = 0; i < 20 && !saw; ++i) {
        std::string packet;
        if (!recvPacket(udp_fd, packet)) {
            continue;
        }
        if (packet.find("\"a\":1") != std::string::npos) {
            saw = true;
        }
    }
    EXPECT(saw);

    int ctl_pipe[2];
    EXPECT(::pipe(ctl_pipe) == 0);
    const pid_t ctl = ::fork();
    EXPECT(ctl >= 0);
    if (ctl == 0) {
        ::dup2(ctl_pipe[1], STDOUT_FILENO);
        ::close(ctl_pipe[0]);
        ::close(ctl_pipe[1]);
        execl(ctl_bin.c_str(), ctl_bin.c_str(), "--socket", path.c_str(), "mode", "bluetooth",
              static_cast<char*>(nullptr));
        _exit(127);
    }
    ::close(ctl_pipe[1]);
    std::string ctl_out;
    char chunk[1024];
    ssize_t got = 0;
    while ((got = ::read(ctl_pipe[0], chunk, sizeof(chunk))) > 0) {
        ctl_out.append(chunk, static_cast<std::size_t>(got));
    }
    ::close(ctl_pipe[0]);
    int ctl_status = 1;
    ::waitpid(ctl, &ctl_status, 0);
    EXPECT(WIFEXITED(ctl_status) && WEXITSTATUS(ctl_status) == 0);
    EXPECT(ctl_out.find("\"mode\":\"bluetooth\"") != std::string::npos);

    ::close(client);
    child.stop();
    ::close(udp_fd);
    ::unlink(path.c_str());

    if (x15test::failures() != before_log) {
        std::ifstream log(log_path);
        std::cerr << "daemon log:\n" << log.rdbuf() << "\n";
    }
    ::unlink(log_path.c_str());
}

TEST(udev_script_is_valid_bash) {
    const std::string script = std::string(X15_SOURCE_DIR) + "/scripts/install-uinput-rule.sh";
    EXPECT(::access(script.c_str(), R_OK) == 0);
    const std::string command = "bash -n " + script;
    EXPECT_EQ(::system(command.c_str()), 0);
}
