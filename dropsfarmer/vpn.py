"""The VPN guide page: per-provider settings for gluetun, the container that holds the VPN
connection, plus a check that the farmer's traffic really goes through it.

One tunnel carries the whole farmer. The provider facts come from gluetun's own wiki
(https://github.com/qdm12/gluetun-wiki/tree/main/setup/providers)."""

from __future__ import annotations

from typing import Any

from .config import mask_proxy
from .http import Http

PROXY = "http://drops-vpn:8888"
TRACE = "https://www.cloudflare.com/cdn-cgi/trace"

COMPOSE = """\
# VPN tunnel for Drops Farmer. Needs vpn.env next to it (see the farmer's VPN page).
services:
  vpn:
    image: qmcgaw/gluetun:v3.41.3
    container_name: drops-vpn
    restart: unless-stopped
    cap_add: [NET_ADMIN]
    devices:
      - /dev/net/tun:/dev/net/tun
    env_file: vpn.env
    environment:
      HTTPPROXY: "on"            # the farmer connects here; no port is opened on your network
    volumes:
      - ./gluetun:/gluetun
    networks: [default, dropsfarmer_vpn]

networks:
  dropsfarmer_vpn:
    external: true
"""


def _openvpn(provider: str, *extra: str, place: str = "SERVER_COUNTRIES='Canada'") -> str:
    return "\n".join([f"VPN_SERVICE_PROVIDER='{provider}'", "VPN_TYPE='openvpn'",
                      "OPENVPN_USER='PUT-USERNAME-HERE'", "OPENVPN_PASSWORD='PUT-PASSWORD-HERE'",
                      *extra, place])


def _wireguard(provider: str, *extra: str, address: bool = True, place: str = "SERVER_COUNTRIES='Canada'") -> str:
    return "\n".join([f"VPN_SERVICE_PROVIDER='{provider}'", "VPN_TYPE='wireguard'",
                      "WIREGUARD_PRIVATE_KEY='PUT-PRIVATE-KEY-HERE'",
                      *(["WIREGUARD_ADDRESSES='PUT-ADDRESS-HERE'"] if address else []), *extra, place])


_WG_FILE = ("In the downloaded file, copy PrivateKey, and the first Address (the IPv4 one, like 10.64.0.2/32). "
            "Leave out the IPv6 address after the comma.")
_USERPASS = "Copy the OpenVPN (manual setup) username and password from your account page. They're often different from your normal login."

PROVIDERS: list[dict[str, Any]] = [
    {"id": "nordvpn", "name": "NordVPN", "url": "https://my.nordaccount.com/dashboard/nordvpn/manual-configuration/service-credentials/",
     "steps": ["Log in to your Nord Account, open NordVPN, and click \"Set up NordVPN manually\" under Advanced Settings.",
               "Type in the code Nord emails you.",
               "On the Service credentials tab, copy the username and password. These are not your Nord email and password."],
     "env": _openvpn("nordvpn")},
    {"id": "protonvpn", "name": "Proton VPN", "url": "https://account.proton.me/u/0/vpn/WireGuard",
     "steps": ["Log in and open the WireGuard section of your Proton VPN downloads page.",
               "Name the config, create it, and copy the PrivateKey value it shows. One key works for every server."],
     "env": _wireguard("protonvpn", address=False)},
    {"id": "surfshark", "name": "Surfshark", "url": "https://my.surfshark.com/",
     "steps": ["Log in and go to VPN > Manual setup > Credentials.",
               "Copy the username and password shown there. These are not your Surfshark email and password."],
     "env": _openvpn("surfshark")},
    {"id": "mullvad", "name": "Mullvad", "url": "https://mullvad.net/en/account/wireguard-config",
     "steps": ["Log in and generate a WireGuard configuration file, then download it.", _WG_FILE],
     "env": _wireguard("mullvad")},
    {"id": "expressvpn", "name": "ExpressVPN", "url": "https://www.expressvpn.com/setup",
     "steps": ["Log in and open the manual configuration (OpenVPN) setup.",
               "Copy the username and password shown there. These are not your ExpressVPN email and password."],
     "env": _openvpn("expressvpn")},
    {"id": "pia", "name": "Private Internet Access", "url": "https://www.privateinternetaccess.com/",
     "steps": ["Use your PIA username (it starts with p) and password."],
     "env": _openvpn("private internet access", place="# SERVER_REGIONS='Netherlands'   # optional, remove the # to pick a region")},
    {"id": "cyberghost", "name": "CyberGhost", "url": "https://my.cyberghostvpn.com/",
     "steps": ["Log in and create a manual OpenVPN configuration for a router or other device.",
               "Copy the username and password it shows, and download the configuration.",
               "In step 2 below, also make a folder called gluetun and put the download's client.key and client.crt in it."],
     "env": _openvpn("cyberghost")},
    {"id": "windscribe", "name": "Windscribe (paid)", "url": "https://windscribe.com/getconfig/openvpn",
     "steps": ["Log in, open the OpenVPN config generator, and copy the username and password it gives you."],
     "env": _openvpn("windscribe", place="# SERVER_REGIONS='Netherlands'   # optional, remove the # to pick a region")},
    {"id": "ivpn", "name": "IVPN", "url": "https://www.ivpn.net/account/",
     "steps": ["Log in and generate a WireGuard configuration, then download it.", _WG_FILE],
     "env": _wireguard("ivpn")},
    {"id": "airvpn", "name": "AirVPN", "url": "https://airvpn.org/generator/",
     "steps": ["Log in, open the Config Generator, choose WireGuard and download a config.", _WG_FILE,
               "Copy PresharedKey as well."],
     "env": _wireguard("airvpn", "WIREGUARD_PRESHARED_KEY='PUT-PRESHARED-KEY-HERE'")},
    {"id": "purevpn", "name": "PureVPN", "url": "https://my.purevpn.com/", "steps": [_USERPASS], "env": _openvpn("purevpn")},
    {"id": "ipvanish", "name": "IPVanish", "url": "https://my.ipvanish.com/", "steps": [_USERPASS], "env": _openvpn("ipvanish")},
    {"id": "torguard", "name": "TorGuard", "url": "https://torguard.net/", "steps": [_USERPASS], "env": _openvpn("torguard")},
    {"id": "custom", "name": "Another VPN, or your own server (WireGuard)", "url": "",
     "steps": ["Get a WireGuard config file from your provider or server.",
               "Copy the values across: Endpoint is the IP and port, PublicKey is under [Peer], PrivateKey and Address are under [Interface]. The endpoint must be an IP address, not a name."],
     "env": _wireguard("custom", "WIREGUARD_PUBLIC_KEY='PUT-PUBLIC-KEY-HERE'", "WIREGUARD_ENDPOINT_IP='1.2.3.4'",
                       place="WIREGUARD_ENDPOINT_PORT='51820'")},
]


def _parse(text: str) -> dict[str, str]:
    d = dict(line.split("=", 1) for line in text.splitlines() if "=" in line)
    if not d.get("ip"):
        raise ValueError("the answer had no IP address in it")
    return {"ip": d["ip"], "country": d.get("loc", "")}


class Vpn:
    def __init__(self, proxy: str = "", http: Any = Http):
        self.proxy = proxy
        self._http = http

    def public(self) -> dict[str, Any]:
        return {"proxy": mask_proxy(self.proxy), "target": PROXY, "providers": PROVIDERS}

    async def _exit(self, proxy: str) -> dict[str, str]:
        http = self._http(proxy=proxy or None, timeout=15.0)
        try:
            return _parse((await http.request("GET", TRACE, retries=1)).text)
        finally:
            await http.close()

    async def check(self) -> str:
        """Which IP the internet sees, with and without the tunnel."""
        if not self.proxy:
            raise ValueError("The VPN isn't switched on in the farmer yet. Do step 4 first.")
        try:
            tunnel = await self._exit(self.proxy)
        except Exception as exc:
            raise ValueError("The farmer can't get out through the VPN, so nothing is farming right now. Check the "
                             f"container's log on the server: docker logs --tail 30 drops-vpn ({type(exc).__name__})") from None
        try:
            home = await self._exit("")
        except Exception:
            home = {}
        where = f"{tunnel['ip']} ({tunnel['country'] or 'country unknown'})"
        if home.get("ip") == tunnel["ip"]:
            raise ValueError(f"The tunnel answers, but it uses your normal address, {where}. The VPN isn't hiding anything.")
        return f"Working. The farmer goes out through {where}, not your home connection."
