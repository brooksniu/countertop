"""Who may talk to the server: this machine, or a signed-in user behind Cloudflare Access."""

from __future__ import annotations

import asyncio
import re

import jwt
from aiohttp import web

from .config import Store

LOCAL_HOSTS = {"localhost", "127.0.0.1", "[::1]"}
PROXY = ("cf-", "x-forwarded-", "forwarded", "x-real-ip")
TEAM = re.compile(r"[a-z0-9-]+\.cloudflareaccess\.com")


def host_of(value: str) -> str:
    """The host name in a Host header, without its port."""
    value = value.lower()
    if value.startswith("["):
        return value[: value.find("]") + 1]
    return value.partition(":")[0]


class Access:
    def __init__(self, store: Store, port: int):
        self.store, self.port = store, port
        self.keys: dict[str, jwt.PyJWKClient] = {}

    @staticmethod
    def through_proxy(request: web.Request) -> bool:
        # Any other proxy than Cloudflare is never let in, as nobody was asked to sign in there.
        return any(name.lower().startswith(PROXY) for name in request.headers)

    def is_remote(self, request: web.Request) -> bool:
        host = host_of(request.headers.get("Host", ""))
        return host not in LOCAL_HOSTS or self.through_proxy(request)

    async def check(self, request: web.Request) -> None:
        """Raise unless this request may continue."""
        host = host_of(request.headers.get("Host", ""))
        settings = self.store.settings()
        public = settings["public_hostname"].lower()
        remote = self.through_proxy(request)
        if host in LOCAL_HOSTS and not remote:
            allowed = {f"http://{name}:{self.port}" for name in LOCAL_HOSTS}
        elif public and host == public:
            await self.verify(request, settings)
            allowed = {f"https://{public}"}
        else:
            raise web.HTTPForbidden(
                text="This address is not set up for the dashboard. Open it on the machine itself"
                " and enter the public hostname under Settings, Remote access."
            )
        # Browsers name the page a request comes from. Other sites must not reach the terminals.
        origin = request.headers.get("Origin")
        changes = request.method not in ("GET", "HEAD") or "Upgrade" in request.headers
        if changes and origin is not None and origin.lower() not in allowed:
            raise web.HTTPForbidden(text="Requests from other websites are not allowed.")
        if (
            changes
            and origin is None
            and request.headers.get("Sec-Fetch-Site", "none")
            not in (
                "same-origin",
                "none",
            )
        ):
            raise web.HTTPForbidden(text="Requests from other websites are not allowed.")

    async def verify(self, request: web.Request, settings: dict) -> None:
        team, audience = settings["access_team_domain"].lower(), settings["access_audience"]
        if not TEAM.fullmatch(team) or not audience:
            raise web.HTTPForbidden(
                text="Remote access is off until Cloudflare Access is set up under Settings."
            )
        token = request.headers.get("Cf-Access-Jwt-Assertion", "")
        if not token:
            raise web.HTTPForbidden(text="This request did not come through Cloudflare Access.")
        client = self.keys.get(team)
        if client is None:
            url = f"https://{team}/cdn-cgi/access/certs"
            client = self.keys[team] = jwt.PyJWKClient(url, cache_keys=True, timeout=10)
        try:
            key = await asyncio.to_thread(client.get_signing_key_from_jwt, token)
            jwt.decode(
                token,
                key.key,
                algorithms=["RS256"],
                audience=audience,
                issuer=f"https://{team}",
                options={"require": ["exp", "iat", "iss", "aud"]},
            )
        except jwt.PyJWTError as error:
            raise web.HTTPForbidden(
                text="Your Cloudflare sign-in could not be verified."
            ) from error
