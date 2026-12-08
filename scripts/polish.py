# -*- coding: utf-8 -*-
"""polish.py —— 5.7 润色（模型只改措辞，事实签名不变才放行）

设计前提：
  1. 本地两个 4B 模型都会**删掉"（原文未提及）"这类限定语**，也会把
     "不头疼"改写成"无头痛"——语义没错，但字面校验会误判。
  2. 所以润色**只作用于"小结句"**，绝不碰约束、免责、原文引用。
  3. 判定用四类确定性检查：
       数字集合不变 / 必留词（方名·专家·药名·穴名）全在 /
       否定词数量不减少 / 长度比在 0.75–1.35
     任何一条不过 → 回退模板原文，不报错。
  4. 默认关闭（设计 C5/B3）。开启方式：环境变量 ZHENGLIU_POLISH=1 或 --polish。

模型选择（本地实测）：
  qwen3:4b-instruct-2507  改写明显（"共7项"/"应慎用"），1s 级
  qwen3.5:4b              偏保守，常原样返回
  默认用前者；OLLAMA_HOST 可换。模型不可用时静默回退模板。

用法：
    python scripts/polish.py "人参15克、黄耆20克"   # 直接看一段的改写结果
"""
import json
import os
import re
import sys
import urllib.error
import urllib.request

HOST = os.environ.get("OLLAMA_HOST", "http://127.0.0.1:11434").rstrip("/")
MODEL = os.environ.get("ZHENGLIU_POLISH_MODEL", "qwen3:4b-instruct-2507-q4_K_M")
ENABLED = os.environ.get("ZHENGLIU_POLISH", "") == "1"

PROMPT = """你是医学文献的改写助手。把用户给的句子改写得更顺口，但事实一个字都不能动。
硬规则：
1. 所有数字、单位、药名、穴名、方名、人名必须原样保留，不能改、不能删、不能换算。
2. 不得新增原文没有的判断、病因、疗效承诺。
3. 不得使用"你得了""确诊""根治""加量""减半""保证"等表述。
4. 不得省略"未记载""不能""未提及""不"等否定与限定词。
5. 只输出改写后的句子，不要解释、不要加引号。
"""

# 否定/限定词：数量只能不减
NEG_WORDS = ["不", "无", "未", "没有", "非", "禁", "忌", "勿", "慎"]
BAD = re.compile(r"你得了|确诊为|根治|加量|减半|保证治愈|一定会好")


def available(timeout=2.0):
    try:
        with urllib.request.urlopen(f"{HOST}/api/tags", timeout=timeout) as r:
            return r.status == 200
    except (urllib.error.URLError, OSError, ValueError):
        return False


def generate(text, model=None, timeout=60):
    body = json.dumps({
        "model": model or MODEL,
        "messages": [{"role": "system", "content": PROMPT},
                     {"role": "user", "content": text}],
        "stream": False,
        "think": False,          # 实测：开思考 22–31s 且正文输出为空，不可用
        "keep_alive": os.environ.get("ZHENGLIU_KEEP_ALIVE", "30m"),
        "options": {"temperature": 0, "num_ctx": 2048},
    }).encode()
    req = urllib.request.Request(f"{HOST}/api/chat", data=body,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        d = json.loads(r.read().decode())
    return (d.get("message", {}).get("content") or "").strip()


def verify(source, polished, must_keep=()):
    """四类确定性检查。返回 (ok, reasons)"""
    reasons = []
    if not polished:
        return False, ["空输出"]
    nums_s = re.findall(r"\d+(?:\.\d+)?", source)
    nums_p = re.findall(r"\d+(?:\.\d+)?", polished)
    if [n for n in nums_s if n not in nums_p]:
        reasons.append("数字缺失：" + ",".join(n for n in nums_s if n not in nums_p)[:60])
    if [n for n in nums_p if n not in nums_s]:
        reasons.append("凭空多出数字：" + ",".join(n for n in nums_p if n not in nums_s)[:60])
    miss = [m for m in must_keep if m and m not in polished]
    if miss:
        reasons.append("必留词缺失：" + "、".join(miss)[:60])
    n_s = sum(source.count(w) for w in NEG_WORDS)
    n_p = sum(polished.count(w) for w in NEG_WORDS)
    if n_p < n_s:
        reasons.append(f"否定/限定词减少 {n_s}→{n_p}")
    ratio = len(polished) / max(1, len(source))
    if not (0.75 <= ratio <= 1.35):
        reasons.append(f"长度比异常 {ratio:.2f}")
    if BAD.search(polished):
        reasons.append("出现禁语")
    return not reasons, reasons


def polish(text, must_keep=(), model=None, enabled=None):
    """改措辞不改事实。任何异常都回退原文，不向上抛。

    返回 (最终文本, info)；info 里写明是"改了"还是"回退及原因"。
    """
    on = ENABLED if enabled is None else enabled
    if not on:
        return text, {"applied": False, "reason": "未开启"}
    try:
        out = generate(text, model)
    except Exception as e:                     # 模型挂了不该影响出答案
        return text, {"applied": False, "reason": f"模型不可用：{type(e).__name__}"}
    ok, reasons = verify(text, out, must_keep)
    if ok and out == text:
        # 模型原样返回：等于没润色，别报 applied=true（否则没法统计真实改写率）
        return text, {"applied": False, "reason": "模型未改动"}
    if not ok:
        return text, {"applied": False, "reason": "；".join(reasons)}
    return out, {"applied": True, "model": model or MODEL}


def main():
    text = " ".join(sys.argv[1:]) or "该条未记载禁忌，不能据此认为安全。"
    out, info = polish(text, must_keep=[], enabled=True)
    print("原文:", text)
    print("结果:", out)
    print("判定:", json.dumps(info, ensure_ascii=False))


if __name__ == "__main__":
    main()
