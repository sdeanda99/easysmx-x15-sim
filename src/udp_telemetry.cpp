#include "x15/compat.hpp"
#include "x15/udp_telemetry.hpp"

#include <cerrno>
#include <cstring>
#include <stdexcept>

#include <arpa/inet.h>
#include <netinet/in.h>
#include <sys/socket.h>
#include <unistd.h>

namespace x15 {

UdpTelemetry::UdpTelemetry(std::string host, std::uint16_t port)
    : host_(std::move(host)), port_(port) {
    if (host_ == "localhost") {
        host_ = "127.0.0.1";
    }
    fd_ = X15_SOCKET(AF_INET, SOCK_DGRAM | SOCK_CLOEXEC, 0);
    if (fd_ < 0) {
        throw std::runtime_error(std::string("udp socket: ") + std::strerror(errno));
    }
    sockaddr_in addr{};
    addr.sin_family = AF_INET;
    addr.sin_port = htons(port_);
    if (::inet_pton(AF_INET, host_.c_str(), &addr.sin_addr) != 1) {
        ::close(fd_);
        fd_ = -1;
        throw std::runtime_error("udp host must be an IPv4 address");
    }
    // Connect the datagram socket so send() does not rebuild the destination
    // and a bad host fails at startup instead of on the first packet.
    if (::connect(fd_, reinterpret_cast<sockaddr*>(&addr), sizeof(addr)) < 0) {
        const int err = errno;
        ::close(fd_);
        fd_ = -1;
        throw std::runtime_error(std::string("udp connect: ") + std::strerror(err));
    }
}

UdpTelemetry::~UdpTelemetry() {
    if (fd_ >= 0) {
        ::close(fd_);
        fd_ = -1;
    }
}

bool UdpTelemetry::send(std::string_view datagram) {
    if (fd_ < 0) {
        return false;
    }
    const ssize_t n = ::send(fd_, datagram.data(), datagram.size(), MSG_NOSIGNAL);
    return n >= 0 && static_cast<std::size_t>(n) == datagram.size();
}

}  // namespace x15
