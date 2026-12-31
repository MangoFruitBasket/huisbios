from __future__ import annotations

from typing import Any

import httpx

from .base import ConnectorError, Unreachable


class Api:
    """Small HTTP helper that turns failures into useful sentences."""

    def __init__(self, label: str, url: str, headers: dict | None = None,
                 auth: tuple[str, str] | None = None, transport: httpx.AsyncBaseTransport | None = None):
        self.label = label
        # trust_env off: these are apps on your own network, never go through a proxy
        self.client = httpx.AsyncClient(
            base_url=url.rstrip("/"), headers=headers, auth=auth, trust_env=False,
            timeout=httpx.Timeout(20, connect=5), transport=transport)

    async def call(self, method: str, path: str, *, timeout: float | None = None, **kw: Any) -> Any:
        if timeout:
            kw["timeout"] = httpx.Timeout(timeout, connect=5)
        try:
            r = await self.client.request(method, path, **kw)
        except httpx.TimeoutException:
            raise Unreachable(f"{self.label} did not answer in time.") from None
        except (httpx.HTTPError, httpx.InvalidURL):
            raise Unreachable(f"Can't reach {self.label}. Check the address and that it is running.") from None
        if r.status_code in (401, 403):
            raise ConnectorError(f"{self.label} rejected the login details. Check them in Settings.")
        if r.is_redirect:
            raise ConnectorError(f"{self.label} redirected the request. If it uses a URL base, add it to the address.")
        if r.status_code >= 400:
            raise ConnectorError(f"{self.label}: {self._reason(r)}")
        if not r.content:
            return None
        try:
            return r.json()
        except ValueError:
            if method != "GET":
                return None
            raise ConnectorError(f"{self.label} sent a web page instead of data. Check the address.") from None

    @staticmethod
    def _reason(r: httpx.Response) -> str:
        try:
            body = r.json()
        except ValueError:
            body = None
        if isinstance(body, list) and body and isinstance(body[0], dict):
            found = [b["errorMessage"] for b in body if b.get("errorMessage")]
            if found:
                return " ".join(found)[:300]
        if isinstance(body, dict) and body.get("message"):
            return str(body["message"])[:300]
        return f"error {r.status_code}"

    async def close(self) -> None:
        await self.client.aclose()
