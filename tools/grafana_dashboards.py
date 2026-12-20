#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""T-P9-03：可复现地生成 LLM 监控盘与 FinOps 下钻盘（零第三方依赖）。

生成物默认写入 token-proxy-dev/docs/grafana_dashboards/（本任务独占的新
目录），不改动 da-hub/deploy/monitor 下既有大盘；需要部署时由运维显式
复制生成物到 Grafana provisioning 目录。--check 用于 CI 校验生成物与
脚本一致，并逐项核对 PromQL 引用的指标/标签是否真实存在于 app/metrics.py。

借鉴与裁剪（2026-12-10 检索）：
- Grafana 官方 Best practices
  https://grafana.com/docs/grafana/v13.3/visualizations/dashboards/build-dashboards/best-practices
  采纳：大盘回答明确问题、RED 方法、模板变量与层级下钻、版本化 JSON、
  面板描述、独立实例试用后再上生产。裁剪：不在浏览器编辑、不自动写生产
  provisioning（本批次无真实 Grafana 渲染环境）。
- grafanalib（Weaveworks，GitHub）
  https://github.com/weaveworks/grafanalib
  采纳：用脚本生成大盘、保证风格一致并可进版本控制。裁剪：不引入第三方
  包，使用标准库直接产出 Grafana schema JSON，离线可复现。
"""
from __future__ import annotations

import argparse
import ast
import json
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
DEFAULT_OUT = REPO / "docs" / "grafana_dashboards"
DEFAULT_METRICS = REPO / "da-hub" / "app" / "metrics.py"
DS_UID = "da-hub-prom"
IV = "$__rate_interval"          # Grafana 自适应速率窗口，避免固定窗口锯齿
ALLOWED_EXTRA_LABELS = {"instance", "job", "le"}  # scrape/histogram 注入
# render() 末尾额外输出的内建指标，不在 _Counter/_Histogram 赋值语句里
EXTRA_METRICS = {"da_hub_build_info": ()}

METRIC_RE = re.compile(r"(?<![\w:])((?:da_hub|ai_llm)_[A-Za-z0-9_:]+)")
# 指标名 + 紧随其后的选择器，逐项核对标签，避免跨 term 误判
METRIC_SELECTOR_RE = re.compile(
    r"(?<![\w:])((?:da_hub|ai_llm)_[A-Za-z0-9_:]+)(\{[^}]*\})?")
LABEL_RE = re.compile(r"([a-zA-Z_][a-zA-Z0-9_]*)\s*(?:=~?|!=)")
LABEL_VALUES_RE = re.compile(
    r"label_values\(\s*((?:da_hub|ai_llm)_[A-Za-z0-9_:]+)\s*,\s*"
    r"([a-zA-Z_][a-zA-Z0-9_]*)\s*\)")

_ids = [0]


def _nid() -> int:
    _ids[0] += 1
    return _ids[0]


def _ds(uid: str) -> dict:
    return {"type": "prometheus", "uid": uid}


def _var(name, label, query, uid, refresh=2):
    return {"name": name, "label": label, "type": "query",
            "datasource": _ds(uid), "query": query, "refresh": refresh,
            "includeAll": True, "multi": True,
            "current": {"text": "All", "value": "$__all"}}


def _textbox(name, label, default, description):
    return {"name": name, "label": label, "type": "textbox",
            "query": default, "current": {"text": default, "value": default},
            "description": description}


def _row(title, y, desc=""):
    return {"id": _nid(), "type": "row", "title": title,
            "description": desc,
            "gridPos": {"h": 1, "w": 24, "x": 0, "y": y}}


def _targets(exprs, uid, legend=None, fmt=None, instant=False):
    if isinstance(exprs, str):
        exprs = [exprs]
    legend = legend or [f"{{{{ {i} }}}}" for i in range(len(exprs))]
    out = []
    for i, expr in enumerate(exprs):
        t = {"refId": chr(65 + i), "datasource": _ds(uid), "expr": expr,
             "legendFormat": legend[i]}
        if fmt:
            t["format"] = fmt
        if instant:
            t["instant"] = True
        out.append(t)
    return out


def _timeseries(title, x, y, exprs, uid, *, unit="reqps", w=6, h=7,
                legend=None, stacked=False, desc=""):
    return {
        "id": _nid(), "type": "timeseries", "title": title,
        "description": desc, "datasource": _ds(uid),
        "gridPos": {"h": h, "w": w, "x": x, "y": y},
        "fieldConfig": {"defaults": {
            "unit": unit, "decimals": 2,
            "custom": {"drawStyle": "line", "lineWidth": 1,
                       "fillOpacity": 18 if stacked else 3,
                       "stacking": {"mode": "normal" if stacked else "none"},
                       "showPoints": "never"}}},
        "options": {"legend": {"displayMode": "list", "placement": "bottom",
                               "showLegend": True},
                    "tooltip": {"mode": "multi", "sort": "desc"}},
        "targets": _targets(exprs, uid, legend=legend),
    }


def _stat(title, x, y, expr, uid, *, unit="reqps", w=4, h=4, desc=""):
    return {
        "id": _nid(), "type": "stat", "title": title, "description": desc,
        "datasource": _ds(uid), "gridPos": {"h": h, "w": w, "x": x, "y": y},
        "fieldConfig": {"defaults": {"unit": unit, "decimals": 2,
                                     "color": {"mode": "thresholds"},
                                     "thresholds": {"mode": "absolute",
                                                    "steps": [{"color": "green",
                                                               "value": None}]}},
                        "overrides": []},
        "options": {"reduceOptions": {"calcs": ["lastNotNull"]},
                    "graphMode": "area"},
        "targets": _targets(expr, uid),
    }


def _table(title, x, y, expr, uid, *, unit="short", w=12, h=8, desc=""):
    return {
        "id": _nid(), "type": "table", "title": title, "description": desc,
        "datasource": _ds(uid), "gridPos": {"h": h, "w": w, "x": x, "y": y},
        "fieldConfig": {"defaults": {"unit": unit, "decimals": 2},
                        "overrides": []},
        "options": {"showHeader": True},
        "targets": _targets(expr, uid, fmt="table", instant=True),
    }


def _text(title, x, y, content, *, w=24, h=4, desc=""):
    return {"id": _nid(), "type": "text", "title": title, "description": desc,
            "gridPos": {"h": h, "w": w, "x": x, "y": y},
            "options": {"mode": "markdown", "content": content}}


def _filters() -> str:
    return ('model=~"$model",consumer=~"$consumer",project=~"$project",'
            'channel=~"$channel",instance=~"$instance"')


def build_llm(uid: str) -> dict:
    p, y = [], 0
    p.append(_row("RED 请求面（Rate / Errors / Duration）", y)); y += 1
    p.append(_stat("LLM QPS", 0, y,
                   'sum(rate(ai_llm_requests_total{instance=~"$instance"}[5m]))',
                   uid))
    p.append(_stat("网关 5xx 占比（HTTP 代理口径）", 4, y,
                   'sum(rate(da_hub_http_requests_total{group="gateway",'
                   'status_class="5xx",instance=~"$instance"}[5m])) / '
                   'clamp_min(sum(rate(da_hub_http_requests_total{group="gateway",'
                   'instance=~"$instance"}[5m])), 0.001)',
                   uid, unit="percentunit"))
    p.append(_stat("TTFT P95", 8, y,
                   "histogram_quantile(0.95, sum(rate("
                   'ai_llm_ttft_seconds_bucket{instance=~"$instance"}'
                   "[5m])) by (le))", uid, unit="s"))
    p.append(_stat("TPOT P95", 12, y,
                   "histogram_quantile(0.95, sum(rate("
                   'ai_llm_tpot_seconds_bucket{instance=~"$instance"}'
                   "[5m])) by (le))", uid, unit="s"))
    p.append(_stat("模型指纹不一致速率", 16, y,
                   'sum(rate(ai_llm_model_mismatch_total{instance=~"$instance"}'
                   "[5m]))", uid, unit="reqps"))
    p.append(_stat("Fallback 速率", 20, y,
                   'sum(rate(ai_llm_fallback_total{instance=~"$instance"}[5m]))',
                   uid))
    y += 4
    p.append(_timeseries("QPS（按模型 Top10）", 0, y,
                         'topk(10, sum(rate(ai_llm_requests_total{'
                         'model=~"$model",instance=~"$instance"}'
                         f'[{IV}])) by (model))',
                         uid, legend="{{model}}"))
    p.append(_timeseries("QPS（按渠道）", 6, y,
                         'sum(rate(ai_llm_requests_total{'
                         'channel=~"$channel",instance=~"$instance"}'
                         f'[{IV}])) by (channel)',
                         uid, legend="{{channel}}"))
    p.append(_timeseries("Fallback（按原因堆叠）", 12, y,
                         'sum(rate(ai_llm_fallback_total{instance=~"$instance"}'
                         f'[{IV}])) by (reason)',
                         uid, stacked=True, legend="{{reason}}"))
    p.append(_timeseries("模型指纹不一致（按模型×渠道）", 18, y,
                         'sum(rate(ai_llm_model_mismatch_total{'
                         'model=~"$model",channel=~"$channel",'
                         'instance=~"$instance"}'
                         f'[{IV}])) by (model, channel)',
                         uid, legend="{{model}} / {{channel}}"))
    y += 7
    p.append(_text("错误率口径说明", 0, y,
                   "`ai_llm_requests_total` 定义于 app/metrics.py，"
                   "标签为 model/consumer/project/channel/status（E26 起 status=success/error，"
                   "低基数白名单保护）；本盘查询按 model/channel 聚合、跨 status 汇总仍成立，"
                   "语义错误率仍用网关 HTTP 5xx 代理口径（未改接 LLM status 维度），不伪造 LLM 状态码。"
                   "W3C TraceId 从 X-Trace-Id 响应头取回后可在结构化日志中检索。"))
    y += 4

    p.append(_row("Token / MCP 体验面", y)); y += 1
    p.append(_timeseries("Token 速率（五类，堆叠）", 0, y,
                         'sum(rate(ai_llm_tokens_total{instance=~"$instance"}'
                         f'[{IV}])) by (type)',
                         uid, unit="short", stacked=True, legend="{{type}}"))
    p.append(_timeseries("缓存命中率", 6, y,
                         'sum(rate(ai_llm_tokens_total{type="cache_read",'
                         'instance=~"$instance"}' + f'[{IV}])) / '
                         'clamp_min(sum(rate(ai_llm_tokens_total{type="prompt",'
                         'instance=~"$instance"}' + f'[{IV}])) + '
                         'sum(rate(ai_llm_tokens_total{type="cache_read",'
                         'instance=~"$instance"}' + f'[{IV}])), 0.001)',
                         uid, unit="percentunit", legend="cache_read/(prompt+read)"))
    p.append(_timeseries("MCP 工具调用（按状态）", 12, y,
                         'sum(rate(ai_llm_mcp_tool_calls_total{instance=~"$instance"}'
                         f'[{IV}])) by (status)',
                         uid, legend="{{status}}"))
    p.append(_timeseries("TTFT P95（按模型 Top10）", 18, y,
                         'topk(10, histogram_quantile(0.95, sum(rate('
                         'ai_llm_ttft_seconds_bucket{'
                         'model=~"$model",instance=~"$instance"}'
                         f'[{IV}])) by (le, model)))',
                         uid, unit="s", legend="{{model}}"))
    y += 7

    p.append(_row("影子流量 / 灰度决策（T-P11-05）", y)); y += 1
    p.append(_timeseries("发布决策（按 stage×mode）", 0, y,
                         'sum(rate(ai_llm_release_decisions_total{'
                         'stage=~"$stage",instance=~"$instance"}'
                         f'[{IV}])) by (stage, mode)',
                         uid, legend="{{stage}} / {{mode}}"))
    p.append(_timeseries("影子命中占比（不是镜像调用量）", 6, y,
                         'sum(rate(ai_llm_release_decisions_total{'
                         'mode="shadow_observed",instance=~"$instance"}'
                         f'[{IV}])) / clamp_min(sum(rate('
                         'ai_llm_requests_total{instance=~"$instance"}'
                         f'[{IV}])), 0.001)',
                         uid, unit="percentunit", legend="shadow/requests"))
    p.append(_text("灰度口径与诚实边界", 12, y,
                   "计数来自 `ai_llm_release_decisions_total{model,stage,mode}`，"
                   "记录的是**路由决策**，不是上游影子调用数。影子阶段只做确定性"
                   "抽样与哈希链审计，候选与响应零改变、未发起真实镜像请求；"
                   "A/B 与正式阶段只把同公开模型下已注册 Ability 的候选渠道提前。"
                   "默认关闭；配置异常/kill switch 一律回基线。本大盘不表示"
                   "生产真实流量已切换。", w=12, h=7))
    y += 7

    p.append(_row("明细下钻", y)); y += 1
    p.append(_table("请求明细（模型×消费者×项目×渠道）", 0, y,
                    'topk(50, sum(ai_llm_requests_total{' + _filters() +
                    '}) by (model, consumer, project, channel))', uid,
                    unit="short", desc="模板变量逐级收窄；topk 防止基数失控"))
    p.append(_table("Token 明细（模型×消费者×类型）", 12, y,
                    'topk(50, sum(ai_llm_tokens_total{' + _filters() +
                    '}) by (model, consumer, type))', uid, unit="short"))
    return {
        "title": "DA-Hub LLM 监控大盘",
        "uid": "da-hub-llm",
        "tags": ["da-hub", "llm", "t-p9-03"],
        "schemaVersion": 39, "editable": True, "graphTooltip": 1,
        "time": {"from": "now-6h", "to": "now"}, "refresh": "30s",
        "links": [{"title": "FinOps 成本下钻", "type": "link",
                   "url": "/d/da-hub-finops/dahub-finops"}],
        "templating": {"list": [
            _var("instance", "实例", "label_values(da_hub_build_info, instance)", uid),
            _var("model", "模型", "label_values(ai_llm_requests_total, model)", uid),
            _var("consumer", "消费者", "label_values(ai_llm_requests_total, consumer)", uid),
            _var("project", "项目", "label_values(ai_llm_requests_total, project)", uid),
            _var("channel", "渠道", "label_values(ai_llm_requests_total, channel)", uid),
            _var("stage", "发布阶段",
                 "label_values(ai_llm_release_decisions_total, stage)", uid),
        ]},
        "panels": p,
    }


def _cost_rate(by: str = "*") -> str:
    """五类 token 速率 × 静态单价（元/1M）→ 元/小时。

    prompt→input；completion/reasoning→output；cache_write→写价；
    cache_read→读价。口径与 da-hub/app/pricing.py 五类 token 一致，
    但单价是变量默认值，**不是真实渠道账单价**。
    """
    f = _filters()
    group = f" by ({by})" if by != "*" else ""

    def term(typ, price):
        return (f'sum(rate(ai_llm_tokens_total{{type="{typ}",{f}}}[{IV}]))'
                f'{group} * ${{{price}}}')

    return ("(\n  " + "\n  + ".join([
        term("prompt", "price_input_per_1m"),
        term("completion", "price_output_per_1m"),
        term("reasoning", "price_output_per_1m"),
        term("cache_write", "price_cache_write_per_1m"),
        term("cache_read", "price_cache_read_per_1m"),
    ]) + "\n) / 1000000 * 3600")


def _save_rate() -> str:
    return ('sum(rate(ai_llm_tokens_total{type="cache_read",' + _filters() +
            f'}}[{IV}])) * (${{price_input_per_1m}} - '
            '${price_cache_read_per_1m}) / 1000000 * 3600')


def build_finops(uid: str) -> dict:
    p, y = [], 0
    flat = "(" + _cost_rate("*").replace("\n", " ") + ")"
    range_expr = "sum_over_time((" + _cost_rate("*").replace(IV, "5m") + ")[$__range:1m])"
    p.append(_row("成本总览（静态近似，非账单实付）", y)); y += 1
    p.append(_stat("估算成本速率（元/小时）", 0, y, _cost_rate("*"), uid,
                   unit="currencyCNY"))
    p.append(_stat("时间范围累计估算（元）", 4, y, range_expr, uid,
                   unit="currencyCNY"))
    p.append(_stat("估算缓存节省（元/小时）", 8, y, _save_rate(), uid,
                   unit="currencyCNY"))
    p.append(_stat("每 1k 请求估算成本（元）", 12, y,
                   flat + " / clamp_min(sum(rate(ai_llm_requests_total{"
                   'instance=~"$instance"}' + f'[{IV}])) * 3600 / 1000, 0.001)',
                   uid, unit="currencyCNY"))
    p.append(_stat("已结算成本（USD，账本口径）", 16, y,
                   'sum(increase(da_hub_cost_usd_total[' + IV + ']))', uid,
                   unit="currencyUSD",
                   desc="来自 app/metrics.py add_cost()，美元；与左侧 CNY 估算不可直接相减"))
    p.append(_stat("Token 总速率", 20, y,
                   'sum(rate(ai_llm_tokens_total{instance=~"$instance"}'
                   f'[{IV}]))', uid, unit="short"))
    y += 4
    p.append(_text("成本归因口径（诚实边界）", 0, y,
                   "- 估算成本 = Σ(五类 token 速率 × 对应单价变量) / 1e6 × 3600，"
                   "reasoning 计入 output 价；与 app/pricing.py 分类一致。\n"
                   "- 单价是跨模型**静态近似默认值**，未接真实账单适配器；"
                   "真实成本归因以账单批次/对账为准，本盘不声称实时或实付。\n"
                   "- `da_hub_cost_usd_total` 是已结算美元金额，与 CNY 估算不同口径、"
                   "不同币种，只并列观察不相减。\n"
                   "- cache 节省只有在渠道确实按缓存读价结算时才成立。"))
    y += 5

    p.append(_row("按模型 / 消费者 / 项目 / 渠道下钻", y)); y += 1
    p.append(_timeseries("估算成本速率（按模型）", 0, y, _cost_rate("model"),
                         uid, unit="currencyCNY", legend="{{model}}"))
    p.append(_timeseries("估算成本速率（按消费者 Top10）", 6, y,
                         "topk(10, " + _cost_rate("consumer") + ")", uid,
                         unit="currencyCNY", legend="{{consumer}}"))
    p.append(_timeseries("估算成本速率（按项目）", 12, y, _cost_rate("project"),
                         uid, unit="currencyCNY", legend="{{project}}"))
    p.append(_timeseries("估算成本速率（按渠道）", 18, y, _cost_rate("channel"),
                         uid, unit="currencyCNY", legend="{{channel}}"))
    y += 7
    p.append(_table("Token 明细（模型×消费者×项目×渠道×类型）", 0, y,
                    'topk(50, sum(ai_llm_tokens_total{' + _filters() +
                    '}) by (model, consumer, project, channel, type))',
                    uid, unit="short"))
    p.append(_table("请求明细（模型×消费者×项目×渠道）", 12, y,
                    'topk(50, sum(ai_llm_requests_total{' + _filters() +
                    '}) by (model, consumer, project, channel))', uid,
                    unit="short"))
    y += 8
    p.append(_timeseries("缓存节省（元/小时，按模型）", 0, y,
                         'sum(rate(ai_llm_tokens_total{type="cache_read",'
                         'model=~"$model",instance=~"$instance"}'
                         f'[{IV}])) by (model) * (${{price_input_per_1m}} - '
                         '${price_cache_read_per_1m}) / 1000000 * 3600',
                         uid, unit="currencyCNY", legend="{{model}}"))
    p.append(_timeseries("token 构成（按类型）", 12, y,
                         'sum(rate(ai_llm_tokens_total{' + _filters() +
                         f'}}[{IV}])) by (type)',
                         uid, unit="short", stacked=True, legend="{{type}}"))
    return {
        "title": "DA-Hub FinOps 成本看板",
        "uid": "da-hub-finops",
        "tags": ["da-hub", "finops", "t-p9-03"],
        "schemaVersion": 39, "editable": True, "graphTooltip": 1,
        "time": {"from": "now-24h", "to": "now"}, "refresh": "1m",
        "templating": {"list": [
            _var("instance", "实例", "label_values(da_hub_build_info, instance)", uid),
            _var("model", "模型", "label_values(ai_llm_tokens_total, model)", uid),
            _var("consumer", "消费者", "label_values(ai_llm_tokens_total, consumer)", uid),
            _var("project", "项目", "label_values(ai_llm_tokens_total, project)", uid),
            _var("channel", "渠道", "label_values(ai_llm_tokens_total, channel)", uid),
            _textbox("price_input_per_1m", "输入单价（元/1M）", "10",
                     "静态近似默认值，需按真实渠道价人工修正"),
            _textbox("price_output_per_1m", "输出单价（元/1M）", "30",
                     "completion 与 reasoning 同价口径"),
            _textbox("price_cache_write_per_1m", "缓存写单价（元/1M）", "12.5",
                     "静态近似默认值"),
            _textbox("price_cache_read_per_1m", "缓存读单价（元/1M）", "1",
                     "仅当渠道确实按读价结算时节省成立"),
        ]},
        "panels": p,
    }


def build_all(uid: str = DS_UID) -> dict:
    global _ids
    _ids = [0]
    return {"da-hub-llm.json": build_llm(uid),
            "da-hub-finops.json": build_finops(uid)}


def collect_metric_defs(metrics_py: Path) -> dict:
    """从 app/metrics.py 的 AST 抽取真实指标名与标签（不 import app，零副作用）。"""
    tree = ast.parse(Path(metrics_py).read_text(encoding="utf-8"))
    defs = {}
    for node in ast.walk(tree):
        if not isinstance(node, ast.Assign) or not isinstance(node.value, ast.Call):
            continue
        fn = getattr(node.value.func, "id", None)
        if fn not in ("_Counter", "_Histogram", "_Gauge") or not node.value.args:
            continue
        try:
            name = ast.literal_eval(node.value.args[0])
            # _Counter/_Gauge 的第 3 个位置参数是 labels；
            # _Histogram 的第 3 个是 buckets，labels 在第 4 个。
            label_idx = 3 if fn == "_Histogram" else 2
            labels = ()
            if len(node.value.args) > label_idx:
                labels = tuple(ast.literal_eval(node.value.args[label_idx]))
            for kw in node.value.keywords:
                if kw.arg == "labels":
                    labels = tuple(ast.literal_eval(kw.value))
            defs[str(name)] = tuple(str(x) for x in labels)
        except Exception:  # noqa: BLE001 - 非字面量声明跳过，由测试覆盖不到即报错
            continue
    defs.update(EXTRA_METRICS)
    return defs


def validate_dashboards(dashboards: dict, defs: dict) -> list:
    """逐项对表：PromQL 引用的每个指标/标签必须在 metrics.py 中存在。"""
    errors = []
    checked = {"metrics": set(), "panels": 0, "expressions": 0}

    def check_expr(expr: str, where: str):
        checked["expressions"] += 1
        for name, selector in METRIC_SELECTOR_RE.findall(expr):
            checked["metrics"].add(name)
            base = name
            for suffix in ("_bucket", "_sum", "_count"):
                if base.endswith(suffix) and base[:-len(suffix)] in defs:
                    base = base[:-len(suffix)]
                    break
            if base not in defs:
                errors.append(f"{where}: 未定义指标 {name}")
                continue
            known = set(defs[base]) | ALLOWED_EXTRA_LABELS
            for label in LABEL_RE.findall(selector):
                if label not in known:
                    errors.append(f"{where}: {name} 无标签 {label}")
        for name, label in LABEL_VALUES_RE.findall(expr):
            checked["metrics"].add(name)
            if name not in defs:
                errors.append(f"{where}: label_values 引用未定义指标 {name}")
            elif label not in set(defs[name]) | ALLOWED_EXTRA_LABELS:
                errors.append(f"{where}: label_values 引用未定义标签 {label}")

    for filename, dash in dashboards.items():
        for var in dash.get("templating", {}).get("list", []):
            if str(var.get("type")) == "query":
                check_expr(str(var.get("query", "")), f"{filename}:var:{var['name']}")
        for panel in dash.get("panels", []):
            checked["panels"] += 1
            for target in panel.get("targets", []):
                check_expr(str(target.get("expr", "")),
                           f"{filename}:panel:{panel.get('title')}")
    return errors


def canonical(dash: dict) -> str:
    return json.dumps(dash, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def write_outputs(out_dir: Path, dashboards: dict, *, check: bool) -> int:
    out_dir.mkdir(parents=True, exist_ok=True)
    rc = 0
    for name, dash in dashboards.items():
        path = out_dir / name
        text = canonical(dash)
        if check:
            ok = path.exists() and path.read_text(encoding="utf-8") == text
            print(f"[{'OK' if ok else 'DIFF'}] {path}")
            rc = 0 if ok else 1
        else:
            path.write_text(text, encoding="utf-8")
            print(f"[WRITE] {path} panels={len(dash['panels'])}")
    return rc


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT,
                    help=f"输出目录（默认 {DEFAULT_OUT}）")
    ap.add_argument("--metrics-py", type=Path, default=DEFAULT_METRICS)
    ap.add_argument("--datasource-uid", default=DS_UID)
    ap.add_argument("--check", action="store_true",
                    help="只校验已生成文件与脚本一致，不写文件")
    args = ap.parse_args(argv)
    dashboards = build_all(args.datasource_uid)
    defs = collect_metric_defs(args.metrics_py)
    errors = validate_dashboards(dashboards, defs)
    if errors:
        for e in errors:
            print("[PROMQL-ERROR]", e, file=sys.stderr)
        return 2
    referenced = set()
    for dash in dashboards.values():
        for panel in dash.get("panels", []):
            for target in panel.get("targets", []):
                referenced.update(METRIC_RE.findall(str(target.get("expr", ""))))
    print(f"[METRICS-CHECK] metrics.py 定义 {len(defs)} 个指标，"
          f"大盘表达式引用 {len(referenced)} 个指标，PROMQL 对表通过")
    rc = write_outputs(args.out, dashboards, check=args.check)
    print("[HONEST] 未在真实 Grafana 环境渲染；本脚本只保证 JSON 可生成、"
          "PromQL 与 metrics.py 对表一致；截图/渲染验收待 docker 环境实测。")
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
