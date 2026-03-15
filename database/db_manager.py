"""
supplier_crawler/database/db_manager.py
MySQL 数据库管理模块
"""
import json
import logging
from contextlib import contextmanager
from datetime import datetime
from typing import Optional

import mysql.connector
from mysql.connector import pooling

logger = logging.getLogger(__name__)

SCHEMA_SQL = [
    """
    CREATE TABLE IF NOT EXISTS suppliers (
        id            INT AUTO_INCREMENT PRIMARY KEY,
        name          VARCHAR(100) NOT NULL UNIQUE,
        base_url      VARCHAR(500) NOT NULL,
        list_url      VARCHAR(500) NOT NULL,
        selectors     JSON         DEFAULT NULL,
        use_js        TINYINT(1)   DEFAULT 0,
        use_chrome_cookies TINYINT(1) DEFAULT 0,
        request_delay FLOAT        DEFAULT 1.5,
        cron_expr     VARCHAR(50)  DEFAULT '0 2 * * *',
        price_adjustment FLOAT DEFAULT 0,
        is_active     TINYINT(1)   DEFAULT 1,
        created_at    DATETIME     DEFAULT CURRENT_TIMESTAMP,
        updated_at    DATETIME     DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
        INDEX idx_active (is_active)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
    """,
    """
    CREATE TABLE IF NOT EXISTS products (
        id            BIGINT AUTO_INCREMENT PRIMARY KEY,
        supplier_id   INT          NOT NULL,
        name          VARCHAR(300) NOT NULL,
        sku           VARCHAR(100) DEFAULT '',
        category      VARCHAR(100) DEFAULT '',
        brand         VARCHAR(100) DEFAULT '',
        price         DECIMAL(12,2) NOT NULL,
        currency      VARCHAR(10)  DEFAULT 'ARS',
        unit          VARCHAR(50)  DEFAULT '',
        stock         INT          DEFAULT NULL,
        description   TEXT,
        image_url     VARCHAR(1000) DEFAULT '',
        image_local   VARCHAR(500)  DEFAULT '',
        product_url   VARCHAR(1000) DEFAULT NULL,
        is_available  TINYINT(1)   DEFAULT 1,
        created_at    DATETIME     DEFAULT CURRENT_TIMESTAMP,
        updated_at    DATETIME     DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
        INDEX idx_supplier (supplier_id),
        INDEX idx_category (category),
        INDEX idx_price    (price),
        INDEX idx_available (is_available),
        FOREIGN KEY (supplier_id) REFERENCES suppliers(id)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
    """,
    """
    CREATE TABLE IF NOT EXISTS price_history (
        id          BIGINT AUTO_INCREMENT PRIMARY KEY,
        product_id  BIGINT        NOT NULL,
        price       DECIMAL(12,2) NOT NULL,
        recorded_at DATETIME      DEFAULT CURRENT_TIMESTAMP,
        INDEX idx_product_time (product_id, recorded_at),
        FOREIGN KEY (product_id) REFERENCES products(id)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
    """,
    """
    CREATE TABLE IF NOT EXISTS crawl_logs (
        id             INT AUTO_INCREMENT PRIMARY KEY,
        supplier_id    INT  NOT NULL,
        status         ENUM('running','success','failed','paused') DEFAULT 'running',
        pages_crawled  INT  DEFAULT 0,
        products_found INT  DEFAULT 0,
        errors         INT  DEFAULT 0,
        started_at     DATETIME DEFAULT CURRENT_TIMESTAMP,
        finished_at    DATETIME DEFAULT NULL,
        duration_sec   INT  DEFAULT NULL,
        message        TEXT DEFAULT NULL,
        INDEX idx_supplier_time (supplier_id, started_at),
        FOREIGN KEY (supplier_id) REFERENCES suppliers(id)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
    """,
]


class DatabaseManager:
    def __init__(self, host, port, user, password, database):
        self.config = dict(host=host, port=port, user=user, password=password, database=database)
        print(f"[DB] 测试连接 {host}:{port} 数据库={database} ...", flush=True)
        test_conn = mysql.connector.connect(
            host=host, port=port, user=user, password=password,
            database=database, connection_timeout=10, use_pure=True,
        )
        test_conn.close()
        print("[DB] 单连接测试通过，创建连接池...", flush=True)
        self.pool = pooling.MySQLConnectionPool(
            pool_name="crawler_pool", pool_size=5,
            **self.config,
            charset="utf8mb4",
            use_unicode=True,
            autocommit=False,
            use_pure=True,
            connection_timeout=10,
        )

    @contextmanager
    def connection(self):
        conn = self.pool.get_connection()
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def init_schema(self):
        with self.connection() as conn:
            cursor = conn.cursor()
            for stmt in SCHEMA_SQL:
                cursor.execute(stmt.strip())
        # 迁移：补充字段
        for sql in [
            "ALTER TABLE suppliers ADD COLUMN cron_expr VARCHAR(50) DEFAULT '0 2 * * *'",
            "ALTER TABLE suppliers ADD COLUMN price_adjustment FLOAT DEFAULT 0",
            "ALTER TABLE suppliers ADD COLUMN use_chrome_cookies TINYINT(1) DEFAULT 0",
            "ALTER TABLE products ADD COLUMN unit VARCHAR(50) DEFAULT ''",
        ]:
            try:
                with self.connection() as conn:
                    conn.cursor().execute(sql)
            except Exception:
                pass
        # 移除product_url UNIQUE约束
        try:
            with self.connection() as conn:
                cursor = conn.cursor()
                cursor.execute(
                    "SELECT COUNT(*) FROM information_schema.TABLE_CONSTRAINTS "
                    "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='products' "
                    "AND CONSTRAINT_NAME='product_url' AND CONSTRAINT_TYPE='UNIQUE'"
                )
                if cursor.fetchone()[0]:
                    cursor.execute("ALTER TABLE products DROP INDEX product_url")
        except Exception:
            pass
        # 迁移：加 is_new 字段
        try:
            with self.connection() as conn:
                conn.cursor().execute("ALTER TABLE products ADD COLUMN is_new TINYINT(1) DEFAULT 0")
        except Exception:
            pass
        # 迁移：加 is_missing 字段
        try:
            with self.connection() as conn:
                conn.cursor().execute("ALTER TABLE products ADD COLUMN is_missing TINYINT(1) DEFAULT 0")
        except Exception:
            pass
        logger.info("数据库初始化完成")

    # ── 供应商 ────────────────────────────────
    def upsert_supplier(self, name, base_url, list_url,
                        selectors=None, use_js=False, use_chrome_cookies=False,
                        request_delay=1.5, cron_expr="0 2 * * *", price_adjustment=0.0) -> int:
        sql = """
            INSERT INTO suppliers (name,base_url,list_url,selectors,use_js,use_chrome_cookies,
                                   request_delay,cron_expr,price_adjustment)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)
            ON DUPLICATE KEY UPDATE
                base_url=VALUES(base_url), list_url=VALUES(list_url),
                selectors=VALUES(selectors), use_js=VALUES(use_js),
                use_chrome_cookies=VALUES(use_chrome_cookies),
                request_delay=VALUES(request_delay), cron_expr=VALUES(cron_expr),
                price_adjustment=VALUES(price_adjustment)
        """
        with self.connection() as conn:
            cursor = conn.cursor()
            cursor.execute(sql, (
                name, base_url, list_url,
                json.dumps(selectors, ensure_ascii=False) if selectors else None,
                int(use_js), int(use_chrome_cookies), request_delay, cron_expr, price_adjustment
            ))
            sid = cursor.lastrowid
        return sid if sid else self._get_supplier_id(name)

    def _get_supplier_id(self, name) -> int:
        with self.connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT id FROM suppliers WHERE name=%s", (name,))
            row = cursor.fetchone()
            return row[0] if row else 0

    def get_all_suppliers(self) -> list:
        with self.connection() as conn:
            cursor = conn.cursor(dictionary=True)
            cursor.execute("""
                SELECT s.*,
                    (SELECT COUNT(*) FROM products p WHERE p.supplier_id=s.id AND p.is_available=1) AS product_count,
                    (SELECT MAX(cl.started_at) FROM crawl_logs cl WHERE cl.supplier_id=s.id) AS last_crawl_at
                FROM suppliers s WHERE s.is_active=1 ORDER BY s.created_at DESC
            """)
            rows = cursor.fetchall()
        for r in rows:
            if isinstance(r.get("selectors"), str):
                try: r["selectors"] = json.loads(r["selectors"])
                except: r["selectors"] = {}
            for f in ("created_at", "updated_at", "last_crawl_at"):
                if isinstance(r.get(f), datetime):
                    r[f] = r[f].strftime("%Y-%m-%d %H:%M:%S")
        return rows

    # ── 商品 ──────────────────────────────────
    def upsert_product(self, product) -> int:
        product_url = (product.product_url or "").strip() or None

        with self.connection() as conn:
            cursor = conn.cursor(buffered=True)
            if product_url:
                cursor.execute("SELECT id, price, category FROM products WHERE product_url=%s LIMIT 1", (product_url,))
            else:
                cursor.execute("SELECT id, price, category FROM products WHERE supplier_id=%s AND name=%s LIMIT 1",
                               (product.supplier_id, product.name[:300]))
            existing = cursor.fetchone()

            if existing:
                pid, old_price = existing[0], float(existing[1])
                existing_category = existing[2] if len(existing) > 2 else ""
                new_price = float(product.price)
                # 已有分类不覆盖（保留手动设置的分类）
                keep_category = existing_category if existing_category and existing_category.strip() else (product.category or "")
                cursor.execute(
                    """UPDATE products SET name=%s,sku=%s,description=%s,price=%s,stock=%s,
                       image_url=%s,image_local=%s,category=%s,brand=%s,unit=%s,
                       is_available=1,updated_at=NOW() WHERE id=%s""",
                    (product.name[:300], product.sku or "", (product.description or "")[:500],
                     new_price, product.stock,
                     product.image_url or "", product.image_local_path or "",
                     keep_category, product.brand or "",
                     getattr(product, 'unit', '') or "", pid)
                )
                if abs(new_price - old_price) > 0.001:
                    cursor.execute("INSERT INTO price_history (product_id,price) VALUES (%s,%s)", (pid, new_price))
            else:
                # 判断是否为原有供应商的新商品
                is_new_product = 0
                try:
                    cursor.execute("""
                        SELECT TIMESTAMPDIFF(HOUR, created_at, NOW()) > 24
                               AND (SELECT COUNT(*) FROM products WHERE supplier_id=%s AND is_available=1) > 100
                        FROM suppliers WHERE id=%s
                    """, (product.supplier_id, product.supplier_id))
                    row = cursor.fetchone()
                    if row and row[0]:
                        is_new_product = 1
                except Exception:
                    pass
                cursor.execute(
                    """INSERT INTO products
                       (supplier_id,name,sku,category,brand,price,currency,unit,
                        stock,description,image_url,image_local,product_url,is_available,is_new)
                       VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,1,%s)""",
                    (product.supplier_id, product.name[:300], product.sku or "",
                     product.category or "", product.brand or "",
                     float(product.price), product.currency or "ARS",
                     getattr(product, 'unit', '') or "",
                     product.stock, (product.description or "")[:500],
                     product.image_url or "", product.image_local_path or "", product_url,
                     is_new_product)
                )
                pid = cursor.lastrowid
                if pid:
                    cursor.execute("INSERT INTO price_history (product_id,price) VALUES (%s,%s)", (pid, float(product.price)))
        return pid or 0

    def bulk_upsert_products(self, products: list) -> int:
        count = 0
        for p in products:
            try:
                if self.upsert_product(p): count += 1
            except Exception as e:
                logger.error(f"商品入库失败 [{getattr(p,'name','?')}]: {e}")
        return count

    def mark_missing_products(self, supplier_id: int, crawled_products: list) -> int:
        """
        爬取完成后标记缺失商品。
        条件：本次爬到数量 > 数据库原有数量的80%，且商品本次未被爬到。
        返回标记数量，-1表示爬取不完整跳过。
        """
        with self.connection() as conn:
            cursor = conn.cursor(buffered=True)

            # 数据库原有商品数
            cursor.execute(
                "SELECT COUNT(*) FROM products WHERE supplier_id=%s AND is_available=1",
                (supplier_id,)
            )
            existing_count = cursor.fetchone()[0]

            if existing_count == 0:
                return 0

            crawled_count = len(crawled_products)
            ratio = crawled_count / existing_count

            # 不足80%认为爬取不完整，跳过标记
            if ratio < 0.8:
                logger.info(f"[mark_missing] supplier={supplier_id} 爬取不完整"
                            f"（本次{crawled_count}/原有{existing_count}={ratio:.1%}），跳过缺失标记")
                return -1

            # 收集本次爬到的商品标识（product_url优先，否则用name）
            crawled_urls  = set()
            crawled_names = set()
            for p in crawled_products:
                url = (getattr(p, 'product_url', '') or '').strip()
                if url:
                    crawled_urls.add(url)
                else:
                    crawled_names.add(p.name[:300])

            # 先清除该供应商的旧缺失标记
            cursor.execute(
                "UPDATE products SET is_missing=0 WHERE supplier_id=%s", (supplier_id,)
            )

            # 查出该供应商所有商品
            cursor.execute(
                "SELECT id, name, product_url FROM products WHERE supplier_id=%s AND is_available=1",
                (supplier_id,)
            )
            rows = cursor.fetchall()

            missing_ids = []
            for row in rows:
                pid, name, purl = row[0], row[1], row[2] or ''
                if purl:
                    if purl not in crawled_urls:
                        missing_ids.append(pid)
                else:
                    if name not in crawled_names:
                        missing_ids.append(pid)

            if missing_ids:
                placeholders = ','.join(['%s'] * len(missing_ids))
                cursor.execute(
                    f"UPDATE products SET is_missing=1 WHERE id IN ({placeholders})",
                    missing_ids
                )

            logger.info(f"[mark_missing] supplier={supplier_id} "
                        f"本次{crawled_count}/原有{existing_count}={ratio:.1%}，"
                        f"标记缺失{len(missing_ids)}条")
            return len(missing_ids)

    def get_products(self, supplier_id=None, category=None, category_prefix=None,
                     no_category=False, keyword=None, page=1, page_size=20) -> dict:
        conditions = ["p.is_available=1"]
        params = []
        if supplier_id:    conditions.append("p.supplier_id=%s"); params.append(supplier_id)
        if no_category:
            conditions.append("(p.category IS NULL OR p.category='')")
        elif category and category.strip() and category != '__none__':
            cat = category.strip()
            if ' > ' in cat:
                conditions.append("p.category=%s"); params.append(cat)
            else:
                conditions.append("p.category LIKE %s"); params.append(cat + " > %")
        elif category_prefix and category_prefix.strip():
            conditions.append("p.category LIKE %s"); params.append(category_prefix.strip() + " > %")
        if keyword:        conditions.append("p.name LIKE %s");   params.append(f"%{keyword}%")
        where = "WHERE " + " AND ".join(conditions)
        offset = (page - 1) * page_size
        with self.connection() as conn:
            cursor = conn.cursor(dictionary=True)
            cursor.execute(f"SELECT COUNT(*) as total FROM products p {where}", params)
            total = cursor.fetchone()["total"]
            cursor.execute(
                f"""SELECT p.*, s.name as supplier_name
                    FROM products p JOIN suppliers s ON p.supplier_id=s.id
                    {where} ORDER BY p.updated_at DESC LIMIT %s OFFSET %s""",
                params + [page_size, offset]
            )
            rows = cursor.fetchall()
        for r in rows:
            for f in ("created_at", "updated_at"):
                if isinstance(r.get(f), datetime): r[f] = r[f].strftime("%Y-%m-%d %H:%M:%S")
        return {"total": total, "page": page, "page_size": page_size, "data": rows}

    def get_product(self, product_id: int):
        with self.connection() as conn:
            cursor = conn.cursor(dictionary=True)
            cursor.execute(
                "SELECT p.*, s.name as supplier_name FROM products p JOIN suppliers s ON p.supplier_id=s.id WHERE p.id=%s",
                (product_id,)
            )
            r = cursor.fetchone()
        if r:
            for f in ("created_at", "updated_at"):
                if isinstance(r.get(f), datetime): r[f] = r[f].strftime("%Y-%m-%d %H:%M:%S")
        return r

    def get_price_history(self, product_id: int, days: int = 30) -> list:
        with self.connection() as conn:
            cursor = conn.cursor(dictionary=True)
            cursor.execute(
                "SELECT price, recorded_at FROM price_history "
                "WHERE product_id=%s AND recorded_at >= DATE_SUB(NOW(), INTERVAL %s DAY) ORDER BY recorded_at",
                (product_id, days)
            )
            rows = cursor.fetchall()
        for r in rows:
            if isinstance(r.get("recorded_at"), datetime): r["recorded_at"] = r["recorded_at"].strftime("%Y-%m-%d %H:%M:%S")
        return rows

    def get_dashboard_stats(self) -> dict:
        with self.connection() as conn:
            cursor = conn.cursor(dictionary=True)
            cursor.execute("SELECT COUNT(*) as cnt FROM suppliers WHERE is_active=1")
            suppliers = cursor.fetchone()["cnt"]
            cursor.execute("SELECT COUNT(*) as cnt FROM products WHERE is_available=1")
            products = cursor.fetchone()["cnt"]
            cursor.execute("SELECT COUNT(*) as cnt FROM crawl_logs WHERE DATE(started_at)=CURDATE()")
            tasks_today = cursor.fetchone()["cnt"]
            cursor.execute("SELECT COUNT(*) as cnt FROM crawl_logs WHERE status='running'")
            running = cursor.fetchone()["cnt"]
            cursor.execute("""
                SELECT s.name, COUNT(p.id) as count
                FROM suppliers s LEFT JOIN products p ON s.id=p.supplier_id AND p.is_available=1
                WHERE s.is_active=1 GROUP BY s.id, s.name ORDER BY count DESC
            """)
            by_supplier = cursor.fetchall()
        return {"suppliers": suppliers, "products": products,
                "tasks_today": tasks_today, "running_tasks": running, "by_supplier": by_supplier}

    def create_crawl_log(self, supplier_id: int) -> int:
        with self.connection() as conn:
            cursor = conn.cursor()
            cursor.execute("INSERT INTO crawl_logs (supplier_id,status) VALUES (%s,'running')", (supplier_id,))
            return cursor.lastrowid

    def update_crawl_log_progress(self, log_id: int, pages: int, products: int, errors: int):
        with self.connection() as conn:
            cursor = conn.cursor()
            cursor.execute("UPDATE crawl_logs SET pages_crawled=%s,products_found=%s,errors=%s WHERE id=%s",
                           (pages, products, errors, log_id))

    def finish_crawl_log(self, log_id: int, status: str, pages: int, products: int, errors: int, msg: str = ""):
        with self.connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                UPDATE crawl_logs SET status=%s,pages_crawled=%s,products_found=%s,errors=%s,
                    finished_at=NOW(), duration_sec=TIMESTAMPDIFF(SECOND,started_at,NOW()), message=%s
                WHERE id=%s
            """, (status, pages, products, errors, (msg or "")[:500], log_id))

    def get_crawl_logs(self, supplier_id: int = None, limit: int = 20) -> list:
        conditions = []
        params = []
        if supplier_id: conditions.append("cl.supplier_id=%s"); params.append(supplier_id)
        where = ("WHERE " + " AND ".join(conditions)) if conditions else ""
        with self.connection() as conn:
            cursor = conn.cursor(dictionary=True)
            cursor.execute(
                f"""SELECT cl.*, s.name as supplier_name
                    FROM crawl_logs cl JOIN suppliers s ON cl.supplier_id=s.id
                    {where} ORDER BY cl.started_at DESC LIMIT %s""",
                params + [limit]
            )
            rows = cursor.fetchall()
        for r in rows:
            for f in ("started_at", "finished_at"):
                if isinstance(r.get(f), datetime): r[f] = r[f].strftime("%Y-%m-%d %H:%M:%S")
        return rows
