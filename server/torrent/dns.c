/* Loaded into the torrent client only. Looks names up at the VPN's own DNS server,
 * because the container's normal one sits outside the tunnel. No answer there means
 * no answer at all: it never falls back to the system's DNS. */
#define _GNU_SOURCE
#include <arpa/inet.h>
#include <arpa/nameser.h>
#include <dlfcn.h>
#include <netdb.h>
#include <resolv.h>
#include <stdlib.h>
#include <string.h>

typedef int (*real_t)(const char *, const char *, const struct addrinfo *, struct addrinfo **);

int getaddrinfo(const char *node, const char *service, const struct addrinfo *hints, struct addrinfo **res) {
    real_t real = (real_t)dlsym(RTLD_NEXT, "getaddrinfo");
    struct in_addr a4;
    struct in6_addr a6;
    if (!real) return EAI_FAIL;
    if (!node || (hints && (hints->ai_flags & AI_NUMERICHOST)) || inet_pton(AF_INET, node, &a4) == 1 || inet_pton(AF_INET6, node, &a6) == 1)
        return real(node, service, hints, res);
    if (hints && hints->ai_family != AF_UNSPEC && hints->ai_family != AF_INET) return EAI_NONAME;

    const char *dns = getenv("VPN_DNS");
    struct __res_state st;
    memset(&st, 0, sizeof st);
    if (!dns || inet_pton(AF_INET, dns, &a4) != 1 || res_ninit(&st) != 0) return EAI_AGAIN;
    st.nscount = 1;
    st.nsaddr_list[0].sin_family = AF_INET;
    st.nsaddr_list[0].sin_port = htons(53);
    st.nsaddr_list[0].sin_addr = a4;
    st.retrans = 4;
    st.retry = 2;
    st.options &= ~(RES_DNSRCH | RES_DEFNAMES);
    unsigned char buf[8192];
    int n = res_nquery(&st, node, ns_c_in, ns_t_a, buf, sizeof buf);
    int herr = st.res_h_errno;
    res_nclose(&st);
    ns_msg msg;
    if (n <= 0 || n > (int)sizeof buf || ns_initparse(buf, n, &msg) != 0)
        return herr == HOST_NOT_FOUND || herr == NO_DATA ? EAI_NONAME : EAI_AGAIN;

    struct addrinfo h;
    memset(&h, 0, sizeof h);
    if (hints) h = *hints;
    h.ai_family = AF_INET;
    h.ai_flags = (h.ai_flags & ~(AI_V4MAPPED | AI_ALL | AI_ADDRCONFIG | AI_CANONNAME)) | AI_NUMERICHOST;
    struct addrinfo *first = NULL, **tail = &first;
    for (int i = 0; i < ns_msg_count(msg, ns_s_an); i++) {
        ns_rr rr;
        char text[INET_ADDRSTRLEN];
        if (ns_parserr(&msg, ns_s_an, i, &rr) != 0 || ns_rr_type(rr) != ns_t_a || ns_rr_rdlen(rr) != 4) continue;
        inet_ntop(AF_INET, ns_rr_rdata(rr), text, sizeof text);
        int e = real(text, service, &h, tail);
        if (e) { if (first) freeaddrinfo(first); return e; }
        while (*tail) tail = &(*tail)->ai_next;
    }
    if (!first) return EAI_NONAME;
    *res = first;
    return 0;
}
