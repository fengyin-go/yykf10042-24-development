"""Durable module records; a write transaction holds its snapshot through validation.

除了单模块的 ``edit`` 上下文，工作流还需要在一次事务里同时改写
信号案例、通信记录与拆检单等多个集合，因此提供 ``transaction`` 与
``Transaction``：事务内对各集合的改写在提交时统一 upsert 到 sqlite。
"""

from contextlib import closing, contextmanager
from contextvars import ContextVar
import json
import os
from pathlib import Path
import sqlite3
from typing import Any

from app.seed import SEED_ROWS


class Transaction:
    """一次 ``BEGIN IMMEDIATE`` 事务内的多模块记录容器。"""

    def __init__(self, db: sqlite3.Connection):
        self.db = db
        self._records: dict[str, list[dict[str, Any]]] = {}

    def rows(self, module: str) -> list[dict[str, Any]]:
        if module not in self._records:
            row = self.db.execute(
                "SELECT records FROM modules WHERE name=?", (module,)
            ).fetchone()
            self._records[module] = json.loads(row[0]) if row else []
        return self._records[module]

    def find(self, module: str, entry_id: int) -> dict[str, Any] | None:
        return next((row for row in self.rows(module) if row.get("id") == entry_id), None)

    def persist(self) -> None:
        for name, rows in self._records.items():
            self.db.execute(
                "INSERT INTO modules (name, records) VALUES (?, ?) "
                "ON CONFLICT(name) DO UPDATE SET records=excluded.records",
                (name, json.dumps(rows, ensure_ascii=False)),
            )


class Store:
    def __init__(self):
        self.path = Path(os.environ.get("WORKBENCH_DB", "runtime/workbench.sqlite3"))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.active = ContextVar("workbench_transaction", default=None)
        with closing(self.connect()) as db, db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS modules (name TEXT PRIMARY KEY, records TEXT NOT NULL)"
            )
            db.executemany(
                "INSERT OR IGNORE INTO modules VALUES (?,?)",
                [
                    (name, json.dumps(rows, ensure_ascii=False))
                    for name, rows in SEED_ROWS.items()
                ],
            )

    def connect(self):
        return sqlite3.connect(self.path, timeout=10)

    @contextmanager
    def transaction(self, *modules: str):
        """打开写事务；事务内通过 ``tx.rows(module)`` 读取/改写各集合，退出时统一提交。"""
        with closing(self.connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            tx = Transaction(db)
            for module in modules:
                tx.rows(module)
            token = self.active.set(tx)
            try:
                yield tx
                tx.persist()
                db.commit()
            except Exception:
                db.rollback()
                raise
            finally:
                self.active.reset(token)

    @contextmanager
    def edit(self, module: str):
        """单模块写上下文，保持基类服务的原有用法。"""
        with self.transaction(module) as tx:
            yield tx

    @staticmethod
    def read(db, module):
        row = db.execute(
            "SELECT records FROM modules WHERE name=?", (module,)
        ).fetchone()
        return json.loads(row[0]) if row else []

    def module_names(self):
        return sorted(SEED_ROWS)

    def rows(self, module: str) -> list[dict[str, Any]]:
        active = self.active.get()
        if isinstance(active, Transaction):
            return active.rows(module)
        with closing(self.connect()) as db:
            return self.read(db, module)

    def find(self, module: str, entry_id: int) -> dict[str, Any] | None:
        return next((row for row in self.rows(module) if row["id"] == entry_id), None)

    def overview(self):
        # 概览只展示注册了领域服务的业务模块；signal_cases 等内部台账不在看板出现。
        try:
            from app.services import SERVICES

            business_keys = set(SERVICES)
        except Exception:  # pragma: no cover - 导入期兜底
            business_keys = set(SEED_ROWS)
        with closing(self.connect()) as db:
            modules = []
            for key, encoded in db.execute(
                "SELECT name, records FROM modules ORDER BY name"
            ):
                if key not in business_keys:
                    continue
                rows = json.loads(encoded)
                modules.append(
                    dict(
                        name=key,
                        created=len(rows),
                        pending=sum(bool(r.get("pending")) for r in rows),
                        abnormal=sum(bool(r.get("abnormal")) for r in rows),
                    )
                )
        cards = [{"label": "业务模块", "value": len(modules)}]
        for field, label in [
            ("created", "记录总数"),
            ("pending", "待处理"),
            ("abnormal", "异常量"),
        ]:
            cards.append({"label": label, "value": sum(row[field] for row in modules)})
        return {"cards": cards, "modules": modules}


store = Store()
