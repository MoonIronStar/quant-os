"""SQLite 存储：行情、拆股、财报事实、账户状态、计划。"""
import json
import sqlite3
import weakref
from collections import namedtuple

Bar = namedtuple("Bar", "date open high low close volume adj")  # open..close 只做过拆股调整

SCHEMA = """
CREATE TABLE IF NOT EXISTS prices(symbol TEXT, date TEXT, open REAL, high REAL, low REAL,
  close REAL, volume REAL, adj REAL, PRIMARY KEY(symbol, date));
CREATE TABLE IF NOT EXISTS splits(symbol TEXT, date TEXT, ratio REAL, PRIMARY KEY(symbol, date));
CREATE TABLE IF NOT EXISTS facts(symbol TEXT, metric TEXT, start TEXT, end TEXT, filed TEXT,
  val REAL, PRIMARY KEY(symbol, metric, start, end, filed));
CREATE TABLE IF NOT EXISTS state(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS plans(id INTEGER PRIMARY KEY, asof TEXT, status TEXT, actions TEXT);
"""


class Store:
    def __init__(self, path):
        self.db = sqlite3.connect(str(path))
        self.close = weakref.finalize(self, self.db.close)  # 不显式关，回收时也会关
        self.db.executescript(SCHEMA)

    def save_prices(self, symbol, bars, splits=()):
        """整段覆盖：复权价会随分红拆股改变，不能只追加。"""
        if not bars:
            raise ValueError("%s 没有行情，保留原数据" % symbol)
        with self.db:
            self.db.execute("DELETE FROM prices WHERE symbol=?", (symbol,))
            self.db.execute("DELETE FROM splits WHERE symbol=?", (symbol,))
            self.db.executemany("INSERT INTO prices VALUES(?,?,?,?,?,?,?,?)",
                                [(symbol,) + tuple(b) for b in bars])
            self.db.executemany("INSERT INTO splits VALUES(?,?,?)",
                                [(symbol, d, r) for d, r in splits])

    def bars(self, symbol):
        rows = self.db.execute(
            "SELECT date,open,high,low,close,volume,adj FROM prices WHERE symbol=? ORDER BY date",
            (symbol,))
        return [Bar(*r) for r in rows]

    def splits(self, symbol):
        return list(self.db.execute(
            "SELECT date,ratio FROM splits WHERE symbol=? ORDER BY date", (symbol,)))

    def save_facts(self, symbol, facts):
        with self.db:
            self.db.execute("DELETE FROM facts WHERE symbol=?", (symbol,))
            self.db.executemany(
                "INSERT OR REPLACE INTO facts VALUES(?,?,?,?,?,?)",
                [(symbol, f["metric"], f["start"], f["end"], f["filed"], f["val"]) for f in facts])

    def facts(self, symbol):
        cur = self.db.execute(
            "SELECT metric,start,end,filed,val FROM facts WHERE symbol=? ORDER BY filed", (symbol,))
        cols = [c[0] for c in cur.description]
        return [dict(zip(cols, r)) for r in cur]

    def get(self, key, default=None):
        row = self.db.execute("SELECT value FROM state WHERE key=?", (key,)).fetchone()
        return json.loads(row[0]) if row else default

    def put(self, key, value):
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO state VALUES(?,?)",
                            (key, json.dumps(value, ensure_ascii=False)))

    def add_plan(self, asof, actions):
        with self.db:
            self.db.execute("UPDATE plans SET status='expired' WHERE status='pending'")
            cur = self.db.execute("INSERT INTO plans(asof,status,actions) VALUES(?,?,?)",
                                  (asof, "pending", json.dumps(actions, ensure_ascii=False)))
        return cur.lastrowid

    def plan(self, plan_id):
        row = self.db.execute("SELECT id,asof,status,actions FROM plans WHERE id=?",
                              (plan_id,)).fetchone()
        return None if not row else dict(id=row[0], asof=row[1], status=row[2],
                                         actions=json.loads(row[3]))

    def plans(self):
        ids = [r[0] for r in self.db.execute("SELECT id FROM plans ORDER BY id")]
        return [self.plan(i) for i in ids]

    def set_plan_status(self, plan_id, status):
        with self.db:
            self.db.execute("UPDATE plans SET status=? WHERE id=?", (status, plan_id))
