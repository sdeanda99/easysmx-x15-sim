#pragma once

#include <cstdint>
#include <string>
#include <string_view>

namespace x15 {

class UdpTelemetry {
public:
    UdpTelemetry(std::string host, std::uint16_t port);
    ~UdpTelemetry();

    UdpTelemetry(const UdpTelemetry&) = delete;
    UdpTelemetry& operator=(const UdpTelemetry&) = delete;

    bool send(std::string_view datagram);
    std::uint16_t port() const { return port_; }
    const std::string& host() const { return host_; }

private:
    std::string host_;
    std::uint16_t port_ = 0;
    int fd_ = -1;
};

}  // namespace x15
