"""HTTP 日志源适配器测试：请求构造、响应解析、时间窗过滤、失败降级、配置接线。"""

from __future__ import annotations

import urllib.error
from datetime import datetime

from logbot.config import build_config
from logbot.errors import ConfigError
from logbot.logsource import create_logsource
from logbot.logsource.http import HttpLogSource, HttpPayload
from logbot.models import LogSourceConfig

IDENT = "X100B2C3D4E5F6A7"
URL = f"http://log.internal/query?q={IDENT}"
BODY = "\n".join(
    [
        f"2026-12-11 10:00:01 INFO boot device={IDENT}",
        "2026-12-11 10:00:05 INFO unrelated service started",
        f"2026-12-11 10:05:02 ERROR job failed device={IDENT} code=500",
    ]
)


class _FakeRequester:
    """记录调用参数并按预设返回/抛错的请求器替身。"""

    def __init__(self, text: str = "", error: Exception | None = None, status: int = 200):
        self.text = text
        self.error = error
        self.status = status
        self.calls: list[tuple[str, str, dict[str, str], int]] = []

    def __call__(self, method: str, url: str, headers: dict[str, str], timeout: int):
        self.calls.append((method, url, dict(headers), timeout))
        if self.error is not None:
            raise self.error
        return HttpPayload(status=self.status, text=self.text)


def _source(requester: _FakeRequester, **overrides) -> HttpLogSource:
    fields = {
        "name": "api",
        "type": "http",
        "url_template": "http://log.internal/query?q={identifier}",
        "timeout": 7,
    }
    fields.update(overrides)
    return HttpLogSource(LogSourceConfig(**fields), requester=requester)


def test_renders_url_and_filters_by_identifier():
    requester = _FakeRequester(text=BODY)
    result = _source(requester).fetch(IDENT)

    assert result.ok and result.has_evidence
    assert [line.line_no for line in result.lines] == [1, 3]
    assert all(line.file_path == URL for line in result.lines)
    assert requester.calls == [("GET", URL, {}, 7)]


def test_time_window_keeps_only_in_range_lines():
    result = _source(_FakeRequester(text=BODY)).fetch(
        IDENT,
        datetime(2026, 12, 11, 10, 0),
        datetime(2026, 12, 11, 10, 1),
    )

    assert result.ok
    assert [line.content for line in result.lines] == [BODY.splitlines()[0]]


def test_unsupported_placeholder_reports_failure():
    result = _source(_FakeRequester(text=BODY), url_template="http://x/{sn}/{date}").fetch(IDENT)

    assert not result.ok
    assert "{date}" in result.reason


def test_empty_identifier_reports_failure():
    result = _source(_FakeRequester(text=BODY)).fetch("")

    assert not result.ok
    assert "检索标识为空" in result.reason


def test_missing_url_template_reports_failure():
    result = _source(_FakeRequester(text=BODY), url_template="").fetch(IDENT)

    assert not result.ok
    assert "url_template" in result.reason


def test_http_error_degrades_to_failure():
    error = urllib.error.HTTPError(URL, 503, "Service Unavailable", None, None)
    result = _source(_FakeRequester(error=error)).fetch(IDENT)

    assert not result.ok
    assert "HTTP 503" in result.reason


def test_url_error_degrades_to_failure():
    result = _source(_FakeRequester(error=urllib.error.URLError("connection refused"))).fetch(IDENT)

    assert not result.ok
    assert "不可达" in result.reason


def test_timeout_degrades_to_failure():
    result = _source(_FakeRequester(error=TimeoutError())).fetch(IDENT)

    assert not result.ok
    assert "超时" in result.reason


def test_json_lines_object_is_parsed():
    requester = _FakeRequester(text='{"lines": ["2026-12-11 11:00:00 ERROR hit ' + IDENT + '"]}')
    result = _source(requester, response_format="json").fetch(IDENT)

    assert result.ok and result.has_evidence
    assert result.lines[0].line_no == 1


def test_json_array_is_parsed():
    requester = _FakeRequester(text=f'["2026-12-11 11:00:00 hit {IDENT}", "noise"]')
    result = _source(requester, response_format="json").fetch(IDENT)

    assert result.ok and len(result.lines) == 1


def test_invalid_json_reports_failure():
    result = _source(_FakeRequester(text="{not json"), response_format="json").fetch(IDENT)

    assert not result.ok
    assert "非法 JSON" in result.reason


def test_json_without_lines_reports_failure():
    result = _source(_FakeRequester(text='{"total": 0}'), response_format="json").fetch(IDENT)

    assert not result.ok
    assert "lines" in result.reason


def test_empty_body_reports_reason_without_evidence():
    result = _source(_FakeRequester(text="")).fetch(IDENT)

    assert result.ok and not result.has_evidence
    assert "空响应体" in result.reason


def test_no_match_reports_scanned_line_count():
    result = _source(_FakeRequester(text="noise a\nnoise b\n")).fetch(IDENT)

    assert result.ok and not result.has_evidence
    assert "2 行" in result.reason


def test_headers_and_post_method_are_forwarded():
    requester = _FakeRequester(text=BODY)
    _source(
        requester,
        method="POST",
        headers=(("Authorization", "Bearer ${LOG_TOKEN}"), ("X-Trace", "1")),
    ).fetch(IDENT)

    method, _url, headers, _timeout = requester.calls[0]
    assert method == "POST"
    assert headers == {"Authorization": "Bearer ${LOG_TOKEN}", "X-Trace": "1"}


def test_create_logsource_dispatches_http():
    cfg = LogSourceConfig(name="api", type="http", url_template="http://x/{identifier}")
    assert isinstance(create_logsource(cfg), HttpLogSource)


def test_config_parses_http_source():
    config = build_config(
        {
            "context": {"project_dir": "C:/tmp"},
            "logsource": [
                {
                    "type": "http",
                    "name": "api",
                    "url_template": "http://log.internal/query?q={identifier}",
                    "method": "post",
                    "headers": {"Authorization": "Bearer ${LOG_TOKEN}"},
                    "response_format": "json",
                    "timeout": 12,
                }
            ]
        }
    )

    (cfg,) = config.logsources
    assert cfg.type == "http"
    assert cfg.method == "POST"
    assert cfg.response_format == "json"
    assert cfg.timeout == 12
    # build_config 只做结构解析，${VAR} 展开发生在 load_config（读环境变量）阶段
    assert dict(cfg.headers)["Authorization"] == "Bearer ${LOG_TOKEN}"


def test_config_rejects_http_without_url_template():
    try:
        build_config(
            {"context": {"project_dir": "C:/tmp"}, "logsource": [{"type": "http"}]}
        )
    except ConfigError as e:
        assert "url_template" in str(e)
    else:
        raise AssertionError("应抛出 ConfigError")


def test_config_rejects_bad_http_options():
    for overrides in ({"response_format": "xml"}, {"method": "DELETE"}):
        try:
            build_config(
                {
                    "context": {"project_dir": "C:/tmp"},
                    "logsource": [{"type": "http", "url_template": "http://x", **overrides}],
                }
            )
        except ConfigError as e:
            assert overrides and str(e)
        else:
            raise AssertionError(f"应拒绝非法配置: {overrides}")
