#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif

#include "x15/compat.hpp"
#include "x15/socket_server.hpp"

#include <cerrno>
#include <cstdio>
#include <cstring>
#include <stdexcept>
#include <utility>

#include <fcntl.h>
#include <poll.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/un.h>
#include <unistd.h>

namespace x15 {
namespace {

constexpr std::size_t kMaxLine = 65536;
constexpr std::size_t kMaxClients = 32;

void setCloexec(int fd) {
    const int flags = ::fcntl(fd, F_GETFD);
    if (flags >= 0) {
        ::fcntl(fd, F_SETFD, flags | FD_CLOEXEC);
    }
}

}  // namespace

SocketServer::SocketServer(std::string path) : path_(std::move(path)) {
    try {
        setup();
    } catch (...) {
        cleanup();
        throw;
    }
}

SocketServer::~SocketServer() { cleanup(); }

void SocketServer::setup() {
    if (path_.empty() || path_.size() >= sizeof(sockaddr_un::sun_path)) {
        throw std::runtime_error("socket path is invalid");
    }

    sockaddr_un addr{};
    addr.sun_family = AF_UNIX;
    std::snprintf(addr.sun_path, sizeof(addr.sun_path), "%s", path_.c_str());

    const int probe = X15_SOCKET(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0);
    if (probe >= 0) {
        const int rc = ::connect(probe, reinterpret_cast<sockaddr*>(&addr), sizeof(addr));
        ::close(probe);
        if (rc == 0) {
            throw std::runtime_error("socket in use: " + path_);
        }
    }
    ::unlink(path_.c_str());

    listen_fd_ = X15_SOCKET(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC | SOCK_NONBLOCK, 0);
    if (listen_fd_ < 0) {
        throw std::runtime_error(std::string("socket: ") + std::strerror(errno));
    }
    if (::bind(listen_fd_, reinterpret_cast<sockaddr*>(&addr), sizeof(addr)) < 0) {
        throw std::runtime_error(std::string("bind: ") + std::strerror(errno));
    }
    owned_ = true;
    if (::chmod(path_.c_str(), 0666) < 0) {
        throw std::runtime_error(std::string("chmod: ") + std::strerror(errno));
    }
    if (::listen(listen_fd_, 16) < 0) {
        throw std::runtime_error(std::string("listen: ") + std::strerror(errno));
    }
}

void SocketServer::cleanup() noexcept {
    for (Client& client : clients_) {
        if (client.fd >= 0) {
            ::close(client.fd);
            client.fd = -1;
        }
    }
    clients_.clear();
    if (listen_fd_ >= 0) {
        ::close(listen_fd_);
        listen_fd_ = -1;
    }
    if (owned_) {
        ::unlink(path_.c_str());
        owned_ = false;
    }
}

void SocketServer::pollFor(std::chrono::nanoseconds timeout,
                           const std::function<std::string(std::string_view)>& on_line) {
    if (timeout < std::chrono::nanoseconds::zero()) {
        timeout = std::chrono::nanoseconds::zero();
    }

    std::vector<pollfd> pfds;
    pfds.reserve(clients_.size() + 1);
    pfds.push_back(pollfd{listen_fd_, POLLIN, 0});
    for (const Client& client : clients_) {
        short events = POLLIN;
        if (!client.out.empty()) {
            events = static_cast<short>(events | POLLOUT);
        }
        pfds.push_back(pollfd{client.fd, events, 0});
    }

#ifdef __linux__
    timespec ts{};
    const auto ns = timeout.count();
    ts.tv_sec = static_cast<time_t>(ns / 1000000000LL);
    ts.tv_nsec = static_cast<long>(ns % 1000000000LL);

    const int rc = ::ppoll(pfds.data(), static_cast<nfds_t>(pfds.size()), &ts, nullptr);
#else
    // No ppoll: round up to whole milliseconds.
    const int ms = static_cast<int>((timeout.count() + 999999) / 1000000);
    const int rc = ::poll(pfds.data(), static_cast<nfds_t>(pfds.size()), ms);
#endif
    if (rc <= 0) {
        return;
    }

    if ((pfds[0].revents & POLLIN) != 0) {
        acceptOnce();
    }

    // pfds[i + 1] matches clients_[i] only for clients that existed before accept.
    // New clients are appended and drained below so a command queued before
    // accept is answered in this wake.
    std::vector<char> dead(clients_.size(), 0);
    const std::size_t polled = pfds.size() > 0 ? pfds.size() - 1 : 0;
    for (std::size_t i = 0; i < clients_.size(); ++i) {
        const bool known = i < polled;
        short rev = 0;
        if (known) {
            rev = pfds[i + 1].revents;
        }
        if (known && (rev & (POLLERR | POLLHUP | POLLNVAL)) != 0 && (rev & POLLIN) == 0) {
            dead[i] = 1;
            continue;
        }
        // Always try a non-blocking read: newly accepted sockets were not in pfds.
        if (!known || (rev & POLLIN) != 0) {
            char buf[4096];
            const ssize_t n = ::read(clients_[i].fd, buf, sizeof(buf));
            if (n > 0) {
                clients_[i].in.append(buf, static_cast<std::size_t>(n));
                if (clients_[i].in.size() > kMaxLine) {
                    dead[i] = 1;
                    continue;
                }
            } else if (n == 0 || (errno != EAGAIN && errno != EWOULDBLOCK && errno != EINTR)) {
                dead[i] = 1;
                continue;
            }
        }
        for (;;) {
            const auto pos = clients_[i].in.find('\n');
            if (pos == std::string::npos) {
                break;
            }
            std::string line = clients_[i].in.substr(0, pos);
            clients_[i].in.erase(0, pos + 1);
            if (!line.empty() && line.back() == '\r') {
                line.pop_back();
            }
            clients_[i].out += on_line(line);
            clients_[i].out.push_back('\n');
        }
        if (!clients_[i].out.empty()) {
            flush(clients_[i]);
        }
    }
    for (std::size_t i = dead.size(); i-- > 0;) {
        if (dead[i]) {
            closeClient(i);
        }
    }
}

void SocketServer::acceptOnce() {
    while (clients_.size() < kMaxClients) {
        const int fd = X15_ACCEPT4(listen_fd_, nullptr, nullptr, SOCK_NONBLOCK | SOCK_CLOEXEC);
        if (fd < 0) {
            return;
        }
        setCloexec(fd);
        clients_.push_back(Client{fd, {}, {}});
    }
}

void SocketServer::flush(Client& client) {
    while (!client.out.empty()) {
        const ssize_t n = ::send(client.fd, client.out.data(), client.out.size(), MSG_NOSIGNAL);
        if (n > 0) {
            client.out.erase(0, static_cast<std::size_t>(n));
            continue;
        }
        if (n < 0 && (errno == EAGAIN || errno == EWOULDBLOCK || errno == EINTR)) {
            return;
        }
        client.out.clear();
        return;
    }
}

void SocketServer::closeClient(std::size_t index) {
    if (index >= clients_.size()) {
        return;
    }
    if (clients_[index].fd >= 0) {
        ::close(clients_[index].fd);
    }
    clients_.erase(clients_.begin() + static_cast<std::ptrdiff_t>(index));
}

}  // namespace x15
