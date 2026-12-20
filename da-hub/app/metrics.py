# -*- coding: utf-8 -*-
"""轻量指标收集（零第三方依赖，Prometheus 文本格式导出）。

设计取舍：
- 进程内聚合，无外部依赖，便于在受限环境直接暴露 `/metrics`。
- gunicorn 多 worker 下各 worker 计数独立；生产接入 Prometheus 时建议
  按实例分别抓取（由 nginx/ServiceMonitor 发现各 worker 或走 pushgateway），
  或在未来替换为 multiprocess 模式。本模块只负责"应用侧可观测性埋点"。
- 指标遵循 Prometheus 规范：低基数标签（method/group/status_class），
  延迟直方图使用标准 bucket。

修复记录：
1. 旧 `_Histogram.observe()` 已经按「值 <= 上界」写入每个桶（本身就是累计口径），
   而 `render()` 又对各桶做了一次前缀和 —— 导致导出的 `_bucket` 值被二次累加，
   histogram_quantile 计算出的 P95/P99 完全失真。现改为「只落最小命中桶」，
   由 render 统一做前缀和，符合 Prometheus 累计直方图语义。
2. 直方图补齐标签维度（group），否则无法在 Grafana 中按路由分组看延迟。
3. render 读取时加锁，避免多线程下拿到撕裂的中间态。
"""
from __future__ import annotations
import threading

from . import store as _store

# 跨 worker 指标聚合（T-E）：当 DA_STATE_BACKEND=redis 时，计数器与直方图
# 同时写入 Redis 共享哈希，使 /metrics 在多 worker / 多实例下汇总为全量，
# 不再出现"按实例分别抓取"导致的告警口径偏差。进程内仍保留本地值作为降级。
SHARED = _store.STATE_BACKEND == "redis"
_SEP = "\x1f"  # 标签/字段分隔符（不可见于普通标签值）

VERSION = "1.1"

BUCKETS = [0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0,
           60.0, float("inf")]
# 首字节（TTFT）关注亚秒级体验，单独一套更细的桶
TTFT_BUCKETS = [0.05, 0.1, 0.2, 0.3, 0.5, 0.8, 1.0, 1.5, 2.0, 3.0, 5.0, 10.0,
                float("inf")]
# 每输出 token 延迟（TPOT）为毫秒级体验指标，桶集中在亚秒区间
TPOT_BUCKETS = [0.005, 0.01, 0.02, 0.05, 0.1, 0.2, 0.5, 1.0, 2.0, 5.0,
                float("inf")]


def _fmt_le(b: float) -> str:
    return "+Inf" if b == float("inf") else repr(b)


def _fmt_labels(names, values) -> str:
    if not names:
        return ""
    return "{" + ",".join(f'{n}="{v}"' for n, v in zip(names, values)) + "}"


class _Counter:
    def __init__(self, name, description, labels=()):
        self.name = name
        self.description = description
        self.label_names = list(labels)
        self._lock = threading.Lock()
        self._data = {}
        self._redis_key = f"da:metrics:counter:{name}"

    def inc(self, amount=1.0, **labels):
        if amount == 0:
            return
        key = tuple(str(labels.get(l, "")) for l in self.label_names)
        with self._lock:
            self._data[key] = self._data.get(key, 0.0) + amount
        if SHARED:
            rc = _store.rds
            if rc is not None:
                try:
                    rc.hincrbyfloat(self._redis_key, _SEP.join(key), amount)
                except Exception:  # noqa: BLE001 - 共享层异常绝不影响主链路
                    pass

    def items(self):
        with self._lock:
            return list(self._data.items())

    def shared_items(self):
        """Redis 后端下返回跨 worker 汇总后的序列（降级时回退本地）。"""
        rc = _store.rds
        if rc is None:
            return list(self._data.items())
        try:
            raw = rc.hgetall(self._redis_key)
        except Exception:  # noqa: BLE001
            return list(self._data.items())
        out = []
        for f, v in raw.items():
            f = f.decode() if isinstance(f, bytes) else f
            out.append((tuple(f.split(_SEP)), float(v)))
        return out


class _Gauge:
    def __init__(self, name, description, labels=()):
        self.name = name
        self.description = description
        self.label_names = list(labels)
        self._lock = threading.Lock()
        self._data = {}

    def set(self, value, **labels):
        key = tuple(str(labels.get(l, "")) for l in self.label_names)
        with self._lock:
            self._data[key] = float(value)

    def items(self):
        with self._lock:
            return list(self._data.items())


class _Histogram:
    """带标签的累计直方图。

    内部按「最小命中桶」计数，导出时做前缀和，保证 `_bucket` 单调不降。
    """

    def __init__(self, name, description, buckets, labels=()):
        self.name = name
        self.description = description
        self.buckets = list(buckets)
        self.label_names = list(labels)
        self._lock = threading.Lock()
        self._series = {}  # labelkey -> {"counts": {b: n}, "sum": x, "count": n}
        self._redis_key = f"da:metrics:hist:{name}"

    def observe(self, value, **labels):
        key = tuple(str(labels.get(l, "")) for l in self.label_names)
        # 找到第一个 value <= b 的桶，只给它 +1
        hit = self.buckets[-1]
        for b in self.buckets:
            if value <= b:
                hit = b
                break
        with self._lock:
            s = self._series.get(key)
            if s is None:
                s = {"counts": {}, "sum": 0.0, "count": 0}
                self._series[key] = s
            s["counts"][hit] = s["counts"].get(hit, 0) + 1
            s["sum"] += float(value)
            s["count"] += 1
        if SHARED:
            rc = _store.rds
            if rc is not None:
                try:
                    hk = self._redis_key + _SEP + _SEP.join(key)
                    rc.hincrby(hk, _fmt_le(hit), 1)
                    rc.hincrbyfloat(hk, "sum", float(value))
                    rc.hincrby(hk, "count", 1)
                except Exception:  # noqa: BLE001
                    pass

    def render(self):
        if SHARED:
            shared = self._shared_render()
            if shared is not None:
                return shared
        lines = []
        with self._lock:
            snapshot = {k: {"counts": dict(v["counts"]), "sum": v["sum"],
                            "count": v["count"]}
                        for k, v in self._series.items()}
        for key, s in snapshot.items():
            cumulative = 0
            for b in self.buckets:
                cumulative += s["counts"].get(b, 0)
                extra = _fmt_labels(self.label_names + ["le"],
                                    list(key) + [_fmt_le(b)])
                lines.append(f"{self.name}_bucket{extra} {cumulative}")
            base = _fmt_labels(self.label_names, list(key))
            lines.append(f"{self.name}_sum{base} {s['sum']}")
            lines.append(f"{self.name}_count{base} {s['count']}")
        return lines

    def _shared_render(self):
        """Redis 后端下汇总各 worker 的直方图序列（降级返回 None 用本地）。"""
        rc = _store.rds
        if rc is None:
            return None
        try:
            pattern = self._redis_key + _SEP + "*"
            lines = []
            for hk in rc.scan_iter(match=pattern):
                hk = hk.decode() if isinstance(hk, bytes) else hk
                key = tuple(hk[len(self._redis_key) + 1:].split(_SEP))
                data = rc.hgetall(hk)
                counts, ssum, scount = {}, 0.0, 0
                for f, v in data.items():
                    f = f.decode() if isinstance(f, bytes) else f
                    v = float(v)
                    if f == "sum":
                        ssum = v
                    elif f == "count":
                        scount = int(v)
                    else:
                        counts[f] = int(v)
                cumulative = 0
                for b in self.buckets:
                    le = _fmt_le(b)
                    cumulative += counts.get(le, 0)
                    extra = _fmt_labels(self.label_names + ["le"],
                                        list(key) + [le])
                    lines.append(f"{self.name}_bucket{extra} {cumulative}")
                base = _fmt_labels(self.label_names, list(key))
                lines.append(f"{self.name}_sum{base} {ssum}")
                lines.append(f"{self.name}_count{base} {scount}")
            return lines
        except Exception:  # noqa: BLE001
            return None


_HTTP_REQUESTS = _Counter(
    "da_hub_http_requests_total",
    "Total HTTP requests by method, path group and status class.",
    ("method", "group", "status_class"),
)
_LATENCY = _Histogram(
    "da_hub_http_request_duration_seconds",
    "HTTP request latency in seconds.",
    BUCKETS,
    ("group",),
)
_UPSTREAM = _Counter(
    "da_hub_upstream_calls_total",
    "Upstream relay calls by result (success/failure).",
    ("status",),
)
_UPSTREAM_CHANNEL = _Counter(
    "da_hub_upstream_channel_calls_total",
    "Upstream relay calls by channel and result.",
    ("channel", "status"),
)
_UPSTREAM_LATENCY = _Histogram(
    "da_hub_upstream_duration_seconds",
    "Upstream relay total latency in seconds.",
    BUCKETS,
    ("channel",),
)
_TTFT = _Histogram(
    "da_hub_stream_ttft_seconds",
    "Streaming time-to-first-token in seconds.",
    TTFT_BUCKETS,
    ("channel",),
)
_TOKENS = _Counter(
    "da_hub_tokens_total",
    "Token usage accounted by direction (input/output/cache_read/cache_write).",
    ("direction",),
)
_COST = _Counter(
    "da_hub_cost_usd_total",
    "Settled cost in USD.",
    (),
)
_QUOTA_OPS = _Counter(
    "da_hub_quota_ops_total",
    "Quota ledger operations by kind (reserve/settle/refund).",
    ("kind",),
)
_RATE_LIMITED = _Counter(
    "da_hub_rate_limited_total",
    "Requests rejected by rate limiting, by scope (token_rpm/token_tpm/edge_ip).",
    ("scope",),
)
_GUARDED = _Counter(
    "da_hub_prompt_guarded_total",
    "Requests flagged by prompt guard, by rule.",
    ("rule",),
)
_RESPONSE_GUARDED = _Counter(
    "da_hub_response_guarded_total",
    "Responses flagged by output-side guard, by rule.",
    ("rule",),
)
_DB_POOL = _Gauge(
    "da_hub_db_pool",
    "SQLAlchemy connection pool state.",
    ("state",),
)

# ---- AI LLM 指标族（T-P9-01）：按模型调用维度建模 --------------------
# 标签规范：model（上游模型）/ consumer（API Key/消费者标识，禁止传明文密钥，
# 传脱敏后的标识如 key 名或前缀指纹）/ project（项目/部门，无来源留空串）/
# channel（渠道）。四个标签统一做低基数白名单保护，超限折叠为 "other"。
LLM_TOKEN_TYPES = ("prompt", "completion", "cache_read", "cache_write",
                   "reasoning")

# E26 变更：ai_llm_requests_total 增加 status 标签（低基数，固定取值
# success/error，非白名单值一律折叠为 error）。向后兼容说明：旧看板/告警
# 查询按 (model, consumer, project, channel) 聚合仍成立（sum 会跨 status
# 汇总），但需要区分成败的查询必须显式加 status 维度，例如
# sum(rate(ai_llm_requests_total{status="error"}[5m]))。
_AI_LLM_REQUESTS = _Counter(
    "ai_llm_requests_total",
    "LLM gateway requests by model, consumer, project, channel and status "
    "(success/error; E26).",
    ("model", "consumer", "project", "channel", "status"),
)
_AI_LLM_TOKENS = _Counter(
    "ai_llm_tokens_total",
    "LLM token usage by model/consumer/project/channel and type "
    "(prompt/completion/cache_read/cache_write/reasoning).",
    ("model", "consumer", "project", "channel", "type"),
)
_AI_LLM_TTFT = _Histogram(
    "ai_llm_ttft_seconds",
    "LLM time-to-first-token in seconds.",
    TTFT_BUCKETS,
    ("model", "consumer", "project", "channel"),
)
_AI_LLM_TPOT = _Histogram(
    "ai_llm_tpot_seconds",
    "LLM time-per-output-token in seconds.",
    TPOT_BUCKETS,
    ("model", "consumer", "project", "channel"),
)
_AI_LLM_FALLBACK = _Counter(
    "ai_llm_fallback_total",
    "LLM channel/model fallback events by reason "
    "(e.g. timeout/rate_limited/upstream_error/circuit_open).",
    ("model", "channel", "reason"),
)
_AI_LLM_MCP_TOOLS = _Counter(
    "ai_llm_mcp_tool_calls_total",
    "MCP tool calls by tool and status (success/error/timeout).",
    ("tool", "status"),
)
# T-P18-10：请求模型串与上游实际返回 model 不一致告警计数。
# actual_model 单独做低基数保护，避免与 model 共用白名单导致相互折叠。
_AI_LLM_MODEL_MISMATCH = _Counter(
    "ai_llm_model_mismatch_total",
    "Upstream response model differs from the requested/routed model.",
    ("model", "actual_model", "channel"),
)
# T-P11-05：影子/灰度发布决策计数（不是上游调用数；影子阶段不会发起镜像请求）
_AI_LLM_RELEASE = _Counter(
    "ai_llm_release_decisions_total",
    "Shadow/canary release decisions by model, stage and mode.",
    ("model", "stage", "mode"),
)

# T-P18-08：OTel broadcast 每目标导出结果计数（只对真实发送计数，未配置不计数）
_OTEL_BROADCAST = _Counter(
    "da_hub_otel_broadcast_total",
    "OTel broadcast export attempts by target and result.",
    ("target", "status"),
)

# 低基数保护：标签值做白名单式截断，避免恶意/异常名称炸掉基数
_MAX_CHANNEL_LABELS = 200
_MAX_MODEL_LABELS = 100
_MAX_CONSUMER_LABELS = 200
_MAX_PROJECT_LABELS = 100


class _LabelSanitizer:
    """白名单式标签清洗：截断长度 + 超出上限折叠为 "other"。"""

    def __init__(self, cap, maxlen):
        self.cap = cap
        self.maxlen = maxlen
        self._seen = set()
        self._lock = threading.Lock()

    def __call__(self, name) -> str:
        # None 归一为 "unknown"；空串保留（如 project 无来源时约定留空串）
        label = "unknown" if name is None else str(name)[: self.maxlen]
        with self._lock:
            if label in self._seen:
                return label
            if len(self._seen) >= self.cap:
                return "other"
            self._seen.add(label)
        return label


_safe_channel = _LabelSanitizer(_MAX_CHANNEL_LABELS, 48)
_safe_llm_model = _LabelSanitizer(_MAX_MODEL_LABELS, 64)
_safe_llm_actual_model = _LabelSanitizer(_MAX_MODEL_LABELS, 64)
_safe_llm_consumer = _LabelSanitizer(_MAX_CONSUMER_LABELS, 64)
_safe_llm_project = _LabelSanitizer(_MAX_PROJECT_LABELS, 64)


def _llm_labels(model=None, consumer=None, project=None, channel=None) -> dict:
    return {
        "model": _safe_llm_model(model),
        "consumer": _safe_llm_consumer(consumer),
        "project": _safe_llm_project(project),
        "channel": _safe_channel(channel),
    }


def _path_group(path: str) -> str:
    if path.startswith("/api/admin"):
        return "admin"
    if path.startswith("/v1"):
        return "gateway"
    if path in ("/healthz", "/readyz"):
        return "health"
    if path == "/metrics":
        return "metrics"
    return "static"


def _status_class(code: int) -> str:
    return f"{code // 100}xx"


def record_request(method: str, path: str, status_code: int, elapsed: float):
    """在中间件中调用：记录一次 HTTP 请求的计数与延迟。"""
    group = _path_group(path)
    _LATENCY.observe(elapsed, group=group)
    _HTTP_REQUESTS.inc(
        1.0, method=method, group=group, status_class=_status_class(status_code)
    )


def inc_upstream(status: str, amount: float = 1.0, channel=None,
                 elapsed: float = None):
    """记录一次上游调用结果（'success' / 'failure'）。"""
    _UPSTREAM.inc(amount, status=status)
    if channel is not None:
        ch = _safe_channel(channel)
        _UPSTREAM_CHANNEL.inc(amount, channel=ch, status=status)
        if elapsed is not None:
            _UPSTREAM_LATENCY.observe(elapsed, channel=ch)


def observe_ttft(seconds: float, channel=None):
    """记录流式首字节时间（A2 压测 / A3 看板核心体验指标）。"""
    if seconds is None or seconds < 0:
        return
    _TTFT.observe(seconds, channel=_safe_channel(channel))


def add_tokens(usage: dict):
    if not usage:
        return
    for k in ("input_tokens", "output_tokens", "cache_read", "cache_write",
              "reasoning_tokens"):
        v = usage.get(k) or 0
        if v:
            _TOKENS.inc(float(v), direction=k)


def add_cost(amount):
    try:
        v = float(amount)
    except (TypeError, ValueError):
        return
    if v:
        _COST.inc(v)


def inc_quota_op(kind: str, amount: float = 1.0):
    _QUOTA_OPS.inc(amount, kind=kind)


def inc_rate_limited(scope: str, amount: float = 1.0):
    _RATE_LIMITED.inc(amount, scope=scope)


def inc_prompt_guarded(rule: str, amount: float = 1.0):
    _GUARDED.inc(amount, rule=rule)


def inc_response_guarded(rule: str, amount: float = 1.0):
    _RESPONSE_GUARDED.inc(amount, rule=rule)


def set_db_pool(state: str, value):
    _DB_POOL.set(value, state=state)


# ---- AI LLM 打点辅助（T-P9-01）：入口函数定义在下方，实际调用已接线 ----
# 已在 routers/gateway.py（LLM 请求/token/TTFT/TPOT/降级）、routers/mcp.py
# （MCP 工具调用）、routers/a2a.py（OTel broadcast）与 routing.py（影子发布）
# 等热路径打点；这里只负责定义与低基数标签口径收口，不再有"待接线"项。

def record_llm_request(model=None, consumer=None, project=None, channel=None,
                       status: str = "success", amount: float = 1.0):
    """记录一次 LLM 网关请求（model/consumer/project/channel/status 维度）。

    E26：status 为低基数标签，仅取 success/error；非 "success" 的任何值
    （None/未知串）一律折叠为 error —— fail-safe 方向，避免未知状态被
    静默漏计进错误率。
    """
    _AI_LLM_REQUESTS.inc(
        amount,
        status="success" if str(status or "").strip().lower() == "success"
        else "error",
        **_llm_labels(model, consumer, project, channel))


def add_llm_tokens(usage: dict, model=None, consumer=None, project=None,
                   channel=None):
    """按 usage 字典累计 ai_llm_tokens_total（五类 token）。

    映射：input_tokens→prompt、output_tokens→completion、cache_read→
    cache_read、cache_write→cache_write、reasoning_tokens→reasoning。
    """
    if not usage:
        return
    labels = _llm_labels(model, consumer, project, channel)
    for src, typ in (("input_tokens", "prompt"),
                     ("output_tokens", "completion"),
                     ("cache_read", "cache_read"),
                     ("cache_write", "cache_write"),
                     ("reasoning_tokens", "reasoning")):
        v = usage.get(src) or 0
        if v:
            _AI_LLM_TOKENS.inc(float(v), type=typ, **labels)


def observe_llm_ttft(seconds, model=None, consumer=None, project=None,
                     channel=None):
    """记录一次 LLM 首 token 延迟（秒）。"""
    if seconds is None or seconds < 0:
        return
    _AI_LLM_TTFT.observe(seconds, **_llm_labels(model, consumer, project,
                                                channel))


def observe_llm_tpot(seconds, model=None, consumer=None, project=None,
                     channel=None):
    """记录一次 LLM 每输出 token 延迟（秒）。"""
    if seconds is None or seconds < 0:
        return
    _AI_LLM_TPOT.observe(seconds, **_llm_labels(model, consumer, project,
                                                channel))


def inc_llm_fallback(reason: str, model=None, channel=None, amount: float = 1.0):
    """记录一次渠道/模型降级切换事件。"""
    _AI_LLM_FALLBACK.inc(
        amount,
        model=_safe_llm_model(model),
        channel=_safe_channel(channel),
        reason=str(reason or "unknown")[:48],
    )


def inc_llm_mcp_tool_call(tool: str, status: str = "success",
                          amount: float = 1.0):
    """记录一次 MCP 工具调用结果。"""
    _AI_LLM_MCP_TOOLS.inc(amount, tool=str(tool or "unknown")[:64],
                          status=str(status or "unknown")[:24])


def inc_model_mismatch(model=None, actual_model=None, channel=None,
                       amount: float = 1.0):
    """记录一次「请求模型 ≠ 上游实际返回 model」告警（T-P18-10）。"""
    _AI_LLM_MODEL_MISMATCH.inc(
        amount,
        model=_safe_llm_model(model),
        actual_model=_safe_llm_actual_model(actual_model),
        channel=_safe_channel(channel),
    )


def publish_otel_broadcast(*, record: dict, db=None, config: dict = None) -> dict:
    """T-P18-08：把一条 span 记录广播到已配置目标；未配置时惰性 no-op。

    只在这里做指标接线：指标计数以 broadcast 的真实返回为准，失败不伪造成功。
    """
    from .services import otel_broadcast
    result = otel_broadcast.broadcast(record, db=db, config=config)
    for item in result.get("sent") or []:
        _OTEL_BROADCAST.inc(1, target=item.get("name", "unknown"),
                            status="success" if item.get("ok") else "error")
    return result


def inc_shadow_release(model=None, stage="off", mode="baseline",
                       amount: float = 1.0):
    """T-P11-05：记录一次影子/灰度发布决策（不代表真实上游镜像调用）。"""
    _AI_LLM_RELEASE.inc(
        amount,
        model=_safe_llm_model(model),
        stage=str(stage or "off")[:24],
        mode=str(mode or "baseline")[:32],
    )


def _render_labeled(metric) -> list:
    lines = []
    for key, val in metric.items():
        lines.append(f"{metric.name}{_fmt_labels(metric.label_names, key)} {val}")
    return lines


def counter_snapshot() -> dict:
    """读取全部计数器当前值的快照（T-P9-04 告警规则评估器数据源）。

    返回 {指标名: {(label 值元组): 数值}}。只读，无副作用；
    多 worker 共享层（redis）启用时与 /metrics 同口径，仅本地进程内值
    由各 worker 分别抓取（与 Prometheus 按实例抓取的口径一致）。
    """
    out = {}
    for counter in _COUNTERS:
        out[counter.name] = {k: v for k, v in counter.items()}
    return out


def _render_labeled_values(metric, items) -> list:
    """按共享序列 (labelkey, value) 渲染计数器行。"""
    lines = []
    for key, val in items:
        lines.append(f"{metric.name}{_fmt_labels(metric.label_names, key)} {val}")
    return lines


_COUNTERS = (_HTTP_REQUESTS, _UPSTREAM, _UPSTREAM_CHANNEL, _TOKENS, _COST,
             _QUOTA_OPS, _RATE_LIMITED,
             _GUARDED, _RESPONSE_GUARDED,  # T-P9-04：告警数据源（Key 泄露特征）
             _AI_LLM_REQUESTS, _AI_LLM_TOKENS, _AI_LLM_FALLBACK,
             _AI_LLM_MCP_TOOLS, _AI_LLM_MODEL_MISMATCH,
             _AI_LLM_RELEASE,  # T-P11-05 影子/灰度决策
             _OTEL_BROADCAST)  # T-P18-08 多目标导出真实结果
_HISTOGRAMS = (_LATENCY, _UPSTREAM_LATENCY, _TTFT, _AI_LLM_TTFT, _AI_LLM_TPOT)
_GAUGES = (_DB_POOL,)


def render(extra_lines=None) -> str:
    out = []
    for counter in _COUNTERS:
        out.append(f"# HELP {counter.name} {counter.description}")
        out.append(f"# TYPE {counter.name} counter")
        # 跨 worker 汇总：redis 后端下用共享序列；否则用进程内序列
        if SHARED:
            out.extend(_render_labeled_values(counter, counter.shared_items()))
        else:
            out.extend(_render_labeled(counter))
    for hist in _HISTOGRAMS:
        out.append(f"# HELP {hist.name} {hist.description}")
        out.append(f"# TYPE {hist.name} histogram")
        out.extend(hist.render())
    for gauge in _GAUGES:
        out.append(f"# HELP {gauge.name} {gauge.description}")
        out.append(f"# TYPE {gauge.name} gauge")
        # 仪表为瞬时值（各 worker 最近一次 set），跨 worker 仅汇总本进程
        out.extend(_render_labeled(gauge))
    out.append("# HELP da_hub_build_info Build information.")
    out.append("# TYPE da_hub_build_info gauge")
    out.append(f'da_hub_build_info{{version="{VERSION}"}} 1')
    if extra_lines:
        out.extend(extra_lines)
    return "\n".join(out) + "\n"
