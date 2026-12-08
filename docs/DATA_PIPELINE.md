# 数据流水线

## 1. 总览

```
文档
 ├─ 技术手册 / 方剂集 ── extract_manual / extract_formula
 ├─ 表格页 ──────────── parse_tables
 ├─ 病证教材 ────────── ingest_structured
 └─ 上传资料 ────────── data_admin（预览 → 入库 → 版本化）
        │
        ▼
原始记录（formulas.jsonl / techniques.jsonl / regimens.jsonl）
        │
        ├─ 术语构建：build_terms → terms.jsonl
        ├─ 病名补齐：harvest_disease_terms / add_curated_diseases
        ├─ 口语扩展：expand_colloquial
        ├─ 术语清理：clean_terms
        ├─ 实体链接：link_tech / link_entities
        ├─ 假阳性清洗：clean_links
        └─ 去重：dedup_cir
        │
        ▼
CIR 记录（formulas_dedup.jsonl / techniques_linked.jsonl / regimens.jsonl / cases.jsonl）
        │
        ▼
索引：records_index.db / store.db / docs.db
        │
        ▼
评测：eval_run.py → gate.py
```

## 2. 环境

要求 Python 3.10+，核心流水线只依赖标准库。

可选依赖：

- `pypdf`：读取 PDF 文本层。
- `pymupdf` + `rapidocr-onnxruntime`：PDF 文本层为空时做 OCR。
- `fastapi` + `uvicorn`：本地 Web 服务。
- Ollama：语义召回与润色。

安装：

```bash
pip install -r requirements.txt
```

## 3. 一条命令跑全流水线

```bash
python scripts/run_all.py --with-formula --gate
```

`run_all.py` 的顺序不能随意调整：

1. 先抽取记录（`extract_manual` / `extract_formula`）。
2. 表格解析必须早于实体链接，否则表格行不会挂到技术上。
3. 病名补齐必须早于链接，否则现代病名无法参与检索。
4. 口语变体与术语清理必须早于链接和检索，否则同一说法的词序不同会产生两条结果。
5. 链接完成后才能去重，否则变体会被重复链接。

## 4. 分步命令

### 4.1 抽取

```bash
# 技术手册（PDF）
python scripts/extract_manual.py --pdf path/to/manual.pdf

# 方剂文稿（docx）
python scripts/extract_formula.py path/to/formulas.docx

# 病证教材 / 针灸处方（docx）
python scripts/ingest_structured.py path/to/book.docx --out data/03_cir/regimens.jsonl

# 表格页
python scripts/parse_tables.py
```

抽取结果保留 `source.doc_id`、`page`、`para`、`block` 等定位字段。没有定位信息的字段不允许进入临床字段。

### 4.2 术语与链接

```bash
python scripts/build_terms.py
python scripts/harvest_disease_terms.py
python scripts/add_curated_diseases.py
python scripts/expand_colloquial.py
python scripts/clean_terms.py
python scripts/link_tech.py
python scripts/link_entities.py
python scripts/clean_links.py
python scripts/dedup_cir.py
```

术语构建的可信度分层：

- 外部术语基座：`reviewed=true`。
- 手册适应证反推的病名：`reviewed=false`，需要人工确认或后续审核。
- 口语映射：只作为检索扩展，不改写原记录。

### 4.3 文档登记与索引

```bash
python scripts/docs_db.py --build
python scripts/records_index.py --build
python scripts/store_db.py --build
```

三个库的职责不同：

- `docs.db`：文档级登记（来源、版本、记录数、归档状态）。
- `records_index.db`：检索读索引（按类型、文档、术语）。
- `store.db`：主存库（完整 payload 与实体行）。

### 4.4 上传资料

上传入口在 `/admin`：

1. 选择文件，系统解析并生成预览。
2. 确认记录数与类型。
3. 发布为 `managed` 资料，写入 `data/datasets/<doc_id>/`。
4. 每次重新入库生成新版本，旧版本保留，可回滚。
5. 归档只移出活跃范围，不删除记录；彻底删除才清理 CIR 与快照。

上传记录与内置记录分开加载，避免影响演示基线。

### 4.5 语义增强（可选）

```bash
ollama pull qwen3-embedding:4b
set ZHENGLIU_SEMANTIC_RECALL=1
python scripts/semantic_enrich.py
```

语义索引缓存在 `data/05_external/semantic_vectors.json`。缓存按 `terms.jsonl` 的 sha256 失效；模型或缓存缺失时检索自动跳过该通道。

## 5. 数据契约

### 5.1 记录外壳

必填：

- `record_id`：全局唯一。
- `record_type`：`formula` / `technique` / `regimen` / `case`。
- `source`：至少包含 `doc_id`。
- `clinical`：即使为空也要有结构。
- `body`：类型专属字段。
- `evidence`：字段到原文的对应关系。

约束：

- `clinical` 中的术语 ID 必须能在 `terms.jsonl` 找到。
- `evidence` 中的原文必须是记录来源文档的子串。
- `missing_reasons` 的键必须是该类型允许的字段。
- `variant_of` 只用于变体记录，主记录不得带该字段。

### 5.2 方剂

`body.composition` 中每味药的 `herb_raw` 必须出现在原文组成句里；剂量只保留原值，不做单位换算。

### 5.3 外治技术

`body.steps` 允许嵌套；每个步骤的 `detail` 来自原文，缺失时留空，不用摘要补。

### 5.4 医案

医案单独存放在 `cases.jsonl`，不参与闭卷检索。医案字段是经验层，不能当作通用结论。

## 6. 不变量与测试

流水线必须满足以下不变量：

- 记录 ID 唯一。
- 术语 ID 可解析，无悬空引用。
- 临床字段与术语表一致。
- 方剂组成逐字可回查。
- 证据段落是原文子串。
- 去重不改变主记录集合。
- 归档与恢复不改变记录内容。
- 范围过滤不把未选资料带入回答。

对应测试：

```bash
python scripts/test_invariants.py
python scripts/test_mutation.py
python scripts/test_regimen.py
python scripts/test_regimen_user.py
```

## 7. 评测

```bash
python scripts/eval_run.py --save      # 生成基线
python scripts/eval_run.py --check     # 与最近基线比较
python scripts/gate.py                 # 统一门槛入口
```

指标：

- `must_recall`：必须命中的记录进入 Top-K 的比例。
- `any_hit`：Top-K 里至少有一个正确答案的比例。
- `mrr`：第一个正确答案的位置倒数。
- `neg_ok`：负例被正确拒答的比例。

闭卷集按记录类型分组统计，避免大类淹没小类。数据指标（记录数、字段填充率、术语数、关系边数）也写入基线，防止静默丢数据。

## 8. 新增一份资料的最短路径

1. 把原文放到 `docs/01_converted_docx/` 或通过 `/admin` 上传。
2. 用对应的抽取器生成记录，检查 `source` 定位字段。
3. 补术语：新增词写入 `terms.jsonl`，口语说法写入 `colloquial_map.jsonl`。
4. 跑 `link_entities.py` / `link_tech.py`。
5. 重建 `docs.db`、`records_index.db`、`store.db`。
6. 跑 `eval_run.py --save` 和 `gate.py`，确认没有退步。
7. 如果指标变化来自数据增加而不是逻辑退步，重新定基线并记录原因。

## 9. 常见问题

**Q：为什么检索结果为空？**
先确认生效范围不为空，再确认 `records_index.db` 已建、资料状态为 `active`。索引损坏时系统会回退 JSONL，但 JSONL 也必须存在。

**Q：为什么术语能命中，记录却不命中？**
记录没有做实体链接，或链接到了另一个域的术语。重跑链接脚本并检查 `clinical` 字段。

**Q：为什么回答里有些字段是空的？**
原文没有该字段。系统会在 `missing_reasons` 写明原因，不用推断补值。

**Q：为什么闭卷指标突然下降？**
先看 `gate.py` 报出的退步项：检索逻辑、数据文件、评测集三者之一发生了变化。评测集变化时指标不可比，需要重新定基线。
