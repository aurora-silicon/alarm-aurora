/*
 * A FullMAC driver roams by itself and reports CMD_ROAM. netdev.c then has
 * to end the roam, on a network with keys and on one without.
 *
 * hwsim is a SoftMAC driver and cannot send CMD_ROAM, so this includes the
 * real netdev.c and gives it the event and the scan result by hand.
 */
#include <assert.h>
#include <signal.h>
#include <stdio.h>
#include <sys/wait.h>
#include <unistd.h>

#define scan_get_firmware_scan test_get_firmware_scan
#define eapol_start test_eapol_start
#define wiphy_has_ext_feature test_has_ext_feature
#include "src/netdev.c"

static const uint8_t old_ap[6] = { 2, 0, 0, 0, 0, 1 };
static const uint8_t new_ap[6] = { 2, 0, 0, 0, 0, 2 };

/* WPA2-PSK with CCMP, and WPA-PSK with TKIP */
static const uint8_t rsne[] = {
	0x30, 0x14, 0x01, 0x00, 0x00, 0x0f, 0xac, 0x04, 0x01, 0x00, 0x00,
	0x0f, 0xac, 0x04, 0x01, 0x00, 0x00, 0x0f, 0xac, 0x02, 0x00, 0x00,
};
static const uint8_t wpa[] = {
	0xdd, 0x16, 0x00, 0x50, 0xf2, 0x01, 0x01, 0x00, 0x00, 0x50, 0xf2,
	0x02, 0x01, 0x00, 0x00, 0x50, 0xf2, 0x02, 0x01, 0x00, 0x00, 0x50,
	0xf2, 0x02,
};

static scan_notify_func_t scan_notify;
static void *scan_data;
static int eapol_started, roaming, roamed;
static struct scan_bss *roamed_bss;

bool test_get_firmware_scan(uint64_t wdev_id, scan_notify_func_t notify,
				void *userdata, scan_destroy_func_t destroy)
{
	scan_notify = notify;
	scan_data = userdata;
	return true;
}

bool test_has_ext_feature(const struct wiphy *wiphy, uint32_t feature)
{
	return true;
}

bool test_eapol_start(struct eapol_sm *sm)
{
	eapol_started++;
	return true;
}

static void event(struct netdev *netdev, enum netdev_event event,
			void *event_data, void *user_data)
{
	if (event == NETDEV_EVENT_ROAMING)
		roaming++;

	if (event == NETDEV_EVENT_ROAMED) {
		roamed++;
		roamed_bss = event_data;
	}
}

struct roam {
	const char *name;
	const uint8_t *rsne;
	const uint8_t *wpa;
	enum connection_type type;
	bool sm;			/* keys are set up in iwd */
	bool wps;			/* EAP without an RSN element of ours */
};

static const struct roam roams[] = {
	{ "open network", NULL, NULL, CONNECTION_TYPE_FULLMAC, false },
	{ "WPA2, keys in the firmware", rsne, NULL,
				CONNECTION_TYPE_PSK_OFFLOAD, false },
	{ "WPA2, keys in iwd", rsne, NULL, CONNECTION_TYPE_FULLMAC, true },
	{ "WPA1, keys in iwd", NULL, wpa, CONNECTION_TYPE_FULLMAC, true },
	/* The state machine is gone, the disconnect is still on its way */
	{ "WPA2, handshake failed", rsne, NULL, CONNECTION_TYPE_FULLMAC, false },
	{ "WPS", rsne, NULL, CONNECTION_TYPE_FULLMAC, true, true },
};

static void run(const struct roam *r)
{
	struct netdev *netdev = l_new(struct netdev, 1);
	struct netdev_handshake_state *nhs;
	struct scan_bss *bss = l_new(struct scan_bss, 1);
	struct scan_bss *other = l_new(struct scan_bss, 1);
	struct l_queue *list = l_queue_new();
	struct l_genl_msg *msg = l_genl_msg_new(NL80211_CMD_ROAM);
	const uint8_t *ie = r->rsne ?: r->wpa;

	netdev->type = NL80211_IFTYPE_STATION;
	netdev->connected = true;
	netdev->operational = true;
	netdev->event_filter = event;
	netdev->handshake = netdev_handshake_state_new(netdev);
	nhs = l_container_of(netdev->handshake,
				struct netdev_handshake_state, super);
	nhs->type = r->type;

	if (ie && !r->wps)
		netdev->handshake->supplicant_ie = l_memdup(ie, ie[1] + 2);

	if (r->sm)
		netdev->sm = eapol_sm_new(netdev->handshake);

	memcpy(other->addr, old_ap, 6);
	memcpy(bss->addr, new_ap, 6);
	bss->rsne = r->rsne ? l_memdup(r->rsne, r->rsne[1] + 2) : NULL;
	bss->wpa = r->wpa ? l_memdup(r->wpa, r->wpa[1] + 2) : NULL;
	l_queue_push_tail(list, other);
	l_queue_push_tail(list, bss);

	l_genl_msg_append_attr(msg, NL80211_ATTR_MAC, 6, new_ap);
	netdev_roam_event(msg, netdev);
	assert(roaming == 1 && !roamed && !netdev->operational);
	assert(scan_notify);

	scan_notify(0, list, NULL, scan_data);

	if (ie) {
		assert(netdev->handshake->authenticator_ie);
		assert(!memcmp(netdev->handshake->authenticator_ie, ie,
								ie[1] + 2));
	} else
		assert(!netdev->handshake->authenticator_ie);

	if (r->sm) {
		/* The 4-way handshake ends the roam, not the scan result */
		assert(eapol_started == 1 && !roamed);
		netdev_connect_ok(netdev);
	} else if (ie && r->type == CONNECTION_TYPE_FULLMAC) {
		assert(!eapol_started && !roamed && !netdev->operational);
		return;
	}

	assert(roamed == 1 && roamed_bss == bss);
	assert(netdev->operational && !netdev->fw_roam_bss);
}

int main(void)
{
	unsigned int i;
	int failed = 0;

	for (i = 0; i < L_ARRAY_SIZE(roams); i++) {
		int status;
		pid_t pid;

		fflush(NULL);
		pid = fork();
		assert(pid >= 0);

		if (!pid) {
			run(&roams[i]);
			_exit(0);
		}

		assert(waitpid(pid, &status, 0) == pid);

		if (WIFSIGNALED(status))
			printf("FAIL: %s: %s\n", roams[i].name,
						strsignal(WTERMSIG(status)));
		else
			printf("PASS: %s\n", roams[i].name);

		failed |= status;
	}

	return !!failed;
}
