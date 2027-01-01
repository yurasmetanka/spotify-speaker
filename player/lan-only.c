/* Preloaded into Soloist: hide every network interface except loopback and
 * $LAN_ONLY_IFACE, so Spotify Connect advertises only the address phones can reach. */
#define _GNU_SOURCE
#include <dlfcn.h>
#include <ifaddrs.h>
#include <stdlib.h>
#include <string.h>

int getifaddrs(struct ifaddrs **out)
{
	static int (*real)(struct ifaddrs **);
	const char *keep = getenv("LAN_ONLY_IFACE");
	if (!real) real = (int (*)(struct ifaddrs **))dlsym(RTLD_NEXT, "getifaddrs");
	if (!real) return -1;
	int r = real(out);
	if (r != 0 || !keep || !*out) return r;
	/* the head stays: freeifaddrs() needs the original pointer (it is "lo") */
	for (struct ifaddrs *p = *out; p->ifa_next;) {
		struct ifaddrs *n = p->ifa_next;
		if (n->ifa_name && strcmp(n->ifa_name, "lo") && strcmp(n->ifa_name, keep))
			p->ifa_next = n->ifa_next;
		else
			p = n;
	}
	return r;
}
