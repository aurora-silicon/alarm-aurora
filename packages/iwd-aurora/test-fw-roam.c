/*
 * A FullMAC driver roams by itself and reports CMD_ROAM. netdev.c then has
 * to end the roam, on a network with keys and on one without, and to refuse
 * an AP with less security than the connection has.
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
#define l_genl_family_send test_family_send
#include "src/netdev.c"

static const uint8_t old_ap[6] = { 2, 0, 0, 0, 0, 1 };
static const uint8_t new_ap[6] = { 2, 0, 0, 0, 0, 2 };

/* WPA2-PSK, WPA3 and OWE with CCMP, WPA-PSK with TKIP, OSEN */
static const uint8_t rsne[] = {
	0x30, 0x14, 0x01, 0x00, 0x00, 0x0f, 0xac, 0x04, 0x01, 0x00, 0x00,
	0x0f, 0xac, 0x04, 0x01, 0x00, 0x00, 0x0f, 0xac, 0x02, 0x00, 0x00,
};
static const uint8_t sae[] = {
	0x30, 0x14, 0x01, 0x00, 0x00, 0x0f, 0xac, 0x04, 0x01, 0x00, 0x00,
	0x0f, 0xac, 0x04, 0x01, 0x00, 0x00, 0x0f, 0xac, 0x08, 0xc0, 0x00,
};
static const uint8_t owe[] = {
	0x30, 0x14, 0x01, 0x00, 0x00, 0x0f, 0xac, 0x04, 0x01, 0x00, 0x00,
	0x0f, 0xac, 0x04, 0x01, 0x00, 0x00, 0x0f, 0xac, 0x12, 0xc0, 0x00,
};
static const uint8_t wpa[] = {
	0xdd, 0x16, 0x00, 0x50, 0xf2, 0x01, 0x01, 0x00, 0x00, 0x50, 0xf2,
	0x02, 0x01, 0x00, 0x00, 0x50, 0xf2, 0x02, 0x01, 0x00, 0x00, 0x50,
	0xf2, 0x02,
};
static const uint8_t osen[] = {
	0xdd, 0x16, 0x50, 0x6f, 0x9a, 0x12, 0x00, 0x0f, 0xac, 0x07, 0x01,
	0x00, 0x00, 0x0f, 0xac, 0x04, 0x01, 0x00, 0x50, 0x6f, 0x9a, 0x01,
	0x00, 0x00,
};

static scan_notify_func_t scan_notify;
static void *scan_data;
static l_genl_msg_func_t disconnect_cb;
static void *disconnect_data;
static int eapol_started, roaming, roamed, disconnects, disconnected;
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

unsigned int test_family_send(struct l_genl_family *family,
				struct l_genl_msg *msg,
				l_genl_msg_func_t callback, void *user_data,
				l_genl_destroy_func_t destroy)
{
	if (l_genl_msg_get_command(msg) == NL80211_CMD_DISCONNECT) {
		disconnects++;
		disconnect_cb = callback;
		disconnect_data = user_data;
	}

	l_genl_msg_unref(msg);
	return 1;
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

	if (event == NETDEV_EVENT_DISCONNECT_BY_SME)
		disconnected++;
}

#define FW_PSK CONNECTION_TYPE_PSK_OFFLOAD
#define FW_SAE CONNECTION_TYPE_SAE_OFFLOAD
#define FW_OWE CONNECTION_TYPE_OWE_OFFLOAD
#define IN_IWD CONNECTION_TYPE_FULLMAC

enum result {
	DONE,		/* the scan result ends the roam */
	HANDSHAKE,	/* iwd starts EAPoL, which ends it */
	REFUSED,	/* iwd disconnects */
	NOTHING,	/* a disconnect is already on its way */
};

struct roam {
	const char *name;
	enum connection_type type;
	enum result result;
	const uint8_t *own;		/* our element in this connection */
	const uint8_t *rsne;		/* the elements of the new AP */
	const uint8_t *wpa;
	const uint8_t *osen;
	const uint8_t *req;		/* what the firmware says it sent */
	bool wps;
};

static const struct roam roams[] = {
	{ "open network", IN_IWD, DONE },
	{ "WPA2, keys in the firmware", FW_PSK, DONE, rsne, rsne, .req = rsne },
	{ "WPA2, keys in iwd", IN_IWD, HANDSHAKE, rsne, rsne, .req = rsne },
	{ "WPA2 to an AP with WPA1 and WPA2", FW_PSK, DONE, rsne, rsne, wpa },
	{ "WPA3, keys in the firmware", FW_SAE, DONE, sae, sae, .req = sae },
	{ "OWE, keys in the firmware", FW_OWE, DONE, owe, owe, .req = owe },
	{ "OWE, keys in iwd", IN_IWD, HANDSHAKE, owe, owe },
	{ "WPA1, keys in iwd", IN_IWD, HANDSHAKE, wpa, NULL, wpa, .req = wpa },
	{ "WPA1, keys in the firmware", FW_PSK, DONE, wpa, NULL, wpa },
	{ "WPA1 to an AP with WPA1 and WPA2", IN_IWD, HANDSHAKE, wpa, rsne, wpa },
	{ "OSEN", IN_IWD, HANDSHAKE, osen, .osen = osen },
	{ "WPS", IN_IWD, HANDSHAKE, NULL, rsne, .wps = true },

	{ "WPA2, handshake failed", IN_IWD, NOTHING, rsne, rsne },
	{ "WPA2, handshake failed, to open", IN_IWD, NOTHING, rsne },
	{ "WPS, ended", IN_IWD, NOTHING, NULL, rsne, .wps = true },

	{ "WPA2 in the firmware to open", FW_PSK, REFUSED, rsne },
	{ "WPA2 in the firmware to WPA1", FW_PSK, REFUSED, rsne, NULL, wpa },
	{ "WPA2 in the firmware to WPA1, new request", FW_PSK, REFUSED,
						rsne, NULL, wpa, .req = wpa },
	{ "WPA2 in the firmware to OSEN", FW_PSK, REFUSED, rsne, .osen = osen },
	{ "WPA3 in the firmware to open", FW_SAE, REFUSED, sae },
	{ "WPA3 in the firmware to WPA1", FW_SAE, REFUSED, sae, NULL, wpa },
	{ "OWE in the firmware to open", FW_OWE, REFUSED, owe },
	{ "OWE in the firmware to WPA1", FW_OWE, REFUSED, owe, NULL, wpa },
	{ "WPA2 in iwd to open", IN_IWD, REFUSED, rsne },
	{ "WPA2 in iwd to WPA1", IN_IWD, REFUSED, rsne, NULL, wpa },
	{ "WPA1 in iwd to open", IN_IWD, REFUSED, wpa },
	{ "WPA1 in iwd to WPA2", IN_IWD, REFUSED, wpa, rsne },
	{ "OSEN to open", IN_IWD, REFUSED, osen },
};

static uint8_t *copy(const uint8_t *ie)
{
	return ie ? l_memdup(ie, ie[1] + 2) : NULL;
}

static void run(const struct roam *r)
{
	struct netdev *netdev = l_new(struct netdev, 1);
	struct netdev_handshake_state *nhs;
	struct handshake_state *hs;
	struct scan_bss *bss = l_new(struct scan_bss, 1);
	struct scan_bss *other = l_new(struct scan_bss, 1);
	struct l_queue *list = l_queue_new();
	struct l_genl_msg *msg = l_genl_msg_new(NL80211_CMD_ROAM);
	const uint8_t *ap_ie = r->own == wpa ? r->wpa :
				r->own == osen ? r->osen : r->rsne;

	netdev->type = NL80211_IFTYPE_STATION;
	netdev->connected = true;
	netdev->operational = true;
	netdev->event_filter = event;
	netdev->handshake = hs = netdev_handshake_state_new(netdev);
	nhs = l_container_of(hs, struct netdev_handshake_state, super);
	nhs->type = r->type;

	if (r->own)
		assert(handshake_state_set_supplicant_ie(hs, r->own));

	if (r->wps)
		handshake_state_set_8021x_config(hs, l_settings_new());

	/* As netdev_connect_common() does */
	if (!is_offload(hs) && (r->own || r->wps))
		netdev->sm = eapol_sm_new(hs);

	memcpy(other->addr, old_ap, 6);
	memcpy(bss->addr, new_ap, 6);
	bss->rsne = copy(r->rsne);
	bss->wpa = copy(r->wpa);
	bss->osen = copy(r->osen);
	l_queue_push_tail(list, other);
	l_queue_push_tail(list, bss);

	l_genl_msg_append_attr(msg, NL80211_ATTR_MAC, 6, new_ap);
	if (r->req)
		l_genl_msg_append_attr(msg, NL80211_ATTR_REQ_IE,
						r->req[1] + 2, r->req);

	netdev_roam_event(msg, netdev);
	assert(!roamed && !netdev->operational);

	if (r->result == NOTHING) {
		eapol_sm_free(netdev->sm);
		netdev_handshake_failed(hs, MMPDU_REASON_CODE_UNSPECIFIED);
		assert(disconnects == 1);
	}

	if (!disconnects || r->result == NOTHING) {
		assert(roaming == 1 && scan_notify);
		scan_notify(0, list, NULL, scan_data);
	}

	if (r->result == REFUSED || r->result == NOTHING) {
		assert(disconnects == 1 && !eapol_started);
		assert(!roamed && !netdev->operational);

		/* Station hears of it, and the next connection starts clean */
		disconnect_cb(NULL, disconnect_data);
		assert(disconnected == 1 && !roamed);
		assert(!netdev->connected && !netdev->fw_roam_bss);
		return;
	}

	assert(!disconnects);

	if (r->own)
		assert(!memcmp(hs->authenticator_ie, ap_ie, ap_ie[1] + 2));

	if (r->result == HANDSHAKE) {
		assert(eapol_started == 1 && !roamed);
		netdev_connect_ok(netdev);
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
