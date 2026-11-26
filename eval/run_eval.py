#!/usr/bin/env python3
"""Оценка качества ответов НОПик RAG через POST /api/ask.

Запуск:
    python eval/run_eval.py                 # все 50 вопросов, боевой сервис
    python eval/run_eval.py --limit 5       # первые 5
    python eval/run_eval.py --base-url http://127.0.0.1:8765

Тело запроса ровно как у расширения: {"question": ...} (product по умолчанию "buh" на сервере).
Оценка эвристическая, без внешних LLM: ответ считается "по теме", если он не является
отказом/заглушкой и содержит хотя бы один признак из expect_any. Поле manual в отчёте
оставлено для ручной проверки выборки. Только стандартная библиотека.

Внимание: каждый запрос попадает в qa_log/kb_queue и Tier-0 кэш сервера.
"""
import argparse
import json
import statistics
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).parent
REFUSALS = (
    "ответ не найден в базе знаний",
    "информация по этому вопросу не найдена",
    "не удалось найти информацию",
)


def ask(base_url, question, timeout):
    body = json.dumps({"question": question}, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        base_url.rstrip("/") + "/api/ask",
        data=body,
        headers={"Content-Type": "application/json; charset=utf-8"},
        method="POST",
    )
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = json.loads(r.read().decode("utf-8"))
            return {"status": r.status, "seconds": round(time.time() - t0, 2), "data": data}
    except urllib.error.HTTPError as e:
        return {"status": e.code, "seconds": round(time.time() - t0, 2), "error": e.read().decode("utf-8", "replace")[:300]}
    except Exception as e:  # сеть, таймаут
        return {"status": 0, "seconds": round(time.time() - t0, 2), "error": str(e)[:300]}


def judge(item, res):
    data = res.get("data") or {}
    answer = (data.get("answer") or "").strip()
    low = answer.lower()
    refused = (not answer) or any(m in low for m in REFUSALS)
    hits = [k for k in item["expect_any"] if k.lower() in low]
    has_source = "http" in low or bool(data.get("sources"))
    return {
        "answered": bool(answer) and not refused,
        "refused": refused,
        "on_topic": (not refused) and bool(hits),
        "hits": hits,
        "has_source": has_source,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="https://nopikreport.com")
    ap.add_argument("--questions", default=str(HERE / "questions.jsonl"))
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--workers", type=int, default=2)
    ap.add_argument("--timeout", type=int, default=60)
    ap.add_argument("--tag", default="baseline")
    args = ap.parse_args()

    items = [json.loads(l) for l in open(args.questions, encoding="utf-8") if l.strip()]
    if args.limit:
        items = items[: args.limit]

    def work(item):
        res = ask(args.base_url, item["question"], args.timeout)
        return item, res, judge(item, res)

    with ThreadPoolExecutor(max_workers=args.workers) as ex:
        rows = list(ex.map(work, items))

    outdir = HERE / "results"
    outdir.mkdir(exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    raw = outdir / f"{args.tag}-{stamp}.jsonl"
    with open(raw, "w", encoding="utf-8", newline="\n") as f:
        for item, res, j in rows:
            f.write(json.dumps({**item, "response": res, "judge": j}, ensure_ascii=False) + "\n")

    n = len(rows)
    ok = [r for r in rows if r[1]["status"] == 200]
    times = sorted(r[1]["seconds"] for r in ok) or [0]
    p90 = times[min(len(times) - 1, int(len(times) * 0.9))]
    stat = lambda cond: sum(1 for r in rows if cond(r))
    summary = {
        "n": n,
        "http_ok": len(ok),
        "answered": stat(lambda r: r[2]["answered"]),
        "refused": stat(lambda r: r[2]["refused"]),
        "on_topic": stat(lambda r: r[2]["on_topic"]),
        "with_source": stat(lambda r: r[2]["on_topic"] and r[2]["has_source"]),
        "p50_s": statistics.median(times),
        "p90_s": p90,
        "by_category": {},
        "by_source": {},
    }
    for cat in sorted({r[0]["category"] for r in rows}):
        sub = [r for r in rows if r[0]["category"] == cat]
        summary["by_category"][cat] = f"{sum(1 for r in sub if r[2]['on_topic'])}/{len(sub)}"
    for r in rows:
        s = ((r[1].get("data") or {}).get("source")) or "error"
        s = s.split(":")[0]
        summary["by_source"][s] = summary["by_source"].get(s, 0) + 1
    summary["on_topic_pct"] = round(100 * summary["on_topic"] / n, 1)

    md = [f"# Eval {args.tag} {stamp}", "", f"База: {args.base_url}", "", "```json", json.dumps(summary, ensure_ascii=False, indent=2), "```", "",
          "| id | кат | вопрос | HTTP | с | источник | тема | признаки | manual |", "|---|---|---|---|---|---|---|---|---|"]
    for item, res, j in rows:
        d = res.get("data") or {}
        md.append(f"| {item['id']} | {item['category']} | {item['question']} | {res['status']} | {res['seconds']} | {d.get('source','')} | "
                  f"{'да' if j['on_topic'] else ('отказ' if j['refused'] else 'нет')} | {', '.join(j['hits'])} |  |")
    md += ["", "## Ответы (для ручной проверки)", ""]
    for item, res, j in rows:
        d = res.get("data") or {}
        md += [f"### {item['id']}. {item['question']}", "", (d.get("answer") or res.get("error") or "").strip()[:1500], ""]
    rep = outdir / f"{args.tag}-{stamp}.md"
    rep.write_text("\n".join(md), encoding="utf-8", newline="\n")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    print("отчёт:", rep)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
