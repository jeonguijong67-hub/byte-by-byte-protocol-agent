/* E3 control client for scripts/e3-echo-server.mjs, as light to start as the N10 client.
 * Usage: e3-echo-client PORT WORD...
 * Connects to 127.0.0.1:PORT, sends the words joined by spaces, half-closes and prints the reply.
 * Build: gcc -O2 -Wall -Wextra -o /tmp/e3-echo-client scripts/e3-echo-client.c
 */
#include <arpa/inet.h>
#include <netinet/in.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <unistd.h>

int main(int argc, char **argv) {
    if (argc < 2) {
        fprintf(stderr, "usage: %s PORT WORD...\n", argv[0]);
        return 2;
    }
    char request[4096];
    size_t length = 0;
    for (int i = 2; i < argc; i++) {
        int written = snprintf(request + length, sizeof request - length, "%s%s", i > 2 ? " " : "", argv[i]);
        if (written < 0 || (size_t)written >= sizeof request - length) {
            fprintf(stderr, "request too long\n");
            return 2;
        }
        length += (size_t)written;
    }
    struct sockaddr_in address = {.sin_family = AF_INET, .sin_port = htons((unsigned short)atoi(argv[1]))};
    address.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    int fd = socket(AF_INET, SOCK_STREAM, 0);
    if (fd < 0 || connect(fd, (struct sockaddr *)&address, sizeof address) < 0) {
        perror("connect");
        return 1;
    }
    for (size_t sent = 0; sent < length;) {
        ssize_t n = send(fd, request + sent, length - sent, 0);
        if (n <= 0) {
            perror("send");
            return 1;
        }
        sent += (size_t)n;
    }
    shutdown(fd, SHUT_WR);
    char buffer[4096];
    ssize_t n;
    while ((n = recv(fd, buffer, sizeof buffer, 0)) > 0)
        fwrite(buffer, 1, (size_t)n, stdout);
    if (n < 0) {
        perror("recv");
        return 1;
    }
    close(fd);
    return 0;
}
