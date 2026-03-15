"""
解析器: d'sazá 4列目录格式
适用: catalogo_productos_dsaza_*.pdf
格式特征: 4列商品卡片, SKU行格式 "108538 Bultos:240 $3.990,00", 分类在页眉 "Baño::ACCESORIOS"
"""

import re
import io
from collections import defaultdict

PARSER_NAME = "d'sazá — 4列目录 (Bultos格式)"
PARSER_DESC = "适用于 d'sazá 的标准商品目录PDF，4列布局，含产品图片"


def parse(pdf_path: str, images_dir: str, supplier_id: int) -> list:
    """
    解析 d'sazá PDF目录，返回商品列表。
    每条: {sku, name, price, category, image}
    """
    import pdfplumber
    from PIL import Image

    all_products = []
    with pdfplumber.open(pdf_path) as pdf:
        for page in pdf.pages:
            all_products.extend(_parse_page(page, images_dir, supplier_id))
    return all_products


# ── 内部工具函数 ──────────────────────────────────────────────

def _clean_price(text: str) -> float:
    text = re.sub(r'[¥$€£\s\u00a0]', '', text)
    text = re.sub(r'[xX][A-Za-z\.]+.*$', '', text).strip()
    if re.search(r'\d+\.\d{3},\d{2}', text):
        text = text.replace('.', '').replace(',', '.')
    elif re.search(r'^\d+\.\d{3}$', text.strip()):
        text = text.replace('.', '')
    elif ',' in text and '.' in text:
        text = text.replace(',', '')
    elif ',' in text:
        text = text.replace(',', '.')
    nums = re.findall(r'\d+\.?\d*', text)
    return float(nums[0]) if nums else 0.0


def _get_col(x: float) -> int:
    """4列布局，按x坐标判断所在列"""
    if x < 210: return 0
    if x < 420: return 1
    if x < 630: return 2
    return 3


def _parse_page(page, images_dir: str, supplier_id: int) -> list:
    import os
    from PIL import Image

    words = page.extract_words()
    page_height = page.height
    current_category = ""

    # 按行分组
    rows = defaultdict(list)
    for w in words:
        y_key = round(w['top'] / 3) * 3
        rows[y_key].append(w)

    # 提取页眉分类（含"::"的行）
    for y_key in sorted(rows):
        row_text = ' '.join(w['text'] for w in rows[y_key])
        if '::' in row_text and 'Página' not in row_text:
            current_category = row_text.strip()
            break

    # 图片坐标转换：PDF坐标系(从下往上) → top从上往下，过滤logo小图
    img_list = []
    for pimg in page.images:
        if pimg['height'] < 50:
            continue
        img_list.append({
            **pimg,
            'img_top': page_height - pimg['y1'],
            'img_bottom': page_height - pimg['y0'],
        })

    products = []
    sorted_ys = sorted(rows.keys())

    for idx, y_key in enumerate(sorted_ys):
        row = rows[y_key]
        row_text = ' '.join(w['text'] for w in row)

        # 识别商品行：含SKU和Bultos
        if not re.search(r'\d{5,7}', row_text) or 'Bultos' not in row_text:
            continue

        # 按列收集SKU+价格
        sku_cols = defaultdict(list)
        for w in row:
            sku_cols[_get_col(w['x0'])].append(w['text'])

        # 收集名称行（直到下一个SKU行或间距过大）
        name_cols = defaultdict(list)
        for next_y in sorted_ys[idx + 1:]:
            if next_y - y_key > 150:
                break
            next_row = rows[next_y]
            next_text = ' '.join(w['text'] for w in next_row)
            if re.search(r'\d{5,7}', next_text) and 'Bultos' in next_text:
                break
            for w in next_row:
                name_cols[_get_col(w['x0'])].append(w['text'])

        # 找每列对应图片（图片底部 ≤ SKU行top + 20px）
        img_by_col = {}
        for pimg in img_list:
            if pimg['img_bottom'] <= y_key + 20:
                col = _get_col(pimg['x0'])
                if col not in img_by_col or pimg['img_bottom'] > img_by_col[col]['img_bottom']:
                    img_by_col[col] = pimg

        for col_idx in range(4):
            col_text = ' '.join(sku_cols.get(col_idx, []))
            m = re.search(r'(\d{5,7})\s*Bultos:\d+\s*(\$[\d\.,]+)', col_text)
            if not m:
                continue
            sku = m.group(1)
            price = _clean_price(m.group(2))
            name = ' '.join(name_cols.get(col_idx, [])).lstrip('.').strip()
            if not name or price <= 0:
                continue

            # 提取图片
            image_path = None
            if col_idx in img_by_col:
                try:
                    data = img_by_col[col_idx]['stream'].get_data()
                    img = Image.open(io.BytesIO(data))
                    # 每个供应商单独子目录
                    sub_dir = os.path.join(images_dir, f"dsaza_{supplier_id}")
                    os.makedirs(sub_dir, exist_ok=True)
                    fname = f"{sku}.jpg"
                    img.convert('RGB').save(os.path.join(sub_dir, fname), 'JPEG', quality=85)
                    image_path = f"/images/dsaza_{supplier_id}/{fname}"
                except Exception:
                    pass

            # 分类格式：Baño::ACCESORIOS → Baño > ACCESORIOS
            category = current_category.replace('::', ' > ')

            products.append({
                "sku": sku,
                "name": name[:300],
                "price": price,
                "category": category,
                "image": image_path,
            })

    return products
