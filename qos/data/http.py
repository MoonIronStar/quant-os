"""带节流和退避的 GET：被限流（429）时按节奏重试，不无限打。"""
import time
import urllib.request

# 第几次重试前等多少秒。限流多数是偶发的，先短等几次，仍不行再拉长。
WAITS = (1, 3, 8, 20, 45, 90)
RETRY_AFTER_CAP = 120
_last = {}


def _throttle(host, gap):
    wait = _last.get(host, -gap) + gap - time.monotonic()
    if wait > 0:
        time.sleep(wait)
    _last[host] = time.monotonic()


def _retry_after(exc):
    try:
        return min(RETRY_AFTER_CAP, max(0, int(exc.headers.get("Retry-After"))))
    except (AttributeError, TypeError, ValueError):
        return 0


def fetch(req, gap=0.0, timeout=30, waits=WAITS):
    """返回 (响应体, Content-Encoding)。404 等客户端错误立刻抛出。"""
    for attempt in range(len(waits) + 1):
        _throttle(req.host, gap)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read(), resp.headers.get("Content-Encoding")
        except OSError as exc:
            code = getattr(exc, "code", None)
            permanent = code is not None and 400 <= code < 500 and code != 429
            if permanent or attempt == len(waits):
                raise
            time.sleep(max(waits[attempt], _retry_after(exc)))
