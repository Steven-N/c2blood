/* SPDX-License-Identifier: MIT */
#include <arpa/inet.h>
#include <errno.h>
#include <fcntl.h>
#include <netdb.h>
#include <netinet/in.h>
#include <poll.h>
#include <stddef.h>
#include <stdint.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/select.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/time.h>
#include <sys/un.h>
#include <unistd.h>

/* Verify ILP32 wasm32 ABI struct sizes & offsets match runtime/os_net.blood exactly. */
_Static_assert(sizeof(struct sockaddr) == 16, "sockaddr size");
_Static_assert(offsetof(struct sockaddr, sa_family) == 0, "sockaddr.sa_family");
_Static_assert(sizeof(struct sockaddr_in) == 16, "sockaddr_in size");
_Static_assert(offsetof(struct sockaddr_in, sin_family) == 0, "sin_family");
_Static_assert(offsetof(struct sockaddr_in, sin_port) == 2, "sin_port");
_Static_assert(offsetof(struct sockaddr_in, sin_addr) == 4, "sin_addr");
_Static_assert(sizeof(struct sockaddr_in6) == 28, "sockaddr_in6 size");
_Static_assert(offsetof(struct sockaddr_in6, sin6_family) == 0, "sin6_family");
_Static_assert(offsetof(struct sockaddr_in6, sin6_port) == 2, "sin6_port");
_Static_assert(offsetof(struct sockaddr_in6, sin6_flowinfo) == 4, "sin6_flowinfo");
_Static_assert(offsetof(struct sockaddr_in6, sin6_addr) == 8, "sin6_addr");
_Static_assert(offsetof(struct sockaddr_in6, sin6_scope_id) == 24, "sin6_scope_id");
_Static_assert(sizeof(struct sockaddr_un) == 110, "sockaddr_un size");
_Static_assert(offsetof(struct sockaddr_un, sun_family) == 0, "sun_family");
_Static_assert(offsetof(struct sockaddr_un, sun_path) == 2, "sun_path");
_Static_assert(sizeof(struct sockaddr_storage) == 128, "sockaddr_storage size");
_Static_assert(sizeof(struct addrinfo) == 32, "addrinfo size");
_Static_assert(offsetof(struct addrinfo, ai_flags) == 0, "ai_flags");
_Static_assert(offsetof(struct addrinfo, ai_family) == 4, "ai_family");
_Static_assert(offsetof(struct addrinfo, ai_socktype) == 8, "ai_socktype");
_Static_assert(offsetof(struct addrinfo, ai_protocol) == 12, "ai_protocol");
_Static_assert(offsetof(struct addrinfo, ai_addrlen) == 16, "ai_addrlen");
_Static_assert(offsetof(struct addrinfo, ai_canonname) == 20, "ai_canonname");
_Static_assert(offsetof(struct addrinfo, ai_addr) == 24, "ai_addr");
_Static_assert(offsetof(struct addrinfo, ai_next) == 28, "ai_next");
_Static_assert(sizeof(struct pollfd) == 8, "pollfd size");
_Static_assert(offsetof(struct pollfd, fd) == 0, "pollfd.fd");
_Static_assert(offsetof(struct pollfd, events) == 4, "pollfd.events");
_Static_assert(offsetof(struct pollfd, revents) == 6, "pollfd.revents");
_Static_assert(sizeof(struct linger) == 8, "linger size");
_Static_assert(sizeof(struct iovec) == 8, "iovec size");
_Static_assert(sizeof(struct msghdr) == 28, "msghdr size");
_Static_assert(sizeof(fd_set) == 128, "fd_set size");
_Static_assert(sizeof(struct timeval) == 16, "timeval size");
_Static_assert(offsetof(struct timeval, tv_sec) == 0, "tv_sec");
_Static_assert(offsetof(struct timeval, tv_usec) == 8, "tv_usec");
_Static_assert(sizeof(struct stat) == 96, "stat size");

int check_addr_helpers(void) {
    if (htons(0x1234) != 0x3412) return -1;
    if (ntohs(0x3412) != 0x1234) return -2;
    if (htonl(0x12345678U) != 0x78563412U) return -3;
    if (ntohl(0x78563412U) != 0x12345678U) return -4;

    struct in_addr v4;
    if (inet_pton(AF_INET, "127.0.0.1", &v4) != 1) return -5;
    if (v4.s_addr != htonl(INADDR_LOOPBACK)) return -6;

    char buf4[INET_ADDRSTRLEN];
    if (inet_ntop(AF_INET, &v4, buf4, sizeof(buf4)) != buf4) return -7;
    if (strcmp(buf4, "127.0.0.1") != 0) return -8;

    /* Too-small buffer -> NULL + ENOSPC */
    errno = 0;
    if (inet_ntop(AF_INET, &v4, buf4, 4) != NULL || errno != ENOSPC) return -9;

    /* Invalid text -> 0 */
    if (inet_pton(AF_INET, "999.1.2.3", &v4) != 0) return -10;

    /* Unsupported family -> -1 + EAFNOSUPPORT */
    errno = 0;
    if (inet_pton(999, "127.0.0.1", &v4) != -1 || errno != EAFNOSUPPORT) return -11;

    /* IPv6 round-trip */
    struct in6_addr v6;
    if (inet_pton(AF_INET6, "2001:db8::1", &v6) != 1) return -12;
    char buf6[INET6_ADDRSTRLEN];
    if (inet_ntop(AF_INET6, &v6, buf6, sizeof(buf6)) != buf6) return -13;
    if (strcmp(buf6, "2001:db8::1") != 0) return -14;

    /* inet_addr / inet_aton / inet_ntoa */
    if (inet_addr("10.20.30.40") != htonl(0x0a141e28U)) return -15;
    if (inet_addr("not-an-ip") != INADDR_NONE) return -16;
    struct in_addr a2;
    if (inet_aton("192.168.1.5", &a2) != 1) return -17;
    if (strcmp(inet_ntoa(a2), "192.168.1.5") != 0) return -18;

    /* getnameinfo numeric */
    struct sockaddr_in sin;
    memset(&sin, 0, sizeof(sin));
    sin.sin_family = AF_INET;
    sin.sin_port = htons(8080);
    sin.sin_addr = v4;
    char nhost[64];
    char nserv[16];
    if (getnameinfo((const struct sockaddr *)&sin, sizeof(sin),
                    nhost, sizeof(nhost), nserv, sizeof(nserv),
                    NI_NUMERICHOST | NI_NUMERICSERV) != 0) return -19;
    if (strcmp(nhost, "127.0.0.1") != 0 || strcmp(nserv, "8080") != 0) return -20;

    return 0;
}

int check_fail_closed(void) {
    /* Raw sockets must fail closed with EPROTONOSUPPORT */
    errno = 0;
    if (socket(AF_INET, SOCK_RAW, 0) != -1 || errno != EPROTONOSUPPORT) return -1;

    /* Unknown address family -> EAFNOSUPPORT */
    errno = 0;
    if (socket(999, SOCK_STREAM, 0) != -1 || errno != EAFNOSUPPORT) return -2;

    /* AF_UNIX datagram unsupported -> EPROTOTYPE */
    errno = 0;
    if (socket(AF_UNIX, SOCK_DGRAM, 0) != -1 || errno != EPROTOTYPE) return -3;

    /* Invalid fd -> EBADF */
    errno = 0;
    char b = 0;
    if (send(55, &b, 1, 0) != -1 || errno != EBADF) return -4;

    /* Non-socket fd (stdout=1) -> ENOTSOCK */
    errno = 0;
    if (send(1, &b, 1, 0) != -1 || errno != ENOTSOCK) return -5;

    /* Multicast setsockopt -> ENOPROTOOPT */
    int s = socket(AF_INET, SOCK_DGRAM, 0);
    if (s < 0) return -6;
    struct ip_mreq mreq;
    memset(&mreq, 0, sizeof(mreq));
    errno = 0;
    if (setsockopt(s, IPPROTO_IP, IP_ADD_MEMBERSHIP, &mreq, sizeof(mreq)) != -1 || errno != ENOPROTOOPT) {
        close(s);
        return -7;
    }
    close(s);

    /* poll on invalid fd -> POLLNVAL */
    struct pollfd pfd;
    pfd.fd = 55;
    pfd.events = POLLIN;
    pfd.revents = 0;
    if (poll(&pfd, 1, 0) != 1 || pfd.revents != POLLNVAL) return -8;

    return 0;
}

int check_tcp_loopback(void) {
    int srv = socket(AF_INET, SOCK_STREAM, 0);
    if (srv < 0) return -1;

    int one = 1;
    if (setsockopt(srv, SOL_SOCKET, SO_REUSEADDR, &one, sizeof(one)) != 0) { close(srv); return -2; }

    struct sockaddr_in bind_addr;
    memset(&bind_addr, 0, sizeof(bind_addr));
    bind_addr.sin_family = AF_INET;
    bind_addr.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    bind_addr.sin_port = htons(0);
    if (bind(srv, (const struct sockaddr *)&bind_addr, sizeof(bind_addr)) != 0) { close(srv); return -3; }
    if (listen(srv, 8) != 0) { close(srv); return -4; }

    struct sockaddr_in actual;
    socklen_t alen = sizeof(actual);
    if (getsockname(srv, (struct sockaddr *)&actual, &alen) != 0) { close(srv); return -5; }
    if (alen != sizeof(actual) || actual.sin_family != AF_INET || ntohs(actual.sin_port) == 0) {
        close(srv);
        return -6;
    }

    int cli = socket(AF_INET, SOCK_STREAM, 0);
    if (cli < 0) { close(srv); return -7; }
    if (connect(cli, (const struct sockaddr *)&actual, sizeof(actual)) != 0) {
        close(cli);
        close(srv);
        return -8;
    }

    struct sockaddr_in peer;
    socklen_t plen = sizeof(peer);
    if (getpeername(cli, (struct sockaddr *)&peer, &plen) != 0) { close(cli); close(srv); return -9; }
    if (peer.sin_port != actual.sin_port || peer.sin_addr.s_addr != htonl(INADDR_LOOPBACK)) {
        close(cli);
        close(srv);
        return -10;
    }

    int acc = accept(srv, NULL, NULL);
    if (acc < 0) { close(cli); close(srv); return -11; }

    /* send / recv + write / read + sendmsg / recvmsg */
    const char *msg1 = "hello-tcp";
    if (send(cli, msg1, 9, 0) != 9) { close(acc); close(cli); close(srv); return -12; }
    char rbuf[32];
    ssize_t n = recv(acc, rbuf, sizeof(rbuf), 0);
    if (n != 9 || memcmp(rbuf, msg1, 9) != 0) { close(acc); close(cli); close(srv); return -13; }

    /* Scatter/gather sendmsg -> read */
    struct iovec iov[2];
    iov[0].iov_base = (void *)"ping:";
    iov[0].iov_len = 5;
    iov[1].iov_base = (void *)"pong";
    iov[1].iov_len = 4;
    struct msghdr mh;
    memset(&mh, 0, sizeof(mh));
    mh.msg_iov = iov;
    mh.msg_iovlen = 2;
    if (sendmsg(acc, &mh, 0) != 9) { close(acc); close(cli); close(srv); return -14; }
    n = read(cli, rbuf, sizeof(rbuf));
    if (n != 9 || memcmp(rbuf, "ping:pong", 9) != 0) { close(acc); close(cli); close(srv); return -15; }

    /* fstat reports S_ISSOCK */
    struct stat st;
    if (fstat(cli, &st) != 0 || !S_ISSOCK(st.st_mode)) { close(acc); close(cli); close(srv); return -16; }

    /* shutdown(SHUT_WR) delivers EOF to peer */
    if (shutdown(cli, SHUT_WR) != 0) { close(acc); close(cli); close(srv); return -17; }
    n = recv(acc, rbuf, sizeof(rbuf), 0);
    if (n != 0) { close(acc); close(cli); close(srv); return -18; }

    close(acc);
    close(cli);
    close(srv);
    return 0;
}

int check_tcp_nonblocking_connect(void) {
    /* Part 1: non-blocking connect to live loopback listener */
    int srv = socket(AF_INET, SOCK_STREAM, 0);
    if (srv < 0) return -1;
    int one = 1;
    setsockopt(srv, SOL_SOCKET, SO_REUSEADDR, &one, sizeof(one));
    struct sockaddr_in bind_addr;
    memset(&bind_addr, 0, sizeof(bind_addr));
    bind_addr.sin_family = AF_INET;
    bind_addr.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    bind_addr.sin_port = htons(0);
    if (bind(srv, (const struct sockaddr *)&bind_addr, sizeof(bind_addr)) != 0) { close(srv); return -2; }
    if (listen(srv, 4) != 0) { close(srv); return -3; }

    struct sockaddr_in actual;
    socklen_t alen = sizeof(actual);
    if (getsockname(srv, (struct sockaddr *)&actual, &alen) != 0) { close(srv); return -4; }

    int cli = socket(AF_INET, SOCK_STREAM | SOCK_NONBLOCK, 0);
    if (cli < 0) { close(srv); return -5; }

    errno = 0;
    int rc = connect(cli, (const struct sockaddr *)&actual, sizeof(actual));
    if (rc < 0) {
        if (errno != EINPROGRESS) { close(cli); close(srv); return -6; }
        struct pollfd pfd;
        pfd.fd = cli;
        pfd.events = POLLOUT;
        pfd.revents = 0;
        int pr = poll(&pfd, 1, 2000);
        if (pr != 1 || (pfd.revents & POLLOUT) == 0) { close(cli); close(srv); return -7; }
    }
    int so_err = -1;
    socklen_t elen = sizeof(so_err);
    if (getsockopt(cli, SOL_SOCKET, SO_ERROR, &so_err, &elen) != 0 || so_err != 0) {
        close(cli);
        close(srv);
        return -8;
    }

    int acc = accept(srv, NULL, NULL);
    if (acc < 0) { close(cli); close(srv); return -9; }
    if (write(cli, "ok", 2) != 2) { close(acc); close(cli); close(srv); return -10; }
    char buf[8];
    if (read(acc, buf, sizeof(buf)) != 2 || buf[0] != 'o' || buf[1] != 'k') {
        close(acc);
        close(cli);
        close(srv);
        return -11;
    }
    close(acc);
    close(cli);
    close(srv);

    /* Part 2: non-blocking connect to closed port -> ECONNREFUSED via SO_ERROR (and cleared on 2nd read) */
    int tmp = socket(AF_INET, SOCK_STREAM, 0);
    if (tmp < 0) return -12;
    setsockopt(tmp, SOL_SOCKET, SO_REUSEADDR, &one, sizeof(one));
    if (bind(tmp, (const struct sockaddr *)&bind_addr, sizeof(bind_addr)) != 0) { close(tmp); return -13; }
    if (listen(tmp, 1) != 0) { close(tmp); return -14; }
    struct sockaddr_in closed_addr;
    socklen_t clen = sizeof(closed_addr);
    if (getsockname(tmp, (struct sockaddr *)&closed_addr, &clen) != 0) { close(tmp); return -15; }
    close(tmp);

    int bad = socket(AF_INET, SOCK_STREAM | SOCK_NONBLOCK, 0);
    if (bad < 0) return -16;
    errno = 0;
    rc = connect(bad, (const struct sockaddr *)&closed_addr, sizeof(closed_addr));
    int observed = 0;
    if (rc == 0) {
        close(bad);
        return -17;
    }
    if (errno == EINPROGRESS) {
        struct pollfd pfd;
        pfd.fd = bad;
        pfd.events = POLLOUT;
        pfd.revents = 0;
        int pr = poll(&pfd, 1, 2000);
        if (pr != 1 || (pfd.revents & (POLLOUT | POLLERR)) == 0) { close(bad); return -18; }
        elen = sizeof(observed);
        if (getsockopt(bad, SOL_SOCKET, SO_ERROR, &observed, &elen) != 0) { close(bad); return -19; }
        /* SO_ERROR must clear on read */
        int second = -1;
        elen = sizeof(second);
        if (getsockopt(bad, SOL_SOCKET, SO_ERROR, &second, &elen) != 0 || second != 0) {
            close(bad);
            return -20;
        }
    } else {
        observed = errno;
    }
    close(bad);
    if (observed != ECONNREFUSED) return -21;

    return 0;
}

int check_udp_loopback(void) {
    int s1 = socket(AF_INET, SOCK_DGRAM, 0);
    int s2 = socket(AF_INET, SOCK_DGRAM, 0);
    if (s1 < 0 || s2 < 0) return -1;

    struct sockaddr_in a1;
    memset(&a1, 0, sizeof(a1));
    a1.sin_family = AF_INET;
    a1.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    a1.sin_port = htons(0);
    if (bind(s1, (const struct sockaddr *)&a1, sizeof(a1)) != 0) { close(s1); close(s2); return -2; }

    socklen_t len1 = sizeof(a1);
    if (getsockname(s1, (struct sockaddr *)&a1, &len1) != 0 || ntohs(a1.sin_port) == 0) {
        close(s1);
        close(s2);
        return -3;
    }

    struct sockaddr_in a2 = a1;
    a2.sin_port = htons(0);
    if (bind(s2, (const struct sockaddr *)&a2, sizeof(a2)) != 0) { close(s1); close(s2); return -4; }
    socklen_t len2 = sizeof(a2);
    if (getsockname(s2, (struct sockaddr *)&a2, &len2) != 0 || ntohs(a2.sin_port) == 0) {
        close(s1);
        close(s2);
        return -5;
    }

    const char *dgram = "udp-hello";
    if (sendto(s2, dgram, 9, 0, (const struct sockaddr *)&a1, sizeof(a1)) != 9) {
        close(s1);
        close(s2);
        return -6;
    }
    char rbuf[32];
    struct sockaddr_in from;
    socklen_t flen = sizeof(from);
    ssize_t got = recvfrom(s1, rbuf, sizeof(rbuf), 0, (struct sockaddr *)&from, &flen);
    if (got != 9 || memcmp(rbuf, dgram, 9) != 0) { close(s1); close(s2); return -7; }
    if (from.sin_family != AF_INET || from.sin_port != a2.sin_port) { close(s1); close(s2); return -8; }

    /* Connected UDP send/recv */
    if (connect(s1, (const struct sockaddr *)&a2, sizeof(a2)) != 0) { close(s1); close(s2); return -9; }
    if (send(s1, "reply", 5, 0) != 5) { close(s1); close(s2); return -10; }
    got = recv(s2, rbuf, sizeof(rbuf), 0);
    if (got != 5 || memcmp(rbuf, "reply", 5) != 0) { close(s1); close(s2); return -11; }

    close(s1);
    close(s2);
    return 0;
}

int check_dns_lookup(const char *host) {
    /* 1. Numeric host + service name ("http" -> 80) */
    struct addrinfo hints;
    memset(&hints, 0, sizeof(hints));
    hints.ai_family = AF_INET;
    hints.ai_socktype = SOCK_STREAM;
    hints.ai_flags = AI_NUMERICHOST;

    struct addrinfo *res = NULL;
    if (getaddrinfo("127.0.0.1", "http", &hints, &res) != 0 || res == NULL) return -1;
    if (res->ai_family != AF_INET || res->ai_socktype != SOCK_STREAM || res->ai_protocol != IPPROTO_TCP) {
        freeaddrinfo(res);
        return -2;
    }
    struct sockaddr_in *sin = (struct sockaddr_in *)res->ai_addr;
    if (ntohs(sin->sin_port) != 80 || sin->sin_addr.s_addr != htonl(INADDR_LOOPBACK)) {
        freeaddrinfo(res);
        return -3;
    }
    freeaddrinfo(res);

    /* 2. AI_NUMERICHOST rejects non-numeric hostname */
    if (getaddrinfo("example.test", "443", &hints, &res) != EAI_NONAME) return -4;

    /* 3. AI_PASSIVE with NULL node -> 0.0.0.0 */
    memset(&hints, 0, sizeof(hints));
    hints.ai_family = AF_INET;
    hints.ai_socktype = SOCK_STREAM;
    hints.ai_flags = AI_PASSIVE | AI_NUMERICSERV;
    if (getaddrinfo(NULL, "6379", &hints, &res) != 0 || res == NULL) return -5;
    sin = (struct sockaddr_in *)res->ai_addr;
    if (sin->sin_addr.s_addr != htonl(INADDR_ANY) || ntohs(sin->sin_port) != 6379) {
        freeaddrinfo(res);
        return -6;
    }
    freeaddrinfo(res);

    /* 4. Hostname resolution via std.sys.Dns + service name ("redis" -> 6379) */
    memset(&hints, 0, sizeof(hints));
    hints.ai_family = AF_INET;
    hints.ai_socktype = SOCK_STREAM;
    hints.ai_flags = AI_CANONNAME;
    if (getaddrinfo(host, "redis", &hints, &res) != 0 || res == NULL) return -7;
    sin = (struct sockaddr_in *)res->ai_addr;
    if (ntohs(sin->sin_port) != 6379 || res->ai_canonname == NULL || strcmp(res->ai_canonname, host) != 0) {
        freeaddrinfo(res);
        return -8;
    }
    freeaddrinfo(res);

    /* 5. gai_strerror returns non-empty strings */
    const char *msg = gai_strerror(EAI_NONAME);
    if (msg == NULL || msg[0] == '\0') return -9;

    return 0;
}

int check_select_and_poll(void) {
    int srv = socket(AF_INET, SOCK_STREAM, 0);
    if (srv < 0) return -1;
    int one = 1;
    setsockopt(srv, SOL_SOCKET, SO_REUSEADDR, &one, sizeof(one));
    struct sockaddr_in a;
    memset(&a, 0, sizeof(a));
    a.sin_family = AF_INET;
    a.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    a.sin_port = htons(0);
    if (bind(srv, (const struct sockaddr *)&a, sizeof(a)) != 0 || listen(srv, 4) != 0) { close(srv); return -2; }
    socklen_t alen = sizeof(a);
    getsockname(srv, (struct sockaddr *)&a, &alen);

    int cli = socket(AF_INET, SOCK_STREAM, 0);
    if (cli < 0 || connect(cli, (const struct sockaddr *)&a, sizeof(a)) != 0) {
        if (cli >= 0) close(cli);
        close(srv);
        return -3;
    }
    int acc = accept(srv, NULL, NULL);
    if (acc < 0) { close(cli); close(srv); return -4; }

    /* Before sending, acc should NOT be readable (0 timeout) */
    fd_set rfds;
    FD_ZERO(&rfds);
    FD_SET(acc, &rfds);
    struct timeval tv;
    tv.tv_sec = 0;
    tv.tv_usec = 0;
    int sr = select(acc + 1, &rfds, NULL, NULL, &tv);
    if (sr != 0 || FD_ISSET(acc, &rfds)) { close(acc); close(cli); close(srv); return -5; }

    /* Send data -> wait for acc readable, then verify select reports both acc readable AND cli writable */
    if (send(cli, "abc", 3, 0) != 3) { close(acc); close(cli); close(srv); return -6; }
    FD_ZERO(&rfds);
    FD_SET(acc, &rfds);
    tv.tv_sec = 1;
    tv.tv_usec = 0;
    if (select(acc + 1, &rfds, NULL, NULL, &tv) != 1 || !FD_ISSET(acc, &rfds)) {
        close(acc);
        close(cli);
        close(srv);
        return -7;
    }

    fd_set wfds;
    FD_ZERO(&rfds);
    FD_ZERO(&wfds);
    FD_SET(acc, &rfds);
    FD_SET(cli, &wfds);
    tv.tv_sec = 1;
    tv.tv_usec = 0;
    int maxfd = acc > cli ? acc : cli;
    sr = select(maxfd + 1, &rfds, &wfds, NULL, &tv);
    if (sr != 2 || !FD_ISSET(acc, &rfds) || !FD_ISSET(cli, &wfds)) {
        close(acc);
        close(cli);
        close(srv);
        return -8;
    }

    /* poll must mask returned events strictly to requested + POLLERR|POLLHUP|POLLNVAL */
    struct pollfd pfd;
    pfd.fd = acc;
    pfd.events = POLLIN;
    pfd.revents = 0;
    if (poll(&pfd, 1, 1000) != 1 || (pfd.revents & POLLIN) == 0 || (pfd.revents & POLLOUT) != 0) {
        close(acc);
        close(cli);
        close(srv);
        return -9;
    }

    char buf[8];
    if (recv(acc, buf, sizeof(buf), 0) != 3 || memcmp(buf, "abc", 3) != 0) {
        close(acc);
        close(cli);
        close(srv);
        return -10;
    }

    close(acc);
    close(cli);
    close(srv);
    return 0;
}

int check_fcntl_ioctl_opts(void) {
    int srv = socket(AF_INET, SOCK_STREAM, 0);
    if (srv < 0) return -1;

    /* Shadow option round-trips */
    int v = 1;
    socklen_t vlen = sizeof(v);
    if (setsockopt(srv, IPPROTO_TCP, TCP_NODELAY, &v, sizeof(v)) != 0) { close(srv); return -2; }
    int out = 0;
    if (getsockopt(srv, IPPROTO_TCP, TCP_NODELAY, &out, &vlen) != 0 || out != 1) { close(srv); return -3; }

    if (setsockopt(srv, SOL_SOCKET, SO_KEEPALIVE, &v, sizeof(v)) != 0) { close(srv); return -4; }
    out = 0;
    if (getsockopt(srv, SOL_SOCKET, SO_KEEPALIVE, &out, &vlen) != 0 || out != 1) { close(srv); return -5; }

    if (setsockopt(srv, SOL_SOCKET, SO_NOSIGPIPE, &v, sizeof(v)) != 0) { close(srv); return -6; }
    int sz = 131072;
    if (setsockopt(srv, SOL_SOCKET, SO_SNDBUF, &sz, sizeof(sz)) != 0) { close(srv); return -7; }
    out = 0;
    if (getsockopt(srv, SOL_SOCKET, SO_SNDBUF, &out, &vlen) != 0 || out != 131072) { close(srv); return -8; }

    /* Read-only introspection options */
    out = 0;
    if (getsockopt(srv, SOL_SOCKET, SO_TYPE, &out, &vlen) != 0 || out != SOCK_STREAM) { close(srv); return -9; }
    if (getsockopt(srv, SOL_SOCKET, SO_DOMAIN, &out, &vlen) != 0 || out != AF_INET) { close(srv); return -10; }
    if (getsockopt(srv, SOL_SOCKET, SO_PROTOCOL, &out, &vlen) != 0 || out != IPPROTO_TCP) { close(srv); return -11; }

    /* fcntl F_GETFD / F_SETFD / F_GETFL / F_SETFL */
    if (fcntl(srv, F_GETFD) != 0) { close(srv); return -12; }
    if (fcntl(srv, F_SETFD, FD_CLOEXEC) != 0 || fcntl(srv, F_GETFD) != FD_CLOEXEC) { close(srv); return -13; }

    int fl = fcntl(srv, F_GETFL);
    if (fl < 0 || (fl & O_NONBLOCK) != 0) { close(srv); return -14; }
    if (fcntl(srv, F_SETFL, fl | O_NONBLOCK) != 0) { close(srv); return -15; }
    if ((fcntl(srv, F_GETFL) & O_NONBLOCK) == 0) { close(srv); return -16; }

    /* ioctl FIONBIO clears O_NONBLOCK */
    int zero = 0;
    if (ioctl(srv, FIONBIO, &zero) != 0) { close(srv); return -17; }
    if ((fcntl(srv, F_GETFL) & O_NONBLOCK) != 0) { close(srv); return -18; }

    /* Real socket FIONREAD + EAGAIN check */
    int one = 1;
    setsockopt(srv, SOL_SOCKET, SO_REUSEADDR, &one, sizeof(one));
    struct sockaddr_in a;
    memset(&a, 0, sizeof(a));
    a.sin_family = AF_INET;
    a.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    a.sin_port = htons(0);
    if (bind(srv, (const struct sockaddr *)&a, sizeof(a)) != 0 || listen(srv, 4) != 0) { close(srv); return -19; }
    socklen_t alen = sizeof(a);
    getsockname(srv, (struct sockaddr *)&a, &alen);

    int cli = socket(AF_INET, SOCK_STREAM, 0);
    if (cli < 0 || connect(cli, (const struct sockaddr *)&a, sizeof(a)) != 0) {
        if (cli >= 0) close(cli);
        close(srv);
        return -20;
    }
    int acc = accept(srv, NULL, NULL);
    if (acc < 0) { close(cli); close(srv); return -21; }

    /* Non-blocking recv on empty socket -> EAGAIN */
    if (ioctl(acc, FIONBIO, &one) != 0) { close(acc); close(cli); close(srv); return -22; }
    char buf[16];
    errno = 0;
    if (recv(acc, buf, sizeof(buf), 0) != -1 || errno != EAGAIN) { close(acc); close(cli); close(srv); return -23; }

    if (send(cli, "12345", 5, 0) != 5) { close(acc); close(cli); close(srv); return -24; }
    struct pollfd pfd;
    pfd.fd = acc;
    pfd.events = POLLIN;
    pfd.revents = 0;
    if (poll(&pfd, 1, 1000) != 1) { close(acc); close(cli); close(srv); return -25; }

    int avail = 0;
    if (ioctl(acc, FIONREAD, &avail) != 0 || avail < 5) { close(acc); close(cli); close(srv); return -26; }

    close(acc);
    close(cli);
    close(srv);
    return 0;
}

int check_unix_socketpair(void) {
    int sv[2] = {-1, -1};
    if (socketpair(AF_UNIX, SOCK_STREAM, 0, sv) != 0) return -1;
    if (sv[0] < 0 || sv[1] < 0 || sv[0] == sv[1]) {
        if (sv[0] >= 0) close(sv[0]);
        if (sv[1] >= 0) close(sv[1]);
        return -2;
    }

    if (write(sv[0], "unix-pair", 9) != 9) { close(sv[0]); close(sv[1]); return -3; }
    struct pollfd pfd;
    pfd.fd = sv[1];
    pfd.events = POLLIN;
    pfd.revents = 0;
    if (poll(&pfd, 1, 1000) != 1 || (pfd.revents & POLLIN) == 0) {
        close(sv[0]);
        close(sv[1]);
        return -4;
    }

    int avail = 0;
    if (ioctl(sv[1], FIONREAD, &avail) != 0 || avail != 9) { close(sv[0]); close(sv[1]); return -5; }

    char buf[32];
    if (read(sv[1], buf, sizeof(buf)) != 9 || memcmp(buf, "unix-pair", 9) != 0) {
        close(sv[0]);
        close(sv[1]);
        return -6;
    }

    if (send(sv[1], "back", 4, 0) != 4) { close(sv[0]); close(sv[1]); return -7; }
    if (recv(sv[0], buf, sizeof(buf), 0) != 4 || memcmp(buf, "back", 4) != 0) {
        close(sv[0]);
        close(sv[1]);
        return -8;
    }

    close(sv[0]);
    close(sv[1]);
    return 0;
}

int check_unix_stream(const char *sock_path) {
    int srv = socket(AF_UNIX, SOCK_STREAM, 0);
    if (srv < 0) return -1;

    struct sockaddr_un addr;
    memset(&addr, 0, sizeof(addr));
    addr.sun_family = AF_UNIX;
    size_t plen = strlen(sock_path);
    if (plen >= sizeof(addr.sun_path)) { close(srv); return -2; }
    memcpy(addr.sun_path, sock_path, plen + 1);

    if (bind(srv, (const struct sockaddr *)&addr, sizeof(addr)) != 0) { close(srv); return -3; }
    if (listen(srv, 4) != 0) { close(srv); return -4; }

    int cli = socket(AF_UNIX, SOCK_STREAM, 0);
    if (cli < 0) { close(srv); return -5; }
    if (connect(cli, (const struct sockaddr *)&addr, sizeof(addr)) != 0) { close(cli); close(srv); return -6; }

    int acc = accept(srv, NULL, NULL);
    if (acc < 0) { close(cli); close(srv); return -7; }

    if (send(cli, "uds-ok", 6, 0) != 6) { close(acc); close(cli); close(srv); return -8; }
    char buf[16];
    if (recv(acc, buf, sizeof(buf), 0) != 6 || memcmp(buf, "uds-ok", 6) != 0) {
        close(acc);
        close(cli);
        close(srv);
        return -9;
    }

    close(acc);
    close(cli);
    close(srv);
    return 0;
}

int check_mixed_fs_and_net(const char *file_path) {
    int fd = open(file_path, O_RDWR | O_CREAT | O_TRUNC, 0644);
    if (fd < 0) return -1;

    int sv[2] = {-1, -1};
    if (socketpair(AF_UNIX, SOCK_STREAM, 0, sv) != 0) { close(fd); return -2; }

    /* Write/read regular file AND socket concurrently in the same guest fd table */
    if (write(fd, "file-data", 9) != 9) { close(sv[0]); close(sv[1]); close(fd); return -3; }
    if (write(sv[0], "sock-data", 9) != 9) { close(sv[0]); close(sv[1]); close(fd); return -4; }

    /* poll mixing regular file + socket */
    struct pollfd pfds[2];
    pfds[0].fd = fd;
    pfds[0].events = POLLIN | POLLOUT;
    pfds[0].revents = 0;
    pfds[1].fd = sv[1];
    pfds[1].events = POLLIN;
    pfds[1].revents = 0;
    int pr = poll(pfds, 2, 1000);
    if (pr < 1 || (pfds[0].revents & POLLIN) == 0 || (pfds[0].revents & POLLOUT) == 0) {
        close(sv[0]);
        close(sv[1]);
        close(fd);
        return -5;
    }

    /* fstat distinguishes S_ISREG vs S_ISSOCK */
    struct stat st_f;
    struct stat st_s;
    if (fstat(fd, &st_f) != 0 || !S_ISREG(st_f.st_mode)) { close(sv[0]); close(sv[1]); close(fd); return -6; }
    if (fstat(sv[0], &st_s) != 0 || !S_ISSOCK(st_s.st_mode)) { close(sv[0]); close(sv[1]); close(fd); return -7; }

    /* send on file fd must fail with ENOTSOCK */
    errno = 0;
    if (send(fd, "x", 1, 0) != -1 || errno != ENOTSOCK) { close(sv[0]); close(sv[1]); close(fd); return -8; }

    /* Read back from both */
    if (lseek(fd, 0, SEEK_SET) != 0) { close(sv[0]); close(sv[1]); close(fd); return -9; }
    char fbuf[16];
    char sbuf[16];
    if (read(fd, fbuf, sizeof(fbuf)) != 9 || memcmp(fbuf, "file-data", 9) != 0) {
        close(sv[0]);
        close(sv[1]);
        close(fd);
        return -10;
    }
    if (read(sv[1], sbuf, sizeof(sbuf)) != 9 || memcmp(sbuf, "sock-data", 9) != 0) {
        close(sv[0]);
        close(sv[1]);
        close(fd);
        return -11;
    }

    if (close(sv[0]) != 0 || close(sv[1]) != 0 || close(fd) != 0) return -12;
    return 0;
}
