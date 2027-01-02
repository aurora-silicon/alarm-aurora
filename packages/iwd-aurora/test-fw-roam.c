/*
 * A FullMAC driver roams by itself and reports CMD_ROAM. netdev.c then has
 * to end the roam, on a network with keys and on one without, and to refuse
 * an AP with less security than the one before.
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
#define handshake_state_set_authenticator_ie test_set_authenticator_ie
#include "src/netdev.c"
#undef handshake_state_set_authenticator_ie

bool handshake_state_set_authenticator_ie(struct handshake_state *s,
						const uint8_t *ie);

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
/* The same with extra bytes, where ie_parse_wpa() says 0 and fills nothing in */
static const uint8_t wpa_extra[] = {
	0xdd, 0x1a, 0x00, 0x50, 0xf2, 0x01, 0x01, 0x00, 0x00, 0x50, 0xf2,
	0x02, 0x01, 0x00, 0x00, 0x50, 0xf2, 0x02, 0x01, 0x00, 0x00, 0x50,
	0xf2, 0x02, 0x00, 0x00, 0x00, 0x00,
};
static const uint8_t osen[] = {
	0xdd, 0x16, 0x50, 0x6f, 0x9a, 0x12, 0x00, 0x0f, 0xac, 0x07, 0x01,
	0x00, 0x00, 0x0f, 0xac, 0x04, 0x01, 0x00, 0x50, 0x6f, 0x9a, 0x01,
	0x00, 0x00,
};

/* An RSN element with one pairwise cipher */
#define RSN(group, pairwise, caps, n, ...) (const uint8_t[]) {		\
	0x30, 16 + 4 * n, 0x01, 0x00, 0x00, 0x0f, 0xac, group,		\
	0x01, 0x00, 0x00, 0x0f, 0xac, pairwise, n, 0x00, __VA_ARGS__,	\
	caps, 0x00 }
#define AKM(akm) 0x00, 0x0f, 0xac, akm
#define TKIP 2
#define CCMP 4
#define WEP104 5
#define MFPC 0x80
#define MFPR 0xc0

/* WPA2 and WPA3 on one AP, then WPA2 in its variants */
#define mixed RSN(CCMP, CCMP, MFPC, 2, AKM(2), AKM(8))
#define wpa3_mfpc RSN(CCMP, CCMP, MFPC, 1, AKM(8))
#define wpa2_mfpc RSN(CCMP, CCMP, MFPC, 1, AKM(2))
#define wpa2_mfpr RSN(CCMP, CCMP, MFPR, 1, AKM(2))
#define wpa2_group_tkip RSN(TKIP, CCMP, 0, 1, AKM(2))
#define wpa2_tkip RSN(TKIP, TKIP, 0, 1, AKM(2))
#define wpa2_ft RSN(CCMP, CCMP, 0, 1, AKM(4))
#define wpa2_eap RSN(CCMP, CCMP, 0, 1, AKM(1))
#define unknown_akm RSN(CCMP, CCMP, MFPR, 1, AKM(24))
#define two_akms RSN(CCMP, CCMP, 0, 2, AKM(2), AKM(6))
#define wpa2_wep RSN(CCMP, WEP104, 0, 1, AKM(2))
#define wpa2_group_wep RSN(WEP104, CCMP, 0, 1, AKM(2))
#define wpa2_group_tkip_wep RSN(TKIP, WEP104, 0, 1, AKM(2))
#define sae_no_mfp RSN(CCMP, CCMP, 0, 1, AKM(8))

/* WPA2 with TKIP and CCMP, and WPA2 with BIP-GMAC-256 for management frames */
static const uint8_t tkip_ccmp[] = {
	0x30, 0x18, 0x01, 0x00, 0x00, 0x0f, 0xac, TKIP, 0x02, 0x00, 0x00,
	0x0f, 0xac, TKIP, 0x00, 0x0f, 0xac, CCMP, 0x01, 0x00, 0x00, 0x0f,
	0xac, 0x02, 0x00, 0x00,
};
static const uint8_t gmac_256[] = {
	0x30, 0x1a, 0x01, 0x00, 0x00, 0x0f, 0xac, CCMP, 0x01, 0x00, 0x00,
	0x0f, 0xac, CCMP, 0x01, 0x00, 0x00, 0x0f, 0xac, 0x02, MFPR, 0x00,
	0x00, 0x00, 0x00, 0x0f, 0xac, 0x0c,
};
/* No MFP, although it names BIP-CMAC */
static const uint8_t cmac_no_mfp[] = {
	0x30, 0x1a, 0x01, 0x00, 0x00, 0x0f, 0xac, CCMP, 0x01, 0x00, 0x00,
	0x0f, 0xac, CCMP, 0x01, 0x00, 0x00, 0x0f, 0xac, 0x02, 0x00, 0x00,
	0x00, 0x00, 0x00, 0x0f, 0xac, 0x06,
};

/* ATTR_REQ_IE with the supported rates only, and with a cut off RSNE */
static const uint8_t no_rsne[] = { 0x01, 0x01, 0x82 };
static const uint8_t cut_rsne[] = { 0x30, 0x04, 0x01, 0x00, 0x00, 0x0f };

static scan_notify_func_t scan_notify;
static void *scan_data;
static l_genl_msg_func_t disconnect_cb;
static void *disconnect_data;
static int eapol_started, roaming, roamed, disconnects, disconnected;
static struct scan_bss *roamed_bss;
static bool ap_ie_fails;

bool test_set_authenticator_ie(struct handshake_state *s, const uint8_t *ie)
{
	return !ap_ie_fails && handshake_state_set_authenticator_ie(s, ie);
}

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
	UNCONNECTED,	/* CMD_ROAM without a connection */
	NO_HANDSHAKE,	/* CMD_ROAM without a handshake */
	NO_MAC,		/* CMD_ROAM that does not name the new AP */
	LOST,		/* the handshake goes before the scan result */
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
	const uint8_t *old;		/* the old AP, if not as our element */
	const uint8_t *req2;		/* a second element in the request */
	const uint8_t *attr2;		/* a second ATTR_REQ_IE */
	const uint8_t *next;		/* one more roam, which is refused */
	bool ap_ie_fails;		/* the new AP's element is not taken */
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

	{ "no connection", FW_PSK, UNCONNECTED, rsne, rsne, .req = rsne },
	{ "no handshake", FW_PSK, NO_HANDSHAKE, rsne, rsne, .req = rsne },
	{ "handshake lost before the scan", FW_PSK, LOST, rsne, rsne },

	{ "WPA2, request without RSNE", FW_PSK, REFUSED, rsne, rsne,
						.req = no_rsne },
	{ "WPA3, request without RSNE", FW_SAE, REFUSED, sae, sae,
						.req = no_rsne },
	{ "OWE, request without RSNE", FW_OWE, REFUSED, owe, owe,
						.req = no_rsne },
	{ "WPA2 in iwd, request without RSNE", IN_IWD, REFUSED, rsne, rsne,
						.req = no_rsne },
	{ "WPA2, request with a cut off RSNE", FW_PSK, REFUSED, rsne, rsne,
						.req = cut_rsne },
	{ "WPA2, request with two AKMs", FW_PSK, REFUSED, rsne, rsne,
						.req = two_akms },
	{ "OSEN, request with OSEN", IN_IWD, HANDSHAKE, osen, .osen = osen,
						.req = osen },
	{ "open, request without RSNE", IN_IWD, DONE, .req = no_rsne },

	{ "WPA3 to WPA2", FW_SAE, REFUSED, sae, rsne },
	{ "WPA3 to WPA2, new request", FW_SAE, REFUSED, sae, rsne,
						.req = rsne },
	{ "WPA3 to WPA2 on a mixed AP", FW_SAE, REFUSED, sae, mixed,
						.req = wpa2_mfpc },
	{ "OWE to WPA2", FW_OWE, REFUSED, owe, rsne },
	{ "OWE to WPA3", FW_OWE, REFUSED, owe, sae },
	{ "OWE to an unknown AKM", FW_OWE, REFUSED, owe, unknown_akm },
	{ "WPA2 to 802.1X", FW_PSK, REFUSED, rsne, wpa2_eap },
	{ "MFP required by the old AP", FW_PSK, REFUSED, wpa2_mfpc, rsne,
						.old = wpa2_mfpr },
	{ "MFP required by us", FW_PSK, REFUSED, wpa2_mfpr, rsne,
						.old = wpa2_mfpc },
	{ "MFP required, request without", FW_PSK, REFUSED, wpa2_mfpr,
						wpa2_mfpr, .req = rsne },
	{ "CCMP to TKIP", FW_PSK, REFUSED, rsne, wpa2_tkip },
	{ "CCMP to TKIP, new request", FW_PSK, REFUSED, rsne, rsne,
						.req = wpa2_tkip },
	{ "CCMP to group TKIP", FW_PSK, REFUSED, rsne, wpa2_group_tkip },
	{ "CCMP to pairwise TKIP", FW_PSK, REFUSED, wpa2_group_tkip,
						wpa2_tkip },

	{ "mixed, WPA3 to WPA3", FW_SAE, DONE, wpa3_mfpc, mixed,
					.req = wpa3_mfpc, .old = mixed },
	{ "mixed, WPA3 to WPA2", FW_SAE, REFUSED, wpa3_mfpc, mixed,
					.req = wpa2_mfpc, .old = mixed },
	{ "mixed, WPA3 to an AP with WPA2 only", FW_SAE, REFUSED, wpa3_mfpc,
				wpa2_mfpc, .req = wpa2_mfpc, .old = mixed },
	{ "mixed, the same without a request", FW_SAE, REFUSED, wpa3_mfpc,
						wpa2_mfpc, .old = mixed },
	{ "mixed, WPA2 to WPA3", FW_PSK, DONE, wpa2_mfpc, mixed, .req = sae,
						.old = mixed },
	{ "mixed, WPA2 in iwd", IN_IWD, HANDSHAKE, wpa2_mfpc, mixed,
					.req = wpa2_mfpc, .old = mixed },
	{ "WPA3 to a mixed AP", FW_SAE, DONE, sae, mixed, .req = sae },
	{ "WPA2 to WPA3", FW_PSK, DONE, rsne, sae, .req = sae },
	{ "WPA2 to WPA2 with FT", FW_PSK, DONE, rsne, wpa2_ft,
						.req = wpa2_ft },
	{ "MFP optional, new AP without", FW_PSK, DONE, wpa2_mfpc, rsne,
						.req = rsne },
	{ "TKIP to CCMP", FW_PSK, DONE, wpa2_tkip, rsne, .req = rsne },

	{ "CCMP to group WEP-104", FW_PSK, REFUSED, rsne, wpa2_group_wep },
	{ "CCMP to pairwise WEP-104", FW_PSK, REFUSED, rsne, wpa2_wep },
	{ "CCMP to WEP-104, new request", FW_PSK, REFUSED, rsne, rsne,
						.req = wpa2_wep },
	{ "TKIP to pairwise WEP-104", FW_PSK, REFUSED, wpa2_tkip,
						wpa2_group_tkip_wep },
	{ "CCMP on an AP with TKIP too, to TKIP", FW_PSK, REFUSED,
				wpa2_group_tkip, wpa2_tkip, .old = tkip_ccmp },
	{ "CCMP on an AP with TKIP too, new request", FW_PSK, REFUSED,
				wpa2_group_tkip, tkip_ccmp, .req = wpa2_tkip,
				.old = tkip_ccmp },
	{ "CCMP, to an AP with TKIP too", FW_PSK, DONE, wpa2_group_tkip,
				tkip_ccmp, .req = wpa2_group_tkip },
	{ "BIP-GMAC-256 to BIP-CMAC", FW_PSK, REFUSED, gmac_256, wpa2_mfpr },
	{ "BIP-GMAC-256, new request", FW_PSK, REFUSED, gmac_256, gmac_256,
						.req = wpa2_mfpr },
	{ "BIP-GMAC-256 to the same", FW_PSK, DONE, gmac_256, gmac_256,
						.req = gmac_256 },
	{ "BIP-CMAC to BIP-GMAC-256", FW_PSK, DONE, wpa2_mfpr, gmac_256,
						.req = gmac_256 },
	{ "MFP required, new AP only names BIP", FW_PSK, REFUSED, wpa2_mfpr,
						cmac_no_mfp },
	{ "WPA3 to WPA3 without MFP", FW_SAE, REFUSED, sae, sae_no_mfp },
	{ "mixed, WPA3 to WPA3 without MFP", FW_SAE, REFUSED, wpa3_mfpc,
						sae_no_mfp, .old = mixed },
	{ "MFP required, new AP only allows it", FW_PSK, DONE, wpa2_mfpc,
				wpa2_mfpc, .req = wpa2_mfpc, .old = wpa2_mfpr },

	{ "request with a good and a weak RSNE", FW_PSK, REFUSED, rsne, rsne,
				.req = wpa2_ft, .req2 = wpa2_tkip },
	{ "a weak request, then a good one", FW_PSK, REFUSED, rsne, rsne,
				.req = wpa2_tkip, .attr2 = wpa2_ft },
	{ "request without the new AP", FW_PSK, NO_MAC, rsne, rsne,
				.req = wpa2_ft },

	{ "element of the new AP not taken", FW_PSK, REFUSED, rsne, rsne,
				.ap_ie_fails = true },

	{ "WPA1, extra bytes in the new AP", FW_PSK, REFUSED, wpa, NULL,
						wpa_extra },
	{ "WPA1, extra bytes in the request", FW_PSK, REFUSED, wpa, NULL, wpa,
						.req = wpa_extra },
	{ "WPA3, MFP switched off in iwd", FW_SAE, DONE, sae_no_mfp, mixed,
				.req = sae_no_mfp, .old = mixed },

	{ "WPA3 to mixed, then WPA2", FW_SAE, DONE, sae, mixed, .req = sae,
				.next = wpa2_mfpc },
	{ "MFP required, then allowed, then none", FW_PSK, DONE, wpa2_mfpc,
				wpa2_mfpc, .req = wpa2_mfpc, .old = wpa2_mfpr,
				.next = rsne },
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

	ap_ie_fails = r->ap_ie_fails;
	netdev->type = NL80211_IFTYPE_STATION;
	netdev->connected = true;
	netdev->operational = true;
	netdev->event_filter = event;
	netdev->handshake = hs = netdev_handshake_state_new(netdev);
	nhs = l_container_of(hs, struct netdev_handshake_state, super);
	nhs->type = r->type;

	if (r->own) {
		assert(handshake_state_set_authenticator_ie(hs,
						r->old ? r->old : r->own));
		assert(handshake_state_set_supplicant_ie(hs, r->own));
	}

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

	if (r->result != NO_MAC)
		l_genl_msg_append_attr(msg, NL80211_ATTR_MAC, 6, new_ap);

	if (r->req) {
		uint8_t ies[128];
		size_t len = r->req[1] + 2;

		memcpy(ies, r->req, len);
		if (r->req2) {
			memcpy(ies + len, r->req2, r->req2[1] + 2);
			len += r->req2[1] + 2;
		}

		l_genl_msg_append_attr(msg, NL80211_ATTR_REQ_IE, len, ies);
	}

	if (r->attr2)
		l_genl_msg_append_attr(msg, NL80211_ATTR_REQ_IE,
						r->attr2[1] + 2, r->attr2);

	if (r->result == UNCONNECTED || r->result == NO_HANDSHAKE) {
		netdev->connected = r->result == NO_HANDSHAKE;

		if (netdev->connected)
			netdev->handshake = NULL;

		netdev_roam_event(msg, netdev);
		assert(!scan_notify && !roaming && !disconnects);
		return;
	}

	netdev_roam_event(msg, netdev);
	assert(!roamed && !netdev->operational);

	/* A request that is not taken leaves our element alone */
	if (r->own && !scan_notify)
		assert(!memcmp(hs->supplicant_ie, r->own, r->own[1] + 2));

	if (r->result == NO_MAC) {
		assert(!scan_notify && !disconnects);
		return;
	}

	if (r->result == LOST) {
		netdev->handshake = NULL;
		scan_notify(0, list, NULL, scan_data);
		assert(!roamed && !disconnects);
		return;
	}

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

	if (!r->next)
		return;

	bss = l_new(struct scan_bss, 1);
	memcpy(bss->addr, old_ap, 6);
	bss->rsne = copy(r->next);
	list = l_queue_new();
	l_queue_push_tail(list, bss);

	msg = l_genl_msg_new(NL80211_CMD_ROAM);
	l_genl_msg_append_attr(msg, NL80211_ATTR_MAC, 6, old_ap);
	netdev_roam_event(msg, netdev);
	scan_notify(0, list, NULL, scan_data);
	assert(disconnects == 1 && roamed == 1 && !netdev->operational);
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
