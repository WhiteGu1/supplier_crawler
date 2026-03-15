# 供应商爬虫管理系统 v2

阿根廷批发商品数据爬取与管理平台。支持多供应商配置、定时爬取、价格历史追踪、Excel/PDF导入、商品分类管理。

---

## 功能特性

- **多供应商管理**：可视化配置爬取目标，支持静态页面和 JS 渲染（Playwright）
- **智能爬取**：CSS 选择器配置、自动翻页、load-more 追加加载、Chrome Cookie 传递
- **商品管理**：搜索/筛选/分页、主分类+二级分类联动筛选、价格历史图表
- **新商品 & 缺失商品**：自动标记原有供应商的新增商品；爬取完整度≥80%时标记缺失商品
- **价格修正**：按供应商配置百分比加价/折扣，导出时自动应用
- **Excel/CSV 导入**：三步式列映射导入商品，支持嵌入图片；CSV批量更新商品分类
- **PDF 导入**：插件式解析器，支持自定义目录格式（已内置 d'sazá 解析器）
- **收藏系统**：按供应商分组收藏，支持按供应商清空
- **导出 CSV**：带当前筛选条件导出，文件名含分类标识

---

## 快速开始

### 1. 安装依赖

```bash
pip install -r requirements.txt
pip install browser_cookie3 pdfplumber pillow python-multipart openpyxl chardet
python -m playwright install chromium
```

### 2. 创建 MySQL 数据库

```sql
CREATE DATABASE supplier_crawler DEFAULT CHARSET=utf8mb4;
```

### 3. 配置数据库密码

复制 `.env.example` 为 `.env` 并填写密码：

```bash
copy .env.example .env
```

或直接修改 `api/main.py` 中的 `DB_PASSWORD`。

### 4. 启动

```bash
cd api
python main.py
```

浏览器访问：**http://localhost:8100**

> Windows 用户可直接双击 `start.bat`

---

## 项目结构

```
supplier_crawler/
├── api/
│   └── main.py                    # FastAPI 后端（端口 8100）
├── crawler/
│   ├── spider.py                  # 爬虫核心（静态+JS+load-more）
│   ├── scheduler.py               # 定时任务 + 缺失商品标记
│   └── pdf_parsers/
│       ├── __init__.py            # 插件加载器
│       └── dsaza.py               # d'sazá PDF 解析器
├── database/
│   └── db_manager.py              # MySQL 连接池 + CRUD
├── frontend/
│   └── dashboard.html             # 单文件前端管理面板
├── images/                        # 爬取图片（自动创建，不上传）
├── .env.example                   # 环境变量模板
├── requirements.txt
├── start.bat                      # Windows 一键启动
├── install.bat                    # Windows 一键安装依赖
└── README.md
```

---

## 添加 PDF 解析器

在 `crawler/pdf_parsers/` 目录下新建 `xxx.py`，实现以下接口：

```python
PARSER_NAME = "我的解析器"
PARSER_DESC = "适用于 xxx 格式的目录"

def parse(pdf_path: str, images_dir: str, supplier_id: int) -> list[dict]:
    # 返回格式：[{sku, name, price, category, image}, ...]
    return []
```

重启后端后自动在导入界面出现。

---

## 数据库说明

| 表 | 说明 |
|----|------|
| `suppliers` | 供应商配置（URL、选择器、Cron、价格修正） |
| `products` | 商品数据（含 `is_new`、`is_missing`、`is_available` 标记） |
| `price_history` | 价格变动历史 |
| `crawl_logs` | 爬取任务日志 |

---

## 常见问题

**Q: 爬取后商品数为0？**  
A: 检查 CSS 选择器，建议用浏览器 F12 验证。

**Q: JS渲染的网站报错？**  
A: 确认已执行 `python -m playwright install chromium`。

**Q: 缺失商品没有标记？**  
A: 本次爬到数量 < 原有数量的80%时跳过标记，避免爬取不完整时误标。

**Q: 如何新增供应商的 Cookie？**  
A: 在供应商配置"手动Cookie"字段填写 `name=value; name2=value2` 格式。
