"""轻量滑动窗口限流器：按 FastAPI 应用实例隔离状态，不引入额外缓存依赖。"""

import asyncio
from collections import deque
from collections.abc import Sequence
import ipaddress
from time import monotonic

from fastapi import HTTPException, Request

from app.core.config import settings

IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address
IPNetwork = ipaddress.IPv4Network | ipaddress.IPv6Network


class SlidingWindowRateLimiter:
    """进程内异步滑动时间窗限流器。"""

    def __init__(self, *, max_keys: int = 4096) -> None:
        self._max_keys = max_keys
        self._buckets: dict[str, deque[float]] = {}
        self._lock = asyncio.Lock()

    async def check(self, key: str, *, limit: int, window_seconds: int = 60) -> int:
        """记录一次访问；超限返回需等待秒数（>=1），未超限返回 0。"""
        if limit <= 0:
            return 0
        now = monotonic()
        cutoff = now - window_seconds
        async with self._lock:
            self._evict_if_needed(cutoff)
            hits = self._buckets.get(key)
            if hits is None:
                hits = deque()
                self._buckets[key] = hits
            while hits and hits[0] <= cutoff:
                hits.popleft()
            if len(hits) >= limit:
                retry_after = max(1, int(hits[0] + window_seconds - now) + 1)
                return retry_after
            hits.append(now)
            return 0

    def _evict_if_needed(self, cutoff: float) -> None:
        if len(self._buckets) < self._max_keys:
            return
        stale_keys = [
            key
            for key, hits in self._buckets.items()
            if not hits or hits[-1] <= cutoff
        ]
        for key in stale_keys:
            self._buckets.pop(key, None)


def _parse_ip(raw: str) -> IPAddress | None:
    candidate = raw.strip()
    if not candidate:
        return None
    if candidate.startswith("[") and "]" in candidate:
        candidate = candidate[1 : candidate.index("]")]
    if "%" in candidate:
        candidate = candidate.split("%", 1)[0]
    try:
        return ipaddress.ip_address(candidate)
    except ValueError:
        return None


def _trusted_networks(entries: Sequence[str]) -> tuple[IPNetwork, ...]:
    networks: list[IPNetwork] = []
    for entry in entries:
        text = str(entry).strip()
        if not text:
            continue
        try:
            networks.append(ipaddress.ip_network(text, strict=False))
        except ValueError:
            continue
    return tuple(networks)


def _is_trusted_proxy(ip: IPAddress, networks: Sequence[IPNetwork]) -> bool:
    return any(ip in network for network in networks)


def client_ip_from_request(request: Request | None) -> str:
    if request is None:
        return "unknown"
    client = getattr(request, "client", None)
    host_raw = getattr(client, "host", None)
    peer_host = str(host_raw).strip() if host_raw else ""
    peer_ip = _parse_ip(peer_host)
    trusted = _trusted_networks(getattr(settings.rate_limit, "trusted_proxies", ()) or ())

    # 仅当直连来源命中可信反向代理网段时，才从代理转发头由右向左剥离可信跳提取客户端 IP。
    if peer_ip is not None and trusted and _is_trusted_proxy(peer_ip, trusted):
        headers = request.headers
        forwarded = headers.get("x-forwarded-for") if headers else None
        if forwarded:
            chain = [ip for part in forwarded.split(",") if (ip := _parse_ip(part)) is not None]
            for ip in reversed(chain):
                if not _is_trusted_proxy(ip, trusted):
                    return str(ip)
        real_ip_raw = headers.get("x-real-ip") if headers else None
        if real_ip_raw:
            real_ip = _parse_ip(real_ip_raw)
            if real_ip is not None and not _is_trusted_proxy(real_ip, trusted):
                return str(real_ip)
        return str(peer_ip)

    if peer_ip is not None:
        return str(peer_ip)
    return peer_host or "unknown"


def get_rate_limiter(request: Request) -> SlidingWindowRateLimiter:
    limiter = getattr(request.app.state, "rate_limiter", None)
    if not isinstance(limiter, SlidingWindowRateLimiter):
        limiter = SlidingWindowRateLimiter()
        request.app.state.rate_limiter = limiter
    return limiter


async def enforce_rate_limit(
    request: Request,
    bucket: str,
    *,
    limit: int,
    window_seconds: int = 60,
    detail: str = "请求过于频繁，请稍后再试",
) -> None:
    if not settings.rate_limit.enabled:
        return
    retry_after = await get_rate_limiter(request).check(
        bucket, limit=limit, window_seconds=window_seconds
    )
    if retry_after > 0:
        raise HTTPException(
            status_code=429,
            detail=detail,
            headers={"Retry-After": str(retry_after)},
        )
