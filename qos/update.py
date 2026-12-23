"""拉取行情和财报。中断或限流后重跑只补没拿到的；失败按原因汇总。

“已是最新”按（基准最后一个交易日, 年数）判断：出了新的交易日就整段重拉，
因为复权价会随分红拆股整段变化。
"""
from collections import Counter
from datetime import date, timedelta

from .data import prices, sec, sp500

# 连续这么多只因限流、服务器或网络出错而失败就停下：多半不是个别股票的问题，过一会儿重跑即可接着来。
MAX_STREAK = 5


def _status(exc):
    return getattr(exc, "code", None)


def _systemic(exc):
    code = _status(exc)
    return isinstance(exc, OSError) and (code is None or code == 429 or code >= 500)


def _reason(exc):
    code = _status(exc)
    return "限流（429）" if code == 429 else "HTTP %s" % code if code else str(exc)


class Job:
    def __init__(self, store, years, fundamentals, force):
        self.store, self.years, self.force = store, years, force
        self.done = {} if force else store.get("fetched", {})
        self.industry = store.get("industry", {})
        self.names = store.get("sp500_names", {})
        self.cik = self._ticker_map() if fundamentals else None
        self.asof = None

    def _ticker_map(self):
        try:
            mapping = sec.ticker_map()
        except OSError as exc:  # SEC 偶尔整段拒绝；代码和 CIK 的对应很少变，用上次的
            mapping = self.store.get("cik")
            if not mapping:
                raise
            print("  SEC 代码表没拿到（%s），用上次保存的。" % exc)
            return mapping
        self.store.put("cik", mapping)
        return mapping

    def mark(self):
        return [self.asof, self.years]

    def fresh(self, symbol, kind):
        return self.done.get(symbol, {}).get(kind) == self.mark()

    def finish(self, symbol, kind):
        self.done.setdefault(symbol, {})[kind] = self.mark()
        self.store.put("fetched", self.done)  # 每只都落盘：中途打断不白干

    def benchmark(self, symbol):
        bars, splits = prices.fetch_yahoo(symbol, self.years)
        self.store.save_prices(symbol, bars, splits)
        self.asof = bars[-1].date

    def price(self, symbol, current):
        """current：现在就该有行情（固定名单，或指数在册成分）。返回是否有行情。"""
        if self.fresh(symbol, "price"):
            return self.done[symbol].get("has_bars", True)
        meta = {}
        try:
            bars, splits = prices.fetch_yahoo(symbol, self.years, meta=meta)
        except OSError as exc:
            if current or _status(exc) != 404:
                raise
            bars = []
        if not bars and current:
            raise ValueError("没有行情")
        if bars:
            self.store.save_prices(symbol, bars, splits)
            self.names[symbol] = [meta.get("longName") or meta.get("shortName"),
                                  meta.get("instrumentType")]
            self.store.put("sp500_names", self.names)
        self.done.setdefault(symbol, {})["has_bars"] = bool(bars)
        # 在册股票落后于基准（数据源没跟上）就不算拿全，下次再拉。
        if not current or bars[-1].date >= self.asof:
            self.finish(symbol, "price")
        return bool(bars)

    def facts(self, symbol, current):
        if self.cik is None or self.fresh(symbol, "facts"):
            return
        if symbol not in self.cik:
            print("  %s 在 SEC 没有记录" % symbol)
        else:
            number = self.cik[symbol]
            try:
                self.store.save_facts(symbol, sec.fetch_facts(number))
            except OSError as exc:  # 已离开指数的公司可能撤了财报记录，会在报告里列为没财报
                if current or _status(exc) != 404:
                    raise
            try:
                self.industry[symbol] = sec.fetch_industry(number)
                self.store.put("industry", self.industry)
            except OSError as exc:  # 只影响行业上限；旧分类保留
                print("  %s 行业分类没拿到：%s" % (symbol, exc))
        self.finish(symbol, "facts")


def _pull(job, symbols, current, progress):
    """逐只拉取，返回 {代码: 原因}。限流太久就提前停。"""
    failed, streak = {}, 0
    for i, symbol in enumerate(symbols, 1):
        if streak >= MAX_STREAK:
            failed[symbol] = "没试（连续出错后停下）"
            continue
        try:
            if job.price(symbol, symbol in current):
                job.facts(symbol, symbol in current)
            streak = 0
        except Exception as exc:  # 单只失败不影响其他，最后汇总
            failed[symbol] = _reason(exc)
            streak = streak + 1 if _systemic(exc) else 0
            print("  %s ✗ %s" % (symbol, failed[symbol]))
        if progress and (i % 50 == 0 or i == len(symbols)):
            print("  %d / %d" % (i, len(symbols)), flush=True)
    return failed


def forget(store, symbol):
    """行情被别的来源覆盖（import）后，下次 update 要重新拉。"""
    done = store.get("fetched", {})
    if done.pop(symbol, None):
        store.put("fetched", done)


def pull(job, symbols, current, progress=False):
    skipped = sum(1 for s in symbols if job.fresh(s, "price")
                  and (job.cik is None or job.fresh(s, "facts")))
    if skipped:
        print("  %d 只已是最新，跳过（--force 重拉）" % skipped)
    failed = _pull(job, symbols, current, progress)
    if failed and not any("没试" in r for r in failed.values()):
        print("  重试失败的 %d 只" % len(failed))
        failed = _pull(job, list(failed), current, False)
    return failed


def raise_failures(failed):
    if not failed:
        return
    groups = Counter(failed.values())
    raise ValueError("更新失败 %d 只：%s（%s）。已拿到的保留，重跑 update 只补这些；出计划前请补齐。" % (
        len(failed), " ".join(sorted(failed)),
        "，".join("%s %d" % kv for kv in groups.most_common())))


def fixed(store, universe, benchmark, years, fundamentals, force=False):
    job = Job(store, years, fundamentals, force)
    job.benchmark(benchmark)
    failed = pull(job, universe, set(universe))
    print("  拿到 %d / %d 只" % (len(universe) - len(failed), len(universe)))
    raise_failures(failed)


def index(store, benchmark, years, fundamentals, force=False):
    """成分表 → 每家公司的行情和财报。已离开指数又查不到的记为缺失；在册的查不到算失败。"""
    chains = sp500.parse(*sp500.download())
    since = (date.today() - timedelta(days=365 * years)).isoformat()
    if len(chains) > 100:  # 测试用的小数据不查总数
        sp500.check_current(chains)
    chains = [c for c in chains if not c["spans"][-1][1] or c["spans"][-1][1] > since]
    job = Job(store, years, fundamentals, force)
    job.benchmark(benchmark)
    symbols = sorted({c["symbol"] for c in chains})
    current = {c["symbol"] for c in chains if not c["spans"][-1][1]}
    failed = pull(job, symbols, current, progress=True)
    for c in chains:
        c["ok"] = c["symbol"] in job.names and sp500.same_company(c, *job.names[c["symbol"]])
    store.put("sp500", {"chains": chains})
    lost = [c for c in chains if not c["ok"]]
    print("指数成分 %d 家，其中 %d 家没有可用行情（退市，或代码已换主人）。" % (len(chains), len(lost)))
    raise_failures(failed)
