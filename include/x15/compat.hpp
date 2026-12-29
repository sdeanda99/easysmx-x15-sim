#pragma once
// macOS has no SOCK_CLOEXEC, SOCK_NONBLOCK or accept4; apply them with fcntl.
#include <fcntl.h>
#include <sys/socket.h>

#ifndef SOCK_CLOEXEC
namespace x15::compat {
constexpr int kCloexec = 0x10000000;
constexpr int kNonblock = 0x20000000;

inline int applyFlags(int fd, int flags) {
    if (fd < 0) return fd;
    if (flags & kCloexec) ::fcntl(fd, F_SETFD, FD_CLOEXEC);
    if (flags & kNonblock) ::fcntl(fd, F_SETFL, ::fcntl(fd, F_GETFL, 0) | O_NONBLOCK);
    return fd;
}
inline int socket(int domain, int type, int protocol) {
    const int flags = type & (kCloexec | kNonblock);
    return applyFlags(::socket(domain, type & ~(kCloexec | kNonblock), protocol), flags);
}
inline int accept4(int fd, sockaddr* addr, socklen_t* len, int flags) {
    return applyFlags(::accept(fd, addr, len), flags);
}
}  // namespace x15::compat
#define SOCK_CLOEXEC x15::compat::kCloexec
#define SOCK_NONBLOCK x15::compat::kNonblock
#define X15_SOCKET x15::compat::socket
#define X15_ACCEPT4 x15::compat::accept4
#else
#define X15_SOCKET ::socket
#define X15_ACCEPT4 ::accept4
#endif
