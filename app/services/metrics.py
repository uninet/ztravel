from __future__ import annotations

import time
from typing import Any

DEFAULT_BUCKETS = (0.1, 0.5, 1, 2, 5, 10, 30, 60, 120, 300)


class Counter:
    def __init__(self, name: str, help_: str, label_names: tuple[str, ...] = ()) -> None:
        self.name = name
        self.help = help_
        self.label_names = label_names
        self.values: dict[tuple[str, ...], float] = {}

    def inc(self, labels: tuple[str, ...] = (), value: float = 1.0) -> None:
        self.values[labels] = self.values.get(labels, 0.0) + value


class Gauge:
    def __init__(self, name: str, help_: str, label_names: tuple[str, ...] = ()) -> None:
        self.name = name
        self.help = help_
        self.label_names = label_names
        self.values: dict[tuple[str, ...], float] = {}

    def set(self, labels: tuple[str, ...], value: float) -> None:
        self.values[labels] = value

    def inc(self, labels: tuple[str, ...] = (), value: float = 1.0) -> None:
        self.values[labels] = self.values.get(labels, 0.0) + value


class Histogram:
    def __init__(
        self,
        name: str,
        help_: str,
        label_names: tuple[str, ...] = (),
        buckets: tuple[float, ...] = DEFAULT_BUCKETS,
    ) -> None:
        self.name = name
        self.help = help_
        self.label_names = label_names
        self.buckets = buckets
        self.counts: dict[tuple[str, ...], dict[float, int]] = {}
        self.sums: dict[tuple[str, ...], float] = {}
        self.totals: dict[tuple[str, ...], int] = {}

    def observe(self, labels: tuple[str, ...] = (), value: float = 0.0) -> None:
        bucket_counts = self.counts.setdefault(labels, {b: 0 for b in self.buckets})
        for bucket in self.buckets:
            if value <= bucket:
                bucket_counts[bucket] += 1
        self.sums[labels] = self.sums.get(labels, 0.0) + value
        self.totals[labels] = self.totals.get(labels, 0) + 1


class Registry:
    def __init__(self) -> None:
        self._metrics: list[Any] = []

    def counter(self, name: str, help_: str, label_names: tuple[str, ...] = ()) -> Counter:
        metric = Counter(name, help_, label_names)
        self._metrics.append(metric)
        return metric

    def gauge(self, name: str, help_: str, label_names: tuple[str, ...] = ()) -> Gauge:
        metric = Gauge(name, help_, label_names)
        self._metrics.append(metric)
        return metric

    def histogram(self, name: str, help_: str, label_names: tuple[str, ...] = ()) -> Histogram:
        metric = Histogram(name, help_, label_names)
        self._metrics.append(metric)
        return metric

    def render(self) -> str:
        lines: list[str] = []
        for metric in self._metrics:
            lines.append(f"# HELP {metric.name} {metric.help}")
            lines.append(f"# TYPE {metric.name} {'histogram' if isinstance(metric, Histogram) else type(metric).__name__.lower()}")
            if isinstance(metric, Histogram):
                for labels, bucket_counts in metric.counts.items():
                    label_pairs = list(zip(metric.label_names, labels))
                    for bucket, count in bucket_counts.items():
                        pair_text = _label_text(label_pairs + [("le", _format_float(bucket))])
                        lines.append(f"{metric.name}_bucket{pair_text} {count}")
                    inf_pairs = label_pairs + [("le", "+Inf")]
                    lines.append(
                        f"{metric.name}_bucket{_label_text(inf_pairs)} "
                        f"{metric.totals.get(labels, 0)}"
                    )
                    pair_text = _label_text(label_pairs)
                    lines.append(f"{metric.name}_sum{pair_text} {_format_float(metric.sums.get(labels, 0.0))}")
                    lines.append(f"{metric.name}_count{pair_text} {metric.totals.get(labels, 0)}")
            else:
                for labels, value in metric.values.items():
                    lines.append(f"{metric.name}{_label_text(list(zip(metric.label_names, labels)))} {_format_float(value)}")
        lines.append("")
        return "\n".join(lines)


def _format_float(value: float) -> str:
    return f"{value:g}"


def _escape_label_value(value: Any) -> str:
    """Escape a Prometheus label value: backslash, double quote, newline."""
    text = str(value)
    return text.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def _label_text(pairs: list[tuple[str, str]]) -> str:
    if not pairs:
        return ""
    inner = ",".join(f'{name}="{_escape_label_value(value)}"' for name, value in pairs)
    return "{" + inner + "}"


registry = Registry()

requests_total = registry.counter(
    "dsh_requests_total", "Total HTTP requests.", ("endpoint", "method", "status")
)
request_duration = registry.histogram(
    "dsh_request_duration_seconds", "Request duration in seconds.", ("endpoint",)
)
tool_calls_total = registry.counter(
    "dsh_tool_calls_total", "Total agent tool calls.", ("tool",)
)
tokens_total = registry.counter(
    "dsh_tokens_total", "Total tokens consumed.", ("type",)
)
rate_limited_total = registry.counter(
    "dsh_rate_limited_total", "Requests rejected by rate limiting."
)
guardrail_blocks_total = registry.counter(
    "dsh_guardrail_blocks_total", "Requests blocked by guardrails.", ("kind",)
)
tasks_total = registry.counter(
    "dsh_tasks_total", "Async task outcomes.", ("status",)
)
active_tasks = registry.gauge("dsh_active_tasks", "Currently pending/running async tasks.")
active_sessions = registry.gauge("dsh_active_sessions", "Currently active runtime sessions.")


def reset() -> None:
    registry._metrics.clear()
    global requests_total, request_duration, tool_calls_total, tokens_total
    global rate_limited_total, guardrail_blocks_total, tasks_total
    global active_tasks, active_sessions
    requests_total = registry.counter(
        "dsh_requests_total", "Total HTTP requests.", ("endpoint", "method", "status")
    )
    request_duration = registry.histogram(
        "dsh_request_duration_seconds", "Request duration in seconds.", ("endpoint",)
    )
    tool_calls_total = registry.counter(
        "dsh_tool_calls_total", "Total agent tool calls.", ("tool",)
    )
    tokens_total = registry.counter(
        "dsh_tokens_total", "Total tokens consumed.", ("type",)
    )
    rate_limited_total = registry.counter(
        "dsh_rate_limited_total", "Requests rejected by rate limiting."
    )
    guardrail_blocks_total = registry.counter(
        "dsh_guardrail_blocks_total", "Requests blocked by guardrails.", ("kind",)
    )
    tasks_total = registry.counter(
        "dsh_tasks_total", "Async task outcomes.", ("status",)
    )
    active_tasks = registry.gauge("dsh_active_tasks", "Currently pending/running async tasks.")
    active_sessions = registry.gauge("dsh_active_sessions", "Currently active runtime sessions.")
