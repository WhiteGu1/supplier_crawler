"""
supplier_crawler/api/main.py
FastAPI 后端 API
"""
import asyncio
import json
import logging
from datetime import datetime
from typing import Optional, List

from fastapi import FastAPI, HTTPException, BackgroundTasks, UploadFile, File, Form
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from pydantic import BaseModel

import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
from database.db_manager import DatabaseManager
from crawler.scheduler import CrawlerScheduler

logging.basicConfig(
    level=logging.DEBUG,
    format="%(asctime)s [%(levelname)s] %(name)s - %(message)s",
    handlers=[
        logging.StreamHandler(),
        logging.FileHandler("crawler.log", encoding="utf-8"),
    ]
)
logger = logging.getLogger(__name__)

# 压制底层库的噪音日志
for _noisy in ("pdfminer", "pdfplumber", "PIL", "urllib3", "asyncio", "multipart"):
    logging.getLogger(_noisy).setLevel(logging.WARNING)

app = FastAPI(title="供应商爬虫管理系统", version="2.0.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"], allow_methods=["*"], allow_headers=["*"],
)

from fastapi.staticfiles import StaticFiles
import os
images_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "images")
app.mount("/images", StaticFiles(directory=images_dir), name="images")

db: DatabaseManager = None
scheduler: CrawlerScheduler = None


# ── Pydantic 模型 ────────────────────────────────────────────
class SupplierCreate(BaseModel):
    name: str
    base_url: str
    list_url: str
    selectors: Optional[dict] = None
    use_js: bool = False
    use_chrome_cookies: bool = False
    request_delay: float = 1.5
    cron_expr: str = "0 2 * * *"
    price_adjustment: float = 0.0

class SupplierUpdate(BaseModel):
    name: Optional[str] = None
    base_url: Optional[str] = None
    list_url: Optional[str] = None
    selectors: Optional[dict] = None
    use_js: Optional[bool] = None
    use_chrome_cookies: Optional[bool] = None
    request_delay: Optional[float] = None
    is_active: Optional[bool] = None
    cron_expr: Optional[str] = None
    price_adjustment: Optional[float] = None

class ProductBatchDelete(BaseModel):
    ids: List[int]


# ── 仪表盘 ──────────────────────────────────────────────────
@app.get("/api/dashboard")
async def get_dashboard():
    try:
        return db.get_dashboard_stats()
    except Exception as e:
        raise HTTPException(500, str(e))


# ── 供应商 ──────────────────────────────────────────────────
@app.get("/api/suppliers")
async def list_suppliers():
    return db.get_all_suppliers()

@app.post("/api/suppliers", status_code=201)
async def create_supplier(data: SupplierCreate):
    sid = db.upsert_supplier(
        name=data.name, base_url=data.base_url, list_url=data.list_url,
        selectors=data.selectors, use_js=data.use_js,
        use_chrome_cookies=data.use_chrome_cookies,
        request_delay=data.request_delay, cron_expr=data.cron_expr,
        price_adjustment=data.price_adjustment,
    )
    scheduler.schedule_supplier(sid, data.cron_expr)
    return {"id": sid, "message": "供应商添加成功"}

@app.put("/api/suppliers/{supplier_id}")
async def update_supplier(supplier_id: int, data: SupplierUpdate):
    updates = {}
    if data.name         is not None: updates["name"]          = data.name
    if data.base_url     is not None: updates["base_url"]       = data.base_url
    if data.list_url     is not None: updates["list_url"]       = data.list_url
    if data.selectors    is not None: updates["selectors"]      = json.dumps(data.selectors, ensure_ascii=False)
    if data.use_js       is not None: updates["use_js"]         = int(data.use_js)
    if data.use_chrome_cookies is not None: updates["use_chrome_cookies"] = int(data.use_chrome_cookies)
    if data.request_delay is not None: updates["request_delay"] = data.request_delay
    if data.is_active    is not None: updates["is_active"]      = int(data.is_active)
    if data.cron_expr    is not None: updates["cron_expr"]      = data.cron_expr
    if data.price_adjustment is not None: updates["price_adjustment"] = data.price_adjustment

    if not updates:
        raise HTTPException(400, "没有要更新的字段")

    fields = ", ".join(f"{k}=%s" for k in updates)
    params = list(updates.values()) + [supplier_id]
    with db.connection() as conn:
        cursor = conn.cursor()
        cursor.execute(f"UPDATE suppliers SET {fields} WHERE id=%s", params)

    if data.cron_expr:
        scheduler.schedule_supplier(supplier_id, data.cron_expr)
    return {"message": "更新成功"}

@app.delete("/api/suppliers/{supplier_id}")
async def delete_supplier(supplier_id: int):
    with db.connection() as conn:
        cursor = conn.cursor()
        cursor.execute("UPDATE suppliers SET is_active=0 WHERE id=%s", (supplier_id,))
    return {"message": "已禁用"}


# ── 爬虫控制 ────────────────────────────────────────────────
@app.post("/api/crawl/start/{supplier_id}")
async def start_crawl(supplier_id: int):
    if supplier_id in scheduler.running_tasks:
        raise HTTPException(409, "该供应商爬虫正在运行中")
    task = asyncio.create_task(scheduler.run_supplier(supplier_id))
    scheduler.running_tasks[supplier_id] = task
    return {"message": "已启动"}

@app.post("/api/crawl/stop/{supplier_id}")
async def stop_crawl(supplier_id: int):
    task = scheduler.running_tasks.get(supplier_id)
    if task and not task.done():
        task.cancel()
        await asyncio.sleep(0.1)
    scheduler.running_tasks.pop(supplier_id, None)
    return {"message": "已停止"}

@app.post("/api/crawl/start-all")
async def start_all_crawl(background_tasks: BackgroundTasks):
    background_tasks.add_task(scheduler.run_all)
    return {"message": "全量爬取已启动"}

@app.get("/api/crawl/status")
async def crawl_status():
    # 清理已完成的任务
    done = [sid for sid, t in scheduler.running_tasks.items() if t.done()]
    for sid in done:
        scheduler.running_tasks.pop(sid, None)
    return {"running": list(scheduler.running_tasks.keys())}


# ── 日志 ────────────────────────────────────────────────────
@app.get("/api/crawl-logs")
async def get_crawl_logs(limit: int = 100):
    with db.connection() as conn:
        cursor = conn.cursor(dictionary=True)
        cursor.execute("""
            SELECT cl.*, s.name as supplier_name
            FROM crawl_logs cl JOIN suppliers s ON cl.supplier_id=s.id
            ORDER BY cl.started_at DESC LIMIT %s
        """, (limit,))
        rows = cursor.fetchall()
    for r in rows:
        for f in ("started_at", "finished_at"):
            if isinstance(r.get(f), datetime):
                r[f] = r[f].strftime("%Y-%m-%d %H:%M:%S")
    return rows


# ── 商品 ────────────────────────────────────────────────────
@app.get("/api/products")
async def list_products(
    supplier_id: Optional[int] = None,
    category: Optional[str] = None,
    category_prefix: Optional[str] = None,
    keyword: Optional[str] = None,
    page: int = 1,
    page_size: int = 20,
):
    # category=__none__ 表示筛选无分类商品
    cat = category if category and category.strip() else None
    cat_prefix = category_prefix if category_prefix and category_prefix.strip() else None
    return db.get_products(
        supplier_id=supplier_id,
        category=cat,
        category_prefix=cat_prefix,
        no_category=(cat == '__none__'),
        keyword=keyword, page=page, page_size=page_size,
    )

# 注意：分类接口必须在 {product_id} 之前声明，否则会被匹配为 product_id="categories"
@app.get("/api/products/categories")
async def get_categories(supplier_id: Optional[int] = None):
    with db.connection() as conn:
        cursor = conn.cursor(dictionary=True)
        if supplier_id:
            cursor.execute(
                "SELECT DISTINCT category FROM products WHERE supplier_id=%s AND category!='' AND is_available=1 ORDER BY category",
                (supplier_id,)
            )
        else:
            cursor.execute("SELECT DISTINCT category FROM products WHERE category!='' AND is_available=1 ORDER BY category")
        return [r["category"] for r in cursor.fetchall()]


# ── 分类CSV导入 ───────────────────────────────────────────────
@app.post("/api/products/import-categories")
async def import_categories(file: UploadFile = File(...)):
    """上传CSV，按SKU或商品名批量覆盖分类"""
    import csv, io, chardet

    content = await file.read()

    # 自动检测编码
    detected = chardet.detect(content[:4096])
    encoding = detected.get('encoding') or 'utf-8'
    try:
        text = content.decode(encoding)
    except Exception:
        text = content.decode('gbk', errors='replace')

    reader = csv.DictReader(io.StringIO(text))
    rows = list(reader)
    if not rows:
        raise HTTPException(400, "CSV文件为空")

    # 识别列头（兼容中英文）
    headers = list(rows[0].keys())
    def find_col(patterns):
        for h in headers:
            for p in patterns:
                if p.lower() in h.lower():
                    return h
        return None

    col_cat  = find_col(['分类', 'category', 'cat'])
    col_sku  = find_col(['sku', '货号', '编号', 'code'])
    col_name = find_col(['商品名称', '名称', '品名', 'name'])

    if not col_cat:
        raise HTTPException(400, f"未找到分类列，现有列头: {headers}")
    if not col_sku and not col_name:
        raise HTTPException(400, f"未找到SKU或名称列，现有列头: {headers}")

    updated = skipped = errors = 0
    with db.connection() as conn:
        cursor = conn.cursor(buffered=True)
        for row in rows:
            cat = (row.get(col_cat) or '').strip()
            sku  = (row.get(col_sku)  or '').strip() if col_sku  else ''
            name = (row.get(col_name) or '').strip() if col_name else ''

            if not cat:
                skipped += 1
                continue

            try:
                # 优先按SKU匹配，其次按名称
                if sku:
                    cursor.execute(
                        "SELECT id FROM products WHERE sku=%s AND sku!='' LIMIT 1", (sku,)
                    )
                    r = cursor.fetchone()
                    if not r and name:
                        cursor.execute(
                            "SELECT id FROM products WHERE name=%s LIMIT 1", (name,)
                        )
                        r = cursor.fetchone()
                elif name:
                    cursor.execute(
                        "SELECT id FROM products WHERE name=%s LIMIT 1", (name,)
                    )
                    r = cursor.fetchone()
                else:
                    skipped += 1
                    continue

                if r:
                    cursor.execute(
                        "UPDATE products SET category=%s, updated_at=NOW() WHERE id=%s",
                        (cat, r[0])
                    )
                    updated += 1
                else:
                    skipped += 1
            except Exception as e:
                errors += 1
                logger.error(f"分类更新失败 sku={sku} name={name}: {e}")

    return {
        "message": f"分类更新完成：更新{updated}条，跳过{skipped}条，错误{errors}条",
        "updated": updated, "skipped": skipped, "errors": errors
    }

@app.get("/api/products/new")
async def get_new_products(supplier_id: Optional[int] = None, page: int = 1, page_size: int = 20):
    """获取新商品（原有供应商最近新增的）"""
    conditions = ["p.is_available=1", "p.is_new=1"]
    params = []
    if supplier_id:
        conditions.append("p.supplier_id=%s"); params.append(supplier_id)
    where = "WHERE " + " AND ".join(conditions)
    offset = (page - 1) * page_size
    with db.connection() as conn:
        cursor = conn.cursor(dictionary=True)
        cursor.execute(f"SELECT COUNT(*) as total FROM products p {where}", params)
        total = cursor.fetchone()["total"]
        cursor.execute(
            f"""SELECT p.*, s.name as supplier_name
                FROM products p JOIN suppliers s ON p.supplier_id=s.id
                {where} ORDER BY p.created_at DESC LIMIT %s OFFSET %s""",
            params + [page_size, offset]
        )
        rows = cursor.fetchall()
    from datetime import datetime
    for r in rows:
        for f in ("created_at", "updated_at"):
            if isinstance(r.get(f), datetime): r[f] = r[f].strftime("%Y-%m-%d %H:%M:%S")
    return {"total": total, "page": page, "page_size": page_size, "data": rows}

@app.post("/api/products/new/clear")
async def clear_new_products(supplier_id: Optional[int] = None):
    """清空新商品标记"""
    with db.connection() as conn:
        cursor = conn.cursor()
        if supplier_id:
            cursor.execute("UPDATE products SET is_new=0 WHERE supplier_id=%s", (supplier_id,))
        else:
            cursor.execute("UPDATE products SET is_new=0")
    return {"message": "已清空新商品标记"}


@app.get("/api/products/missing")
async def get_missing_products(supplier_id: Optional[int] = None, page: int = 1, page_size: int = 20):
    """获取缺失商品（上次爬取中未出现的商品）"""
    conditions = ["p.is_available=1", "p.is_missing=1"]
    params = []
    if supplier_id:
        conditions.append("p.supplier_id=%s"); params.append(supplier_id)
    where = "WHERE " + " AND ".join(conditions)
    offset = (page - 1) * page_size
    with db.connection() as conn:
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
    from datetime import datetime
    for r in rows:
        for f in ("created_at", "updated_at"):
            if isinstance(r.get(f), datetime): r[f] = r[f].strftime("%Y-%m-%d %H:%M:%S")
    return {"total": total, "page": page, "page_size": page_size, "data": rows}

@app.post("/api/products/missing/clear")
async def clear_missing_products(supplier_id: Optional[int] = None):
    """清空缺失标记"""
    with db.connection() as conn:
        cursor = conn.cursor()
        if supplier_id:
            cursor.execute("UPDATE products SET is_missing=0 WHERE supplier_id=%s", (supplier_id,))
        else:
            cursor.execute("UPDATE products SET is_missing=0")
    return {"message": "已清空缺失标记"}


@app.get("/api/products/{product_id}/price-history")
async def get_price_history(product_id: int, days: int = 30):
    return db.get_price_history(product_id, days)

@app.put("/api/products/{product_id}/category")
async def update_product_category(product_id: int, data: dict):
    category = (data.get("category") or "").strip()
    with db.connection() as conn:
        cursor = conn.cursor()
        cursor.execute(
            "UPDATE products SET category=%s, updated_at=NOW() WHERE id=%s",
            (category, product_id)
        )
    return {"message": "分类已更新"}


@app.delete("/api/products/{product_id}")
async def delete_product(product_id: int):
    with db.connection() as conn:
        cursor = conn.cursor()
        cursor.execute("UPDATE products SET is_available=0 WHERE id=%s", (product_id,))
    return {"message": "已删除"}

@app.post("/api/products/delete-batch")
async def delete_products_batch(data: ProductBatchDelete):
    if not data.ids:
        raise HTTPException(400, "未提供ID")
    placeholders = ",".join(["%s"] * len(data.ids))
    with db.connection() as conn:
        cursor = conn.cursor()
        cursor.execute(f"UPDATE products SET is_available=0 WHERE id IN ({placeholders})", data.ids)
    return {"message": f"已删除 {len(data.ids)} 条"}



# ── PDF 解析器插件系统 ────────────────────────────────────────
import sys as _sys
_sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from crawler.pdf_parsers import list_parsers, get_parser

@app.get("/api/pdf-parsers")
async def get_pdf_parsers():
    """列出所有可用的PDF解析器"""
    return list_parsers()

@app.post("/api/suppliers/{supplier_id}/import-pdf")
async def import_pdf(supplier_id: int, parser_id: str, file: UploadFile = File(...)):
    """上传PDF目录，用指定解析器解析后入库"""
    import tempfile

    if not file.filename.lower().endswith('.pdf'):
        raise HTTPException(400, "请上传PDF文件")

    suppliers = db.get_all_suppliers()
    if not any(s["id"] == supplier_id for s in suppliers):
        raise HTTPException(404, "供应商不存在")

    parser = get_parser(parser_id)
    if parser is None:
        raise HTTPException(400, f"未找到解析器: {parser_id}，请检查 crawler/pdf_parsers/ 目录")

    try:
        import pdfplumber  # noqa — 确保已安装
        from PIL import Image  # noqa
    except ImportError as e:
        raise HTTPException(500, f"缺少依赖: {e} — 请运行 pip install pdfplumber pillow")

    content_bytes = await file.read()
    with tempfile.NamedTemporaryFile(suffix='.pdf', delete=False) as tmp:
        tmp.write(content_bytes)
        tmp_path = tmp.name

    try:
        # 调用解析器
        all_products = parser.parse(tmp_path, images_dir, supplier_id)

        # 入库
        inserted = updated = skipped = errors = 0
        with db.connection() as conn:
            cursor = conn.cursor(buffered=True)
            for p in all_products:
              try:
                cursor.execute(
                    "SELECT id, price FROM products WHERE supplier_id=%s AND sku=%s LIMIT 1",
                    (supplier_id, p["sku"])
                )
                row = cursor.fetchone()
                if row:
                    prod_id, old_price = row
                    if abs(float(old_price) - p["price"]) > 0.01:
                        cursor.execute(
                            "UPDATE products SET name=%s, price=%s, category=%s, image_url=%s, updated_at=NOW() WHERE id=%s",
                            (p["name"], p["price"], p["category"], p.get("image") or "", prod_id)
                        )
                        cursor.execute(
                            "INSERT INTO price_history (product_id, price, recorded_at) VALUES (%s, %s, NOW())",
                            (prod_id, p["price"])
                        )
                        updated += 1
                    else:
                        if p.get("image"):
                            cursor.execute("UPDATE products SET image_url=%s WHERE id=%s", (p.get("image") or "", prod_id))
                        skipped += 1
                else:
                    cursor.execute(
                        "INSERT INTO products (supplier_id, sku, name, price, category, image_url, is_available, created_at, updated_at) VALUES (%s,%s,%s,%s,%s,%s,1,NOW(),NOW())",
                        (supplier_id, p["sku"], p["name"], p["price"], p.get("category",""), p.get("image") or "")
                    )
                    inserted += 1
              except Exception as row_err:
                  errors += 1
                  logger.error(f"PDF入库失败 sku={p.get('sku')}: {row_err}")

        return {"parsed": len(all_products), "inserted": inserted, "updated": updated, "skipped": skipped}

    finally:
        os.unlink(tmp_path)



# ── Excel 导入 ────────────────────────────────────────────────
@app.post("/api/suppliers/{supplier_id}/excel-preview")
async def excel_preview(supplier_id: int, file: UploadFile = File(...)):
    """上传Excel，返回前15行数据供用户选择表头行"""
    import openpyxl, io
    if not file.filename.lower().endswith(('.xlsx', '.xls')):
        raise HTTPException(400, "请上传Excel文件（.xlsx / .xls）")
    content = await file.read()
    if len(content) > 100 * 1024 * 1024:
        raise HTTPException(400, "文件过大，最大支持100MB")
    try:
        wb = openpyxl.load_workbook(io.BytesIO(content), data_only=True, read_only=True)
    except Exception as e:
        raise HTTPException(400, f"Excel读取失败: {e}")
    ws = wb.worksheets[0]
    rows = []
    for row in ws.iter_rows(min_row=1, max_row=15, values_only=True):
        rows.append([str(c) if c is not None else "" for c in row])
    max_cols = max((len([c for c in r if c.strip()]) for r in rows), default=1)
    rows = [r[:max(max_cols, 1)] for r in rows]
    return {"rows": rows, "filename": file.filename}

@app.post("/api/suppliers/{supplier_id}/import-excel")
async def import_excel(supplier_id: int, file: UploadFile = File(...),
                       header_row: int = Form(1),
                       col_name: int = Form(-1),
                       col_sku: int = Form(-1),
                       col_price: int = Form(-1),
                       col_unit: int = Form(-1),
                       col_image: int = Form(-1),
                       col_category: int = Form(-1),
                       col_brand: int = Form(-1)):
    """导入Excel商品，列索引0-based，-1表示不导入
    跳过条件：名称为空/价格为空或非数字
    """
    import openpyxl, io, re

    if not file.filename.lower().endswith(('.xlsx', '.xls')):
        raise HTTPException(400, "请上传Excel文件（.xlsx / .xls）")

    suppliers_list = db.get_all_suppliers()
    if not any(s["id"] == supplier_id for s in suppliers_list):
        raise HTTPException(404, "供应商不存在")

    content = await file.read()
    try:
        wb = openpyxl.load_workbook(io.BytesIO(content), data_only=True, read_only=False)
    except Exception as e:
        raise HTTPException(400, f"Excel读取失败: {e}")

    ws = wb.worksheets[0]

    # 提取嵌入图片（按行号映射）
    image_map = {}
    if len(content) <= 30 * 1024 * 1024:
        try:
            import uuid
            from PIL import Image as PilImage
            for img in ws._images:
                try:
                    row_num = img.anchor._from.row + 1
                    img_data = img._data()
                    if not img_data or len(img_data) > 5 * 1024 * 1024:
                        continue
                    fname = f"{uuid.uuid4()}.jpg"
                    fpath = os.path.join(images_dir, "excel_import", fname)
                    os.makedirs(os.path.dirname(fpath), exist_ok=True)
                    pil = PilImage.open(io.BytesIO(img_data)).convert("RGB")
                    pil.thumbnail((800, 800))
                    pil.save(fpath, "JPEG", quality=85)
                    image_map[row_num] = f"/images/excel_import/{fname}"
                except Exception:
                    continue
        except Exception:
            pass
    logger.info(f"[Excel导入] 提取到{len(image_map)}张嵌入图片")

    def get_cell(row, ci):
        if ci < 0 or ci >= len(row):
            return None
        return row[ci]

    def to_float(v):
        if v is None:
            return None
        try:
            s = re.sub(r"[,$\s\u5143\uffe5,]", "", str(v).strip())
            return float(s) if s else None
        except:
            return None

    def to_str(v):
        return str(v).strip() if v is not None else ""

    inserted = updated = skipped = 0
    error_details = []
    data_start = header_row + 1  # 表头行之后开始

    with db.connection() as conn:
        cursor = conn.cursor(buffered=True)
        for row_idx, row in enumerate(ws.iter_rows(min_row=data_start, values_only=True), start=data_start):
            row = list(row) if row else []
            if not any(v for v in row if v is not None and str(v).strip()):
                continue

            name  = to_str(get_cell(row, col_name))
            sku   = to_str(get_cell(row, col_sku))
            price = to_float(get_cell(row, col_price))
            unit_raw = get_cell(row, col_unit)
            img_url   = to_str(get_cell(row, col_image))
            category  = to_str(get_cell(row, col_category))
            brand     = to_str(get_cell(row, col_brand))

            # 跳过条件
            if not name:
                skipped += 1
                error_details.append(f"第{row_idx}行: 名称为空，跳过")
                continue
            if price is None or price <= 0:
                skipped += 1
                error_details.append(f"第{row_idx}行 [{name}]: 价格无效，跳过")
                continue

            unit_str = ""
            if unit_raw is not None and str(unit_raw).strip():
                try:
                    unit_str = str(int(float(str(unit_raw)))) + "件/箱"
                except:
                    unit_str = to_str(unit_raw)

            # 嵌入图片优先，其次URL
            final_image = image_map.get(row_idx, "") or img_url

            # 查重
            existing = None
            if sku:
                cursor.execute(
                    "SELECT id, price FROM products WHERE supplier_id=%s AND sku=%s LIMIT 1",
                    (supplier_id, sku)
                )
                existing = cursor.fetchone()
            if not existing:
                cursor.execute(
                    "SELECT id, price FROM products WHERE supplier_id=%s AND name=%s LIMIT 1",
                    (supplier_id, name)
                )
                existing = cursor.fetchone()

            if existing:
                pid = existing[0] if isinstance(existing, tuple) else existing["id"]
                old_price = float(existing[1] if isinstance(existing, tuple) else existing["price"])
                cursor.execute(
                    """UPDATE products SET name=%s,sku=%s,price=%s,unit=%s,
                       category=%s,brand=%s,image_url=%s,is_available=1,updated_at=NOW() WHERE id=%s""",
                    (name, sku, price, unit_str, category, brand, final_image, pid)
                )
                if abs(price - old_price) > 0.001:
                    cursor.execute(
                        "INSERT INTO price_history (product_id,price,recorded_at) VALUES (%s,%s,NOW())",
                        (pid, price)
                    )
                updated += 1
            else:
                cursor.execute(
                    """INSERT INTO products
                       (supplier_id,name,sku,price,unit,category,brand,image_url,is_available,created_at,updated_at)
                       VALUES (%s,%s,%s,%s,%s,%s,%s,%s,1,NOW(),NOW())""",
                    (supplier_id, name, sku, price, unit_str, category, brand, final_image)
                )
                pid = cursor.lastrowid
                if pid:
                    cursor.execute(
                        "INSERT INTO price_history (product_id,price,recorded_at) VALUES (%s,%s,NOW())",
                        (pid, price)
                    )
                inserted += 1

    if error_details:
        logger.info(f"[Excel导入] 跳过{skipped}行: " + "; ".join(error_details[:5]))

    return {
        "message": f"导入完成：新增{inserted}条，更新{updated}条，跳过{skipped}条",
        "inserted": inserted, "updated": updated, "skipped": skipped,
        "error_details": error_details[:50],
    }


# ── 启动 / 关闭 ─────────────────────────────────────────────
@app.on_event("startup")
async def startup():
    global db, scheduler
    try:
        print("\n[STARTUP] 正在连接 MySQL...", flush=True)
        db = DatabaseManager(
            host=os.getenv("DB_HOST", "localhost"),
            port=int(os.getenv("DB_PORT", 3306)),
            user=os.getenv("DB_USER", "root"),
            password=os.getenv("DB_PASSWORD", "admin123"),
            database=os.getenv("DB_NAME", "supplier_crawler"),
        )
        print("[STARTUP] MySQL 连接成功", flush=True)
        print("[STARTUP] 图片目录:", images_dir, flush=True)
        scheduler = CrawlerScheduler(db)
        db.init_schema()
        print("[STARTUP] 数据库初始化完成", flush=True)
        scheduler.start()
        for s in db.get_all_suppliers():
            cron = s.get("cron_expr") or "0 2 * * *"
            scheduler.schedule_supplier(s["id"], cron)
        logger.info("✅ 系统启动完成 → http://localhost:8100")
        print("\n✅ 启动成功！浏览器打开 http://localhost:8100\n", flush=True)
    except Exception as e:
        print(f"\n❌ 启动失败: {e}", flush=True)
        print("请检查：", flush=True)
        print("  1. MySQL 是否已启动", flush=True)
        print("  2. 密码是否正确（DB_PASSWORD）", flush=True)
        print("  3. 数据库 supplier_crawler 是否已创建", flush=True)
        raise

@app.on_event("shutdown")
async def shutdown():
    if scheduler:
        scheduler.stop()
    logger.info("系统已关闭")

# 托管前端
_frontend = os.path.join(os.path.dirname(os.path.dirname(__file__)), "frontend", "dashboard.html")
@app.get("/")
async def serve_ui():
    if os.path.exists(_frontend):
        return FileResponse(_frontend)
    return {"status": "running", "ui": "请打开 frontend/dashboard.html"}

if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host="0.0.0.0", port=8100, reload=False, log_level="info")
