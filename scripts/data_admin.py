# -*- coding: utf-8 -*-
"""data_admin.py —— P0 数据管理：暂存 → 预览 → 发布 → 删除

边界（P0）：
  - 只接 docx（方剂体例 / 病证教材体例）；doc/pdf/csv 走下一批适配器；
  - 上传数据独立放在 data/datasets/<doc_id>/，不覆盖 10 份内置 CIR；
  - 发布后由 docs_db / search 的 managed 层读取，内置基线不被改写；
  - 删除是物理删除上传数据（含原件与版本），但内置资料禁止删除；
  - record_id 由 doc_id + 序号派生，重传同一份文件得到同一批 ID。

用法：
    python scripts/data_admin.py --list
    python scripts/data_admin.py --delete <doc_id>
"""
import argparse
import csv
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import uuid
import zipfile
from collections import Counter
from datetime import datetime
from pathlib import Path
from xml.sax.saxutils import escape as xml_escape

import archive_registry as AR

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
DATASETS = ROOT / "data" / "datasets"
STAGING = DATASETS / "_staging"
CIR = ROOT / "data" / "03_cir"
ARCHIVE_ROOT = ROOT / "data" / "archives"
PY = sys.executable

BASELINE_FILES = (
    "formulas.jsonl", "formulas_dedup.jsonl", "formulas_linked.jsonl",
    "techniques.jsonl", "techniques_linked.jsonl", "regimens.jsonl",
    "cases.jsonl", "relations_tech.jsonl",
)


def _sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _capture(args, timeout=240):
    r = subprocess.run([PY, *args], cwd=str(ROOT), capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=timeout)
    return r.returncode, (r.stdout or ""), (r.stderr or "")


def _run(args, timeout=240):
    rc, out, err = _capture(args, timeout)
    if rc != 0:
        tail = (err or out or "").strip().splitlines()[-3:]
        raise RuntimeError(f"抽取失败：{' / '.join(tail) or '未知错误'}")
    return out


def _load_jsonl(path):
    with open(path, encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def _write_jsonl(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")


def _builtin_ids():
    try:
        import docs_db
        return {d["doc_id"] for d in docs_db.doc_summary()
                if d.get("layer") != "managed"}
    except Exception:
        return set()


def _manifest_path(doc_id):
    return DATASETS / doc_id / "manifest.json"


def _read_manifest(doc_id):
    p = _manifest_path(doc_id)
    if not p.exists():
        return None
    return json.loads(p.read_text(encoding="utf-8"))


def _current_records_path(manifest):
    return (DATASETS / manifest["doc_id"] / "versions"
            / manifest["current_version"] / "records.jsonl")


def _as_int(v, default=0):
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


def _as_ts(v):
    """manifest 里的时间可能是 float，也可能是 ISO 字符串；排序前统一成 float。"""
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, str):
        try:
            return float(v)
        except ValueError:
            try:
                return datetime.fromisoformat(v).timestamp()
            except ValueError:
                return 0.0
    return 0.0


def list_datasets():
    out = []
    if not DATASETS.exists():
        return out
    for p in sorted(DATASETS.glob("*/manifest.json")):
        try:
            m = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        out.append({
            "doc_id": m.get("doc_id"),
            "title": m.get("title"),
            "record_count": _as_int(m.get("record_count", 0)),
            "types": m.get("types") or {},
            "current_version": m.get("current_version"),
            "updated_at": m.get("updated_at"),
            "versions": len(m.get("versions") or []),
        })
    out.sort(key=lambda x: _as_ts(x.get("updated_at")), reverse=True)
    return out


def managed_records(scope=None, types=None):
    """给 search.load 用：只读 current 版本；scope 必须显式包含 doc_id。"""
    if scope is None:
        return {}
    wanted = set(scope)
    out = {}
    for m in list_datasets():
        doc_id = m["doc_id"]
        if doc_id not in wanted:
            continue
        manifest = _read_manifest(doc_id)
        if not manifest:
            continue
        p = _current_records_path(manifest)
        if not p.exists():
            continue
        for r in _load_jsonl(p):
            rt = r.get("record_type")
            # 医案属经验层：默认不加载，只有显式 types={"case"} 才返回，
            # 避免混进默认检索与回答链路（医案不进检索）。
            if rt == "case" and not types:
                continue
            if types and rt not in types:
                continue
            out.setdefault(rt, []).append(r)
    return out


def _normalize(records, rtype, doc_id, filename, jobdir, extra=None):
    stable = hashlib.sha1(doc_id.encode("utf-8")).hexdigest()[:8]
    prefix = {"regimen": "reg", "formula": "rec", "qa": "qa",
              "case": "case"}.get(rtype, "rec")
    norm = []
    for i, r in enumerate(records):
        if r.get("variant_of"):
            continue
        # 医案用内容派生的 case_id 作 record_id，重传同一段文本 ID 不变
        if rtype == "case" and r.get("case_id"):
            r["record_id"] = r["case_id"]
        else:
            r["record_id"] = f"{prefix}-m{stable}-{i:04d}"
        src = r.setdefault("source", {})
        src["doc_id"] = doc_id
        src["original_file"] = filename
        r["record_type"] = rtype
        norm.append(r)
    # 混合体例：方剂记录之外附带的 case 记录
    for j, r in enumerate(extra or []):
        src = r.setdefault("source", {})
        src["doc_id"] = doc_id
        src["original_file"] = filename
        r["record_type"] = "case"
        r["record_id"] = r.get("case_id") or f"case-m{stable}-{j:04d}"
        norm.append(r)
    if not norm:
        raise ValueError("抽取结果为空")
    sem_stats = {"enabled": False, "texts": 0, "links": 0, "records": 0,
                 "model_checks": 0, "skipped": 0, "samples": []}
    if rtype != "qa":
        try:
            import semantic_enrich
            sem_stats = semantic_enrich.enrich(norm)
        except Exception as e:
            sem_stats = {"enabled": True, "error": str(e), "links": 0}
    try:
        import ontology
        ontology.validate(norm)
    except ImportError:
        pass
    _write_jsonl(jobdir / "records.jsonl", norm)
    types = dict(Counter(r["record_type"] for r in norm))

    samples = []
    for r in norm[:3]:
        rt = r.get("record_type") or rtype
        if rt == "case":
            b = r.get("body") or {}
            plan = b.get("plan_raw") or {}
            samples.append({
                "title": (b.get("chief_complaint") or r.get("record_id") or "")[:60],
                "meta": "医案：方案 {} 项".format(
                    sum(len(v or []) for v in plan.values())),
                "symptoms": (b.get("syndrome_dx") or "")[:100],
            })
        elif rtype == "regimen":
            pts = r.get("points") or {}
            samples.append({
                "title": f"{r.get('disease')} / {r.get('syndrome')}",
                "meta": "主方 {} / 辅方 {} / 处方 {}".format(
                    len(pts.get("主方") or []), len(pts.get("辅方") or []),
                    len(pts.get("处方") or [])),
                "symptoms": (r.get("symptoms") or "")[:100],
            })
        elif rtype == "qa":
            b = r.get("body") or {}
            samples.append({
                "title": b.get("question") or r["record_id"],
                "meta": "资料问答",
                "symptoms": (b.get("answer") or "")[:100],
            })
        else:
            b = r.get("body") or {}
            samples.append({
                "title": b.get("formula_name") or r["record_id"],
                "meta": f"组成 {len(b.get('composition') or [])} 味",
                "symptoms": (b.get("indications") or "")[:100],
            })
    return norm, types, samples, sem_stats


# 方剂单元里混入医案的起始标记。实测来源：data/datasets/组成/raw/组成.docx
# 第 8–9 段的「﹝诊断证明﹞ + 先兆流产医案」被整段并进了止咳定喘汤的加减字段。
_CASE_MARK = re.compile(
    r"[﹝【〔\[]\s*诊断证明\s*[﹞】〕\]]\s*[:：]?"
    r"|(?:诊断证明|病历|病案|医案|验案)\s*[:：]"
)


def _freeform_enabled():
    try:
        import freeform_parse as FP
        return FP.enabled()
    except Exception:
        return False


def _freeform_stats():
    return {"enabled": _freeform_enabled(), "parsed": 0, "cases": 0,
            "unparsed": [], "error": None}


def _docx_paragraphs(docx):
    import extract_formula
    return extract_formula.docx_paragraphs(docx)


def _case_para(paras, tail):
    """在原始段落里定位医案尾巴，保留段号以便回查。"""
    head = (tail or "")[:30]
    if not head:
        return None
    for i, p in enumerate(paras, start=1):
        if head in p:
            return i
    return None


def _freeform_case(text, doc_id, filename, para=None):
    """自由文本 → case 记录；失败时返回 (None, parsed) 供调用方记录原因。"""
    import freeform_parse as FP
    parsed = FP.parse(text)
    if not parsed.get("ok"):
        return None, parsed
    rec = FP.to_case(parsed, doc_id, text, para=para, original_file=filename)
    return rec, parsed


def _freeform_reason(parsed):
    parsed = parsed or {}
    if parsed.get("error"):
        return parsed["error"]
    if not parsed.get("in_tcm_domain"):
        return "未归入中医域"
    return "无主诉症状，未生成医案"


def _split_case_tails(records):
    """把医案尾巴从方剂加减字段里切出来，返回 [(原记录, 医案原文)]。

    只动 body.modification：证据 evidence.original 保留全文，不删原文。
    """
    tails = []
    for r in records:
        body = r.get("body") or {}
        mods = body.get("modification") or []
        kept = []
        for text in mods:
            text = text if isinstance(text, str) else str(text)
            m = _CASE_MARK.search(text)
            if not m:
                kept.append(text)
                continue
            head = text[:m.start()].strip(" 。；;，,")
            tail = text[m.start():].strip()
            if head:
                kept.append(head)
            if tail:
                tails.append((r, tail))
        body["modification"] = kept
    return tails


def _extract_docx(docx, jobdir, doc_id, filename):
    """先判 regimen，再走方剂抽取；都不成立时退自由文本（case）。

    自由文本开关关闭时保持旧行为。开关打开时：
      - 方剂单元里的「诊断证明/病历」等医案尾巴从加减字段切出，
        交 freeform_parse 生成 case 记录；
      - 整篇抽不出方剂/证型时，整篇按自由文本解析为 case。
    """
    _rc, audit, audit_err = _capture(
        [str(SCRIPTS / "ingest_structured.py"), str(docx), "--audit"])
    audit = audit or audit_err
    m = re.search(r"抽出\s*(\d+)\s*条", audit)
    freeform = _freeform_stats()
    if "体例判定: regimen" in audit and m and int(m.group(1)) > 0:
        raw = jobdir / "records_raw.jsonl"
        _run([str(SCRIPTS / "ingest_structured.py"), str(docx), "--out", str(raw)])
        records = _load_jsonl(raw)
        rtype = "regimen"
        return (*_normalize(records, rtype, doc_id, filename, jobdir), freeform)

    raw = jobdir / "formulas_raw.jsonl"
    _run([str(SCRIPTS / "extract_formula.py"), str(jobdir), "--out", str(raw)])
    records = _load_jsonl(raw)
    cases = []
    if records and freeform["enabled"]:
        import freeform_parse as FP
        paras = _docx_paragraphs(docx)
        tails = _split_case_tails(records)
        if tails:
            _write_jsonl(raw, records)          # 先洗净，再链接实体
        ready = FP.available() if tails else False
        if tails and not ready:
            freeform["error"] = "Ollama 不可用，医案未解析"
        for rec, tail in tails:
            para = _case_para(paras, tail)
            case, parsed = (_freeform_case(tail, doc_id, filename, para)
                            if ready else (None, {"error": freeform["error"]}))
            if case:
                cases.append(case)
            else:
                unparsed = rec.setdefault("constraints", {}).setdefault("unparsed", [])
                if tail not in unparsed:
                    unparsed.append(tail)
                freeform["unparsed"].append({
                    "para": para, "text": tail[:200],
                    "reason": _freeform_reason(parsed)})
        freeform["parsed"] = len(tails)
        freeform["cases"] = len(cases)
    if records:
        linked = jobdir / "formulas_linked.jsonl"
        _run([str(SCRIPTS / "link_entities.py"),
              "--in", str(raw), "--out", str(linked)])
        records = _load_jsonl(linked)
        return (*_normalize(records, "formula", doc_id, filename, jobdir,
                            extra=cases), freeform)
    # 整篇抽不出方剂：自由文本兜底
    if not freeform["enabled"]:
        raise ValueError("未识别出方剂或证型记录；请确认文档是方剂/病证教材体例")
    paras = _docx_paragraphs(docx)
    text = "\n".join(p for p in paras if p.strip())
    case, parsed = _freeform_case(text, doc_id, filename)
    if not case:
        raise ValueError("未识别出方剂或证型记录；自由文本解析未产出医案（"
                         + _freeform_reason(parsed) + "）")
    freeform.update(parsed=1, cases=1)
    return (*_normalize([case], "case", doc_id, filename, jobdir), freeform)


def _extract_csv(path, jobdir, doc_id, filename):
    """CSV 问答：question/answer（或 问题/答案）两列。"""
    with open(path, encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        raw_fields = reader.fieldnames or []
        low = {(k or "").strip().lower(): k for k in raw_fields}
        qkey = low.get("question") or low.get("问题") or low.get("问")
        akey = low.get("answer") or low.get("答案") or low.get("答")
        tkey = low.get("tags") or low.get("标签")
        if not qkey or not akey:
            raise ValueError("CSV 需要 question/answer（或 问题/答案）两列")
        records = []
        for i, row in enumerate(reader, start=2):
            q = (row.get(qkey) or "").strip()
            a = (row.get(akey) or "").strip()
            if not q or not a:
                continue
            records.append({
                "record_id": "",
                "record_type": "qa",
                "source": {"row": i},
                "body": {"question": q, "answer": a,
                         "tags": (row.get(tkey) or "").strip() if tkey else ""},
                "evidence": {"original": q + "\n" + a},
            })
    if not records:
        raise ValueError("CSV 没有有效问答行")
    return (*_normalize(records, "qa", doc_id, filename, jobdir),
            _freeform_stats())


def _write_min_docx(paragraphs, out_path):
    """把纯文本段落写成最小 docx，复用现有 docx 抽取器。"""
    body = []
    for p in paragraphs:
        text = (p or "").replace("\x00", "")
        if not text.strip():
            continue
        body.append(
            '<w:p><w:r><w:t xml:space="preserve">'
            + xml_escape(text) + '</w:t></w:r></w:p>')
    doc = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
           '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
           '<w:body>' + "".join(body) + '<w:sectPr/></w:body></w:document>')
    content_types = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                     '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                     '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                     '<Default Extension="xml" ContentType="application/xml"/>'
                     '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
                     '</Types>')
    rels = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
            '</Relationships>')
    doc_rels = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"/>')
    with zipfile.ZipFile(out_path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", content_types)
        z.writestr("_rels/.rels", rels)
        z.writestr("word/document.xml", doc)
        z.writestr("word/_rels/document.xml.rels", doc_rels)


def _strip_markdown(text):
    """把 Markdown 剥成纯文本：去掉标题/列表/强调/代码/链接/表格等标记。

    md 走文本链路入库，但 # - ** 等符号会混进正文，影响病名与方名的抽取。
    只做轻量清洗，保留行结构；空行由调用方丢弃。
    """
    out = []
    in_fence = False
    for line in text.splitlines():
        s = line.rstrip()
        # 代码围栏：去掉 ``` / ~~~ 行，内容保留
        if re.match(r"^\s*(```|~~~)", s):
            in_fence = not in_fence
            continue
        if in_fence:
            if s.strip():
                out.append(s.strip())
            continue
        stripped = s.strip()
        if not stripped:
            continue
        # 图片整行、水平线、表格分隔行丢弃
        if re.match(r"^!\[[^\]]*\]\([^)]*\)\s*$", stripped):
            continue
        if re.match(r"^([-*_])\1{2,}\s*$", stripped):
            continue
        if "|" in stripped and re.match(r"^\|?[\s:|-]+\|?$", stripped):
            continue
        # 表格行：去掉首尾竖线，单元格之间用空格连接
        if stripped.startswith("|") and stripped.endswith("|"):
            cells = [c.strip() for c in stripped.strip("|").split("|")]
            stripped = " ".join(c for c in cells if c)
            if not stripped:
                continue
        # 标题 / 引用 / 列表前缀
        stripped = re.sub(r"^#{1,6}\s+", "", stripped)
        stripped = re.sub(r"^>\s?", "", stripped)
        stripped = re.sub(r"^[-*+]\s+", "", stripped)
        stripped = re.sub(r"^\d+[.)]\s+", "", stripped)
        # 行内标记：图片、链接、代码、强调、HTML 标签
        stripped = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", stripped)
        stripped = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", stripped)
        stripped = stripped.replace("`", "")
        stripped = re.sub(r"(\*\*|__)(.*?)\1", r"\2", stripped)
        stripped = re.sub(r"(?<![*\w])\*(?!\*)(.+?)(?<!\*)\*(?!\*)", r"\1", stripped)
        stripped = re.sub(r"<[^>]+>", "", stripped)
        stripped = stripped.strip()
        if stripped:
            out.append(stripped)
    return "\n".join(out)


def _txt_to_docx(txt_path, out_path, strip_md=False):
    raw = txt_path.read_bytes()
    text = None
    for enc in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        raise ValueError("TXT 编码无法识别（支持 UTF-8 / GB18030）")
    if strip_md:
        text = _strip_markdown(text)
    paragraphs = [line.strip() for line in text.splitlines() if line.strip()]
    if not paragraphs:
        raise ValueError("TXT 内容为空")
    _write_min_docx(paragraphs, out_path)


def _repair_pdf_text(text):
    """修复 PDF 文本层里的“每个字/词重复 4 次”伪影。

    有些 PDF（尤其从网页/OCR 工具导出）会把同一段文字叠印 4 次，
    抽出来是「大陆大陆大陆大陆」「〔〔〔〔组成〕〕〕〕」「30303030」。
    直接送给抽取器会认不出〔组成〕，误报“未识别出方剂”。
    这里只在重复占比足够高时折叠，避免误伤正常文本里的「哈哈哈哈」。
    """
    out_lines = []
    for line in (text or "").splitlines():
        out_lines.append(_collapse_quad_line(line))
    return "\n".join(out_lines)


def _collapse_quad_line(s):
    # 先去掉行内空白再做重复检测：伪影里常混着「活 动期」这种断字空格
    compact = re.sub(r"\s+", "", s or "")
    if len(compact) < 8:
        return s
    out, i, saved = [], 0, 0
    while i < len(compact):
        hit = False
        max_l = min(40, (len(compact) - i) // 4)
        for L in range(1, max_l + 1):
            unit = compact[i:i + L]
            if compact[i:i + 4 * L] == unit * 4:
                out.append(unit)
                i += 4 * L
                saved += 3 * L
                hit = True
                break
        if not hit:
            out.append(compact[i])
            i += 1
    return "".join(out) if saved >= max(8, int(len(compact) * 0.3)) else s


_PDF_FIELD_WORDS = ("组成", "主治", "用法", "服法", "饮法", "功效", "功能",
                    "加减", "备注", "方解", "方义", "典型病例", "典型案例",
                    "案例", "病案", "按语", "注意", "禁忌")
_PDF_FIELD_ALT = "|".join(_PDF_FIELD_WORDS)
# 字段标记：可能在行首带括号，也可能裸写（「组成：」「主治」）
_PDF_ANCHOR_FIELD = re.compile(
    rf"^\s*[〔﹝【\[]?\s*(?:{_PDF_FIELD_ALT})\s*[〕﹞】\]]?\s*[:：]?")
# 独立成行的方名：「〔加味五金汤〕」；必须单独成段，否则方剂单元起点会丢。
# OCR 常把成对括号识别成混合形式（实测「[加味五金汤]】」），允许尾部多余括号。
_PDF_ANCHOR_NAME = re.compile(
    r"^\s*[〔﹝【\[]\s*[^〔﹝【\]]{2,24}\s*[〕﹞】\]]"
    r"[〕﹞】\]。，,.;；]*\s*$")
# 病名 / C 型编号 / 段内编号方名 / 医生行
_PDF_ANCHOR_UNIT = re.compile(
    r"^\s*(?:病名\s*[:：]|\d+\s*[）)]|\d{1,3}\s*[－\-—]\s*\d{1,3}"
    r"|[一二三四五六七八九十]+、\s*\S{2,10}\s*$)")


def _pdf_is_anchor(text):
    """PDF 段落切分锚点：字段标记、独立方名、病名/编号单元、医生行。

    这些行必须保持独立段落，否则方剂抽取器按段首判断单元起点时会漏抽。
    """
    t = (text or "").strip()
    if not t:
        return False
    return bool(_PDF_ANCHOR_FIELD.match(t)
                or _PDF_ANCHOR_NAME.match(t)
                or _PDF_ANCHOR_UNIT.match(t))


def _pdf_lines_to_paragraphs(lines):
    """同一 block 内的视觉行合并成段；遇到锚点行另起一段。"""
    paras, buf = [], []
    for line in lines:
        if _pdf_is_anchor(line) and buf:
            paras.append(" ".join(buf))
            buf = []
        buf.append(line)
    if buf:
        paras.append(" ".join(buf))
    return paras


def _pdf_text_len(lines):
    return sum(len(re.sub(r"\s+", "", x or "")) for x in lines)


def _pdf_merge_paragraphs(paras):
    """把被 PDF 拆成多个 block 的同一个视觉段落接回去。

    Word 导出的 PDF 常把一段的每一视觉行各存成一个 block（实测 3 行一段
    被拆成 3 个 block）。判据保守：前一段末尾没有句末标点（。！？；），
    且当前段不是字段/方名/病名等锚点，才认为还是同一段。
    """
    merged = []
    for p in paras:
        p = (p or "").strip()
        if not p:
            continue
        if merged and not _pdf_is_anchor(p):
            tail = merged[-1].rstrip()
            if tail and not tail.endswith(("。", "！", "？", "!", "?", "；", ";")):
                merged[-1] = tail + " " + p
                continue
        merged.append(p)
    return merged


def _pymupdf_paragraphs(pdf_path):
    """按 PyMuPDF 的 block 边界取段：block 内多行合并，锚点行切断。

    只取文本块（type=0）；逐行修复四重复伪影，避免整块修复时把跨行文本误折叠。
    页内再做一次保守合并，接回被 PDF 拆成多个 block 的同一段落。
    """
    import pymupdf
    out = []
    with pymupdf.open(str(pdf_path)) as doc:
        for page in doc:
            page_paras = []
            blocks = page.get_text("dict", sort=True).get("blocks") or []
            for block in blocks:
                if block.get("type") != 0:
                    continue
                lines = []
                for ln in block.get("lines") or []:
                    text = "".join((s.get("text") or "")
                                   for s in (ln.get("spans") or []))
                    text = _collapse_quad_line(text).strip()
                    if text:
                        lines.append(text)
                page_paras.extend(_pdf_lines_to_paragraphs(lines))
            out.extend(_pdf_merge_paragraphs(page_paras))
    return out


def _ocr_paragraphs(result, low=None, drop=None):
    """把 RapidOCR 的行框按纵向间距聚成段；锚点行强制断开。

    OCR 只给行坐标，没有可靠的 block 信息，这里用行高中位数做间距阈值：
    同一视觉段落内的行间距通常小于 1.2 倍行高，跨段则更大。

    置信度接入筛选（两档）：
      - score < drop（默认 0.35）：视为噪声/误识别，不进正文，记入 dropped；
      - drop <= score < low（默认 0.55）：保留原文，记入 review 供人工复核。
    阈值依据（真实 12MB PDF 实测）：正常页最低分 0.596–0.789，
    强模糊（高斯 r=6）降到 0.600–0.756，故 low 取 0.55 不会误伤可读内容。
    两个阈值均可用环境变量 ZHENGLIU_OCR_DROP / ZHENGLIU_OCR_LOW 覆盖。
    返回 (段落列表, 报告)。
    """
    low = float(os.environ.get("ZHENGLIU_OCR_LOW", "0.55")) if low is None else low
    drop = float(os.environ.get("ZHENGLIU_OCR_DROP", "0.35")) if drop is None else drop
    lines, dropped = [], []
    for item in result or []:
        if len(item) < 2:
            continue
        text = _collapse_quad_line(str(item[1])).strip()
        if not text:
            continue
        try:
            score = float(item[2])
        except (IndexError, TypeError, ValueError):
            score = None
        if score is not None and score < drop:
            dropped.append({"text": text[:80], "score": round(score, 3)})
            continue
        try:
            box = item[0]
            xs = [float(p[0]) for p in box]
            ys = [float(p[1]) for p in box]
        except Exception:
            xs, ys = [0.0], [0.0]
        lines.append({"text": text, "y0": min(ys), "y1": max(ys),
                      "x0": min(xs), "x1": max(xs), "score": score})
    if not lines:
        return [], {"lines": 0, "paras": 0, "dropped": dropped, "review": [],
                    "thresholds": {"drop": drop, "low": low}}
    heights = sorted(max(1.0, l["y1"] - l["y0"]) for l in lines)
    h = heights[len(heights) // 2]
    paras, review, buf, prev = [], [], [], None

    def _flush():
        if not buf:
            return
        text = " ".join(x["text"] for x in buf)
        paras.append(text)
        scores = [x["score"] for x in buf if x["score"] is not None]
        if scores and min(scores) < low:
            review.append({"text": text[:120], "score": round(min(scores), 3)})

    for l in lines:
        new = _pdf_is_anchor(l["text"]) and bool(buf)
        if prev is not None and not new:
            if l["y0"] - prev["y1"] > max(4.0, 1.2 * h):
                new = True
        if new:
            _flush()
            buf = []
        buf.append(l)
        prev = l
    _flush()
    return paras, {"lines": len(lines) + len(dropped), "paras": len(paras),
                   "dropped": dropped, "review": review,
                   "thresholds": {"drop": drop, "low": low}}


def _ocr_pdf(pdf_path):
    """文本层为空时：PyMuPDF 渲染页面 + RapidOCR 识别，再按版面聚段。"""
    try:
        import pymupdf
        from rapidocr_onnxruntime import RapidOCR
    except Exception as e:
        raise ValueError("缺少 PyMuPDF 或 RapidOCR，无法 OCR") from e
    engine = RapidOCR()
    out, report = [], {"pages": 0, "lines": 0, "paras": 0,
                       "dropped": [], "review": [],
                       "thresholds": {"drop": None, "low": None}}
    with pymupdf.open(str(pdf_path)) as doc:
        for page in doc:
            report["pages"] += 1
            pix = page.get_pixmap(dpi=150)
            result, _ = engine(pix.tobytes("png"))
            paras, one = _ocr_paragraphs(result)
            out.extend(paras)
            report["lines"] += one["lines"]
            report["paras"] += one["paras"]
            report["dropped"].extend(one["dropped"])
            report["review"].extend(one["review"])
            report["thresholds"] = one["thresholds"]
    return out, report


def _vision_pdf(pdf_path, model="qwen3.5:4b", dpi=150):
    """文本层为空时：PyMuPDF 渲染页面 + 本地视觉模型转写。"""
    import base64
    import json
    import urllib.request
    import pymupdf
    doc = pymupdf.open(str(pdf_path))
    out = []
    prompt = "请把这一页的全部文字按原有顺序转写为纯文本，不要解释、不要总结。"
    for page in doc:
        pix = page.get_pixmap(dpi=dpi)
        b64 = base64.b64encode(pix.tobytes("png")).decode()
        payload = {
            "model": model,
            "messages": [{"role": "user", "content": prompt, "images": [b64]}],
            "stream": False, "think": False,
        }
        req = urllib.request.Request(
            "http://localhost:11434/api/chat",
            json.dumps(payload).encode("utf-8"),
            {"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=600) as r:
            data = json.load(r)
        text = (data.get("message") or {}).get("content") or ""
        out.extend(line for line in text.splitlines() if line.strip())
    return out


def _pdf_to_docx(pdf_path, out_path, pdf_mode="auto"):
    """PDF 转最小 docx：优先保留 pymupdf block 段落边界，文本缺失时回退。

    为什么要有 95% 完整性门槛：实测某些 PDF 的 pymupdf 文本层会丢字
    （88 页样本保留 86.7%），直接采用会把正文永久截断。因此先跑 pypdf
    作对照，pymupdf 修复后字数达到 pypdf 的 95% 才采用；否则保持旧的
    行级输出。扫描件没有文本层，仍走 OCR/视觉模型。

    返回处理信息（mode / paragraphs / chars / ocr 置信度报告），
    供上传预览展示与追溯；不影响原有转换行为。
    """
    info = {"mode": None, "paragraphs": 0, "chars": 0, "ocr": None}
    legacy, pypdf_err = [], None
    try:
        from pypdf import PdfReader
        reader = PdfReader(str(pdf_path))
        for page in reader.pages:
            text = page.extract_text() or ""
            text = _repair_pdf_text(text)
            legacy.extend(line for line in text.splitlines() if line.strip())
    except Exception as e:
        pypdf_err = e

    try:
        blocks = _pymupdf_paragraphs(pdf_path)
    except Exception:
        blocks = []
    paragraphs = None
    if blocks:
        legacy_len = _pdf_text_len(legacy)
        if legacy_len < 20 or _pdf_text_len(blocks) >= legacy_len * 0.95:
            paragraphs = blocks
    if paragraphs is None:
        paragraphs = legacy
        info["mode"] = "pypdf"
    else:
        info["mode"] = "text"

    if _pdf_text_len(paragraphs) < 20:
        if pdf_mode == "model":
            paragraphs = _vision_pdf(pdf_path)
            info["mode"] = "vision"
        else:
            paragraphs, report = _ocr_pdf(pdf_path)
            info["mode"] = "ocr"
            info["ocr"] = report
    if _pdf_text_len(paragraphs) < 20:
        if pypdf_err is not None and not blocks and not legacy:
            raise ValueError("缺少 pypdf，无法读取 PDF") from pypdf_err
        raise ValueError("PDF 没有可抽取的文本层，OCR/模型也未识别到文字")
    _write_min_docx(paragraphs, out_path)
    info["paragraphs"] = len(paragraphs)
    info["chars"] = _pdf_text_len(paragraphs)
    return info


def _doc_to_docx(doc_path, out_path):
    """Windows 上用 Word COM 转换；没有 Word 时尝试 LibreOffice。"""
    if out_path.exists():
        return
    in_q = str(doc_path).replace("'", "''")
    out_q = str(out_path).replace("'", "''")
    ps = ("$ErrorActionPreference='Stop';"
          "$w=New-Object -ComObject Word.Application;"
          "$w.Visible=$false;$w.DisplayAlerts=0;"
          f"$d=$w.Documents.Open('{in_q}');"
          f"$d.SaveAs2('{out_q}',16);$d.Close();$w.Quit()")
    r = subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                       capture_output=True, text=True, encoding="utf-8",
                       errors="replace", timeout=180)
    if out_path.exists():
        return
    soffice = shutil.which("soffice") or shutil.which("libreoffice")
    if soffice:
        subprocess.run([soffice, "--headless", "--convert-to", "docx",
                        "--outdir", str(out_path.parent), str(doc_path)],
                       capture_output=True, timeout=180)
        if out_path.exists():
            return
    tail = (r.stderr or r.stdout or "").strip().splitlines()[-2:]
    raise ValueError("DOC 转换失败，需要本机安装 Word 或 LibreOffice：" + " / ".join(tail))


def _current_sha(manifest):
    if not manifest:
        return None
    cur = next((v for v in manifest.get("versions") or []
                if v.get("version") == manifest.get("current_version")), {})
    return cur.get("sha256")


def _same_content_doc(sha, exclude=None):
    for m in list_datasets():
        if m["doc_id"] == exclude:
            continue
        if _current_sha(_read_manifest(m["doc_id"])) == sha:
            return m["doc_id"]
    return None


def stage_upload(filename, data, mode="auto", target_doc_id=None, pdf_mode="auto",
                 reprocess=False):
    """保存原文件并抽取到暂存区；返回预览（不发布）。

    mode: auto（默认）/ new（只新增）/ update（只更新）
    target_doc_id: mode=update 时可指定要更新的资料名（文件名可不同）
    """
    name = Path(filename or "").name
    suffix = Path(name).suffix.lower()
    if suffix not in (".docx", ".pdf", ".doc", ".csv", ".txt", ".md"):
        raise ValueError("支持 docx / pdf / doc / csv / txt / md；当前文件类型不支持")
    if len(data) > 60 * 1024 * 1024:
        raise ValueError("文件超过 60MB")
    file_doc_id = Path(name).stem.strip()
    if not file_doc_id:
        raise ValueError("文件名不能为空")
    doc_id = file_doc_id
    if mode == "update" and target_doc_id:
        known = {m["doc_id"] for m in list_datasets()}
        if target_doc_id not in known:
            raise ValueError("目标资料不存在")
        if target_doc_id in _builtin_ids():
            raise ValueError("内置资料不能作为更新目标")
        if AR.status(target_doc_id) == "archived":
            raise ValueError("目标资料已在回收站，请先恢复")
        doc_id = target_doc_id
    if doc_id in _builtin_ids():
        raise ValueError("与内置资料同名，请改名后再上传，避免覆盖基线")
    if AR.status(doc_id) == "archived":
        raise ValueError("该名称的资料已归档；请先恢复，或改名后再上传")
    sha = _sha256_bytes(data)
    existing = doc_id in {m["doc_id"] for m in list_datasets()}
    if mode == "new" and existing:
        raise ValueError("同名资料已存在，请选择“更新旧数据”或改名")
    if mode == "update" and not existing:
        raise ValueError("资料不存在，请选择“新增数据”")
    same = _same_content_doc(sha, exclude=doc_id if existing else None)
    if same:
        raise ValueError(f"内容与已有资料「{same}」完全相同，请勿重复录入；如需替换请用同名更新")
    if mode not in ("auto", "new", "update"):
        raise ValueError("mode 只能是 auto / new / update")

    job_id = f"job-{int(time.time())}-{uuid.uuid4().hex[:6]}"
    jobdir = STAGING / job_id
    jobdir.mkdir(parents=True, exist_ok=True)
    raw = jobdir / name
    raw.write_bytes(data)

    pdf_info = None
    try:
        if suffix == ".csv":
            records, types, samples, sem_stats, freeform = _extract_csv(
                raw, jobdir, doc_id, name)
        else:
            if suffix == ".pdf":
                converted = jobdir / "converted.docx"
                pdf_info = _pdf_to_docx(raw, converted, pdf_mode=pdf_mode)
            elif suffix == ".doc":
                converted = jobdir / "converted.docx"
                _doc_to_docx(raw, converted)
            elif suffix in (".txt", ".md"):
                converted = jobdir / "converted.docx"
                _txt_to_docx(raw, converted, strip_md=(suffix == ".md"))
            else:
                converted = raw
            records, types, samples, sem_stats, freeform = _extract_docx(
                converted, jobdir, doc_id, name)
    except Exception:
        shutil.rmtree(jobdir, ignore_errors=True)
        raise
    if existing:
        cur_sha = _current_sha(_read_manifest(doc_id))
        if cur_sha and cur_sha == sha and not reprocess:
            shutil.rmtree(jobdir, ignore_errors=True)
            raise ValueError(f"内容与当前资料「{doc_id}」完全相同，请勿重复提交")
    unchanged = False
    warnings = []
    if freeform.get("error"):
        warnings.append(f"自由文本解析未生效：{freeform['error']}")
    if freeform.get("unparsed"):
        warnings.append(
            f"{len(freeform['unparsed'])} 段医案未解析，原文已保留在记录未解析字段")
    if (sem_stats or {}).get("links_low"):
        warnings.append(
            f"{sem_stats['links_low']} 条低置信补链已留痕（不参与主检索）")
    if pdf_info and pdf_info.get("ocr"):
        ocr = pdf_info["ocr"]
        if ocr.get("dropped"):
            warnings.append(
                f"OCR 已丢弃 {len(ocr['dropped'])} 行极低置信文本（见预览明细）")
        if ocr.get("review"):
            warnings.append(
                f"OCR 有 {len(ocr['review'])} 行置信度偏低，已保留待复核")
    preview = {
        "job_id": job_id,
        "doc_id": doc_id,
        "title": doc_id,
        "filename": name,
        "format": suffix[1:],
        "record_count": len(records),
        "types": types,
        "samples": samples,
        "existing": existing,
        "unchanged": unchanged,
        "reprocess": bool(reprocess and existing),
        "mode": mode,
        "semantic": sem_stats,
        "freeform": freeform,
        "pdf": pdf_info,
        "warnings": warnings,
        "sha256": sha,
        "size": len(data),
        "created_at": time.time(),
    }
    (jobdir / "preview.json").write_text(
        json.dumps(preview, ensure_ascii=False, indent=1), encoding="utf-8")
    return preview


def publish(job_id):
    jobdir = STAGING / job_id
    preview_path = jobdir / "preview.json"
    if not preview_path.exists():
        raise ValueError("预览不存在或已过期，请重新上传")
    preview = json.loads(preview_path.read_text(encoding="utf-8"))
    if preview.get("unchanged"):
        shutil.rmtree(jobdir, ignore_errors=True)
        return _read_manifest(preview["doc_id"]) or {
            "doc_id": preview["doc_id"], "record_count": preview["record_count"],
            "types": preview["types"], "current_version": None,
        }
    records_path = jobdir / "records.jsonl"
    if not records_path.exists():
        raise ValueError("暂存记录不存在")
    doc_id = preview["doc_id"]
    dataset_dir = DATASETS / doc_id
    old = _read_manifest(doc_id) or {}
    versions = list(old.get("versions") or [])
    # 旧版本统一加「旧~」前缀（上一版「新~」降为「旧~」），新版本用「新~」
    for v in versions:
        nv = v.get("version") or ""
        if not nv or nv.startswith("旧~"):
            continue
        target_v = "旧~" + nv[2:] if nv.startswith("新~") else "旧~" + nv
        src = dataset_dir / "versions" / nv
        dst = dataset_dir / "versions" / target_v
        if src.exists() and not dst.exists() and nv != target_v:
            shutil.move(str(src), str(dst))
        v["version"] = target_v
    version = f"新~v{time.strftime('%Y%m%d-%H%M%S')}-{preview['sha256'][:6]}"
    version_dir = dataset_dir / "versions" / version
    version_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(records_path, version_dir / "records.jsonl")
    raw_dir = dataset_dir / "raw"
    raw_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(jobdir / preview["filename"], raw_dir / preview["filename"])

    versions = [v for v in versions if v.get("version") != version]
    versions.append({
        "version": version,
        "record_count": preview["record_count"],
        "types": preview["types"],
        "sha256": preview["sha256"],
        "filename": preview["filename"],
        "created_at": time.time(),
    })
    manifest = {
        "doc_id": doc_id,
        "title": preview["title"],
        "layer": "managed",
        "format": preview.get("format") or "docx",
        "created_at": old.get("created_at") or time.time(),
        "updated_at": time.time(),
        "current_version": version,
        "record_count": preview["record_count"],
        "types": preview["types"],
        "semantic": preview.get("semantic"),
        "versions": versions,
    }
    dataset_dir.mkdir(parents=True, exist_ok=True)
    (dataset_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")

    import docs_db
    import web_store
    docs_db.build()
    defaults = [d["doc_id"] for d in docs_db.doc_summary()
                if d.get("layer") in ("input", "managed")]
    active = web_store.active_scope(defaults)
    if doc_id not in active:
        active.append(doc_id)
        web_store.set_active_scope(active)

    _reload_caches()
    shutil.rmtree(jobdir, ignore_errors=True)
    # 双写主存库（A 方案第二步）：失败不阻断发布，事后再用 store_db --verify 核对
    try:
        import store_db
        store_db.sync_doc(manifest.get("doc_id"))
    except Exception:
        pass
    return manifest


def delete_dataset(doc_id):
    """把上传资料移到回收站（软删除）：用户端不可再选，可恢复或彻底删除。原件与版本保留到彻底删除。"""
    import archive_registry as AR
    if doc_id in _builtin_ids():
        raise ValueError("内置资料不能在这里删除；请用入库资料区的归档")
    if not _manifest_path(doc_id).exists():
        raise ValueError("数据集不存在")
    if AR.status(doc_id) == "archived":
        raise ValueError("该资料已在回收站")
    r = archive_doc(doc_id)
    return {"ok": True, "doc_id": doc_id, "archived": True,
            "record_count": r["record_count"], "archive_id": r["archive_id"]}


def _safe_name(doc_id):
    return re.sub(r'[\\/:*?"<>|\s]+', "_", doc_id).strip("_") or "doc"


def _tech_ids(doc_id):
    ids = set()
    p = CIR / "techniques_linked.jsonl"
    if not p.exists():
        return ids
    for line in p.open(encoding="utf-8"):
        line = line.strip()
        if not line:
            continue
        r = json.loads(line)
        if (r.get("source") or {}).get("doc_id") == doc_id:
            ids.add(r.get("record_id"))
    return ids


def _doc_records(doc_id):
    """按单份摘出记录：{文件名: [记录]}；关系边按 from（技术 record_id）归属。"""
    out, tech = {}, None
    for name in BASELINE_FILES:
        p = CIR / name
        if not p.exists():
            continue
        for line in p.open(encoding="utf-8"):
            line = line.strip()
            if not line:
                continue
            r = json.loads(line)
            if name == "relations_tech.jsonl":
                if tech is None:
                    tech = _tech_ids(doc_id)
                if r.get("from") not in tech:
                    continue
            elif (r.get("source") or {}).get("doc_id") != doc_id:
                continue
            out.setdefault(name, []).append(r)
    return out


def _active_defaults():
    import docs_db
    return [d["doc_id"] for d in docs_db.doc_summary()
            if d.get("layer") in ("input", "managed")
            and AR.status(d["doc_id"]) != "archived"]


def archive_doc(doc_id):
    """单份软归档：记录留在 CIR，移出活跃台账，保留快照与时间线。
    managed 资料的记录存在 datasets/<doc_id>/ 下，整目录快照。
    """
    import docs_db
    import web_store
    rows = {d["doc_id"]: d for d in docs_db.doc_summary()}
    if doc_id not in rows:
        raise ValueError("资料不存在")
    if rows[doc_id].get("layer") == "spec":
        raise ValueError("规范层（手册）不参与用户侧，不能归档")
    st = AR.status(doc_id)
    if st == "archived":
        raise ValueError("该资料已归档，如需归档请先恢复")
    if st == "purged":
        raise ValueError("该资料已彻底删除，无法归档")
    managed = (DATASETS / doc_id / "manifest.json").exists()
    aid = f"{time.strftime('%Y%m%d-%H%M%S')}_{_safe_name(doc_id)}"
    adir = ARCHIVE_ROOT / aid
    sdir = adir / "snapshot"
    sdir.mkdir(parents=True, exist_ok=True)
    if managed:
        shutil.move(str(DATASETS / doc_id), str(adir / "dataset"))
        snap = {}
    else:
        snap = _doc_records(doc_id)
        if not snap:
            raise ValueError("没有找到该资料的 CIR 记录")
        for name, recs in snap.items():
            (sdir / name).write_text(
                "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in recs),
                encoding="utf-8")
        _remove_doc_records(doc_id)
    meta = {
        "doc_id": doc_id, "archive_id": aid,
        "archived_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "layer": rows[doc_id].get("layer"),
        "record_count": rows[doc_id]["record_count"],
        "types": rows[doc_id]["types"],
        "kind": "managed" if managed else "cir",
        "files": {k: len(v) for k, v in snap.items()},
    }
    (adir / "meta.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
    AR.add_event(doc_id, "archive",
                 record_count=rows[doc_id]["record_count"],
                 types=rows[doc_id]["types"], layer=rows[doc_id].get("layer"),
                 snapshot=aid)
    docs_db.build()
    active = [x for x in web_store.active_scope(_active_defaults()) if x != doc_id]
    web_store.set_active_scope(active)
    _reload_caches()
    try:
        import store_db
        store_db.mark_archived(doc_id)
    except Exception:
        pass
    return {"ok": True, "doc_id": doc_id, "archive_id": aid,
            "record_count": rows[doc_id]["record_count"]}


def _remove_doc_records(doc_id):
    """从 CIR 文件移除该资料的全部记录（归档用）。返回各文件移除条数。"""
    removed = {}
    for name in BASELINE_FILES:
        p = CIR / name
        if not p.exists():
            continue
        keep, drop = [], 0
        for line in p.open(encoding="utf-8"):
            line = line.strip()
            if not line:
                continue
            r = json.loads(line)
            if name == "relations_tech.jsonl":
                if r.get("from") in _tech_ids(doc_id):
                    drop += 1
                    continue
            elif (r.get("source") or {}).get("doc_id") == doc_id:
                drop += 1
                continue
            keep.append(r)
        if drop:
            tmp = p.with_suffix(".tmp")
            tmp.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in keep),
                           encoding="utf-8")
            tmp.replace(p)
            removed[name] = drop
    return removed


def _restore_records(snap_dir, target):
    """把快照记录写回 CIR（target 为目标 doc_id）。
    若主库已有该资料记录（旧归档未删），跳过以免重复。"""
    if _doc_records(target):
        return
    for name in BASELINE_FILES:
        src = snap_dir / name
        if not src.exists():
            continue
        with (CIR / name).open("a", encoding="utf-8") as f:
            for line in src.open(encoding="utf-8"):
                line = line.strip()
                if not line:
                    continue
                r = json.loads(line)
                if name != "relations_tech.jsonl":
                    r.setdefault("source", {})["doc_id"] = target
                f.write(json.dumps(r, ensure_ascii=False) + "\n")


def _restore_copy(doc_id, snap_dir):
    """同名冲突时恢复为副本：新 doc_id，记录 id 也重写，避免与原条目撞车。"""
    ts = time.strftime("%Y%m%d-%H%M%S")
    new_id = f"{doc_id}（恢复 {ts}）"
    rid_map = {}
    names = [n for n in BASELINE_FILES if n != "relations_tech.jsonl"]
    names += ["relations_tech.jsonl"]
    for name in names:
        src = snap_dir / name
        if not src.exists():
            continue
        out = []
        for line in src.open(encoding="utf-8"):
            line = line.strip()
            if not line:
                continue
            r = json.loads(line)
            if name == "relations_tech.jsonl":
                if r.get("from") in rid_map:
                    r["from"] = rid_map[r["from"]]
                else:
                    continue
            else:
                old = r.get("record_id") or r.get("case_id")
                r.setdefault("source", {})["doc_id"] = new_id
                if old:
                    new_rid = f"{old}-r{ts}"
                    if "case_id" in r:
                        r["case_id"] = new_rid
                    else:
                        r["record_id"] = new_rid
                    rid_map[old] = new_rid
            out.append(r)
        if out:
            dst = CIR / name
            with dst.open("a", encoding="utf-8") as f:
                for r in out:
                    f.write(json.dumps(r, ensure_ascii=False) + "\n")
    return new_id


def _copy_dataset_dir(src, dst, new_id):
    """复制 managed 资料目录并改 doc_id（同名冲突时生成副本）。"""
    shutil.copytree(src, dst)
    mpath = dst / "manifest.json"
    m = json.loads(mpath.read_text(encoding="utf-8"))
    m["doc_id"] = new_id
    m["title"] = new_id
    mpath.write_text(json.dumps(m, ensure_ascii=False, indent=1), encoding="utf-8")
    for rpath in (dst / "versions").glob("*/records.jsonl"):
        out = []
        for line in rpath.open(encoding="utf-8"):
            line = line.strip()
            if not line:
                continue
            r = json.loads(line)
            r.setdefault("source", {})["doc_id"] = new_id
            out.append(r)
        rpath.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in out),
                         encoding="utf-8")


def restore_doc(doc_id):
    """恢复一份归档；同名冲突时按“生成副本”处理。"""
    import docs_db
    import web_store
    if AR.status(doc_id) != "archived":
        raise ValueError("该资料不在归档状态")
    e = AR.entry(doc_id) or {}
    adir = ARCHIVE_ROOT / (e.get("snapshot") or "")
    dsrc = adir / "dataset"
    if dsrc.exists():
        conflict = (DATASETS / doc_id / "manifest.json").exists()
        target = doc_id
        if conflict:
            target = f"{doc_id}（恢复 {time.strftime('%Y%m%d-%H%M%S')}）"
            _copy_dataset_dir(dsrc, DATASETS / target, target)
        else:
            shutil.copytree(dsrc, DATASETS / doc_id)
        AR.add_event(doc_id, "restore", restored_as=target if conflict else None)
        docs_db.build()
        active = list(web_store.active_scope(_active_defaults()))
        if conflict:
            active = [x for x in active if x != doc_id]
        if target not in active:
            active.append(target)
        web_store.set_active_scope(active)
        _reload_caches()
        try:
            import store_db
            store_db.sync_doc(target)
            if conflict:
                store_db.drop_doc(doc_id)
        except Exception:
            pass
        return {"ok": True, "doc_id": doc_id, "restored_as": target, "copied": conflict}
    snap_dir = adir / "snapshot"
    conflict = (DATASETS / doc_id / "manifest.json").exists()
    target = doc_id
    if conflict:
        if not snap_dir.exists():
            raise ValueError("归档快照缺失，无法生成副本")
        target = _restore_copy(doc_id, snap_dir)
    else:
        _restore_records(snap_dir, doc_id)
    AR.add_event(doc_id, "restore", restored_as=target if conflict else None)
    docs_db.build()
    active = list(web_store.active_scope(_active_defaults()))
    if conflict:
        active = [x for x in active if x != doc_id]
    if target not in active:
        active.append(target)
    web_store.set_active_scope(active)
    _reload_caches()
    try:
        import store_db
        store_db.sync_doc(target)
        if conflict:
            store_db.drop_doc(doc_id)
    except Exception:
        pass
    return {"ok": True, "doc_id": doc_id, "restored_as": target, "copied": conflict}


def purge_archive(doc_id):
    """彻底删除：从 CIR 真正移除该份记录并清掉快照；事件历史保留。"""
    import docs_db
    import web_store
    if AR.status(doc_id) != "archived":
        raise ValueError("只能彻底删除已归档资料")
    tech = _tech_ids(doc_id)
    removed = {}
    for name in BASELINE_FILES:
        p = CIR / name
        if not p.exists():
            continue
        keep, drop = [], 0
        for line in p.open(encoding="utf-8"):
            line = line.strip()
            if not line:
                continue
            r = json.loads(line)
            if name == "relations_tech.jsonl":
                if r.get("from") in tech:
                    drop += 1
                    continue
            elif (r.get("source") or {}).get("doc_id") == doc_id:
                drop += 1
                continue
            keep.append(r)
        if drop:
            tmp = p.with_suffix(".tmp")
            tmp.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in keep),
                           encoding="utf-8")
            tmp.replace(p)
            removed[name] = drop
    e = AR.entry(doc_id) or {}
    snap = e.get("snapshot")
    if snap:
        shutil.rmtree(ARCHIVE_ROOT / snap, ignore_errors=True)
    ddir = DATASETS / doc_id
    if (ddir / "manifest.json").exists():
        shutil.rmtree(ddir, ignore_errors=True)
    AR.add_event(doc_id, "purge", removed=removed)
    docs_db.build()
    active = [x for x in web_store.active_scope(_active_defaults()) if x != doc_id]
    web_store.set_active_scope(active)
    _reload_caches()
    try:
        import store_db
        store_db.drop_doc(doc_id)
    except Exception:
        pass
    return {"ok": True, "doc_id": doc_id, "removed": removed}


def list_archives():
    """归档清单：含录入 / 归档 / 恢复 / 彻底删除时间。"""
    import docs_db
    rows = {d["doc_id"]: d for d in docs_db.doc_summary()}
    out = []
    for e in AR.all_entries():
        r = rows.get(e["doc_id"]) or {}
        e["title"] = e["doc_id"]
        e["ingested_at"] = r.get("ingested_at") or e.get("ingested_at")
        e["layer"] = e.get("layer") or r.get("layer")
        out.append(e)
    out.sort(key=lambda x: (x.get("archived_at") or "", x["doc_id"]), reverse=True)
    return out


def set_doc_mark(doc_id, mark):
    """设置/清除资料标记（仅显示用，不改记录、不改 doc_id）。"""
    import docs_db
    return docs_db.set_mark(doc_id, mark)


def clear_purged_entries():
    """清掉回收站里「已彻底删除」的历史条目（服务启动时调用）。"""
    import archive_registry as AR
    return {"cleared": AR.clear_purged()}


def _reload_caches():
    """发布/删除后清掉进程内缓存，下一次请求读到新数据。"""
    try:
        import search as S
        S._LAYER = None
        S._DF = None
    except Exception:
        pass
    try:
        import records_index as RI
        RI.build()
    except Exception:
        pass
    try:
        import compose as C
        C._DUP = None
    except Exception:
        pass
    try:
        import search_regimen as R
        R.reload()
    except Exception:
        pass


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--delete", default=None)
    a = ap.parse_args()
    if a.delete:
        print(json.dumps(delete_dataset(a.delete), ensure_ascii=False))
        return 0
    for m in list_datasets():
        print(json.dumps(m, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
