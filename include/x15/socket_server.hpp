#pragma once

#include <chrono>
#include <functional>
#include <string>
#include <string_view>
#include <vector>

namespace x15 {

// Newline-delimited JSON over a Unix stream socket. Replies are one line.
class SocketServer {
public:
    explicit SocketServer(std::string path);
    ~SocketServer();

    SocketServer(const SocketServer&) = delete;
    SocketServer& operator=(const SocketServer&) = delete;

    const std::string& path() const { return path_; }

    // Blocks up to timeout. Each complete line is passed to on_line, whose
    // return value is written back with a trailing newline.
    void pollFor(std::chrono::nanoseconds timeout,
                 const std::function<std::string(std::string_view)>& on_line);

private:
    struct Client {
        int fd = -1;
        std::string in;
        std::string out;
    };

    void setup();
    void cleanup() noexcept;
    void acceptOnce();
    void flush(Client& client);
    void closeClient(std::size_t index);

    std::string path_;
    int listen_fd_ = -1;
    bool owned_ = false;
    std::vector<Client> clients_;
};

}  // namespace x15
