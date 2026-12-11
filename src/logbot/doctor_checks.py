"""doctor 增强检查（P2-5）：渠道连通性与日志源可达性。

只做判断、返回结构化 CheckResult，不直接打印（输出风格统一由 cli 渲染）：
- 渠道：钉钉凭据齐备性 + accessToken 轻量接口连通性（只验证凭据，禁止发消息）；
- 日志源：local_dir 目录/模板语法、ssh_dir 网络 socket 可达（登录与 grep 留待拉取时）；
- 网络类检查单项超时 ≤5 秒，异常由调用方逐项捕获，检查之间互不阻断。

凭据值只参与请求，任何结果文本不回显凭据/token 内容。
"""

from __future__ import annotations

import json
import os
import socket
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from logbot.logsource.base import render_path_template
from logbot.models import DingTalkConfig, LogSourceConfig

# 单项网络检查超时（秒）：HTTP 请求与 socket 连接共用
NETWORK_TIMEOUT = 5

# 钉钉开放平台「获取企业内部应用 accessToken」轻量接口（仅校验凭据有效性）
DINGTALK_TOKEN_URL = "https://oapi.dingtalk.com/v1.0/oauth2/accessToken"

# path_template 渲染测试用的假标识：只验证语法，不要求真实存在
PROBE_IDENTIFIER = "doctor-probe"


@dataclass(frozen=True)
class CheckResult:
    """单项检查结果；passed=None 表示仅提示（不影响退出码）。"""

    name: str
    passed: bool | None
    detail: str = ""


def _looks_like_placeholder(value: str) -> bool:
    """凭据疑似未替换的模板/示例值（`${` 残留、明显假值、内含空白）。"""
    lowered = value.strip().lower()
    return (
        "${" in value
        or "xxx" in lowered
        or lowered.startswith(("your", "example", "test"))
        or any(ch.isspace() for ch in value)
    )


def check_dingtalk_credentials(cfg: DingTalkConfig) -> CheckResult:
    """钉钉凭据齐备性：client_id/client_secret 非空且格式合理（只判断，不打印值）。"""
    problems: list[str] = []
    if not cfg.client_id:
        problems.append("client_id 为空")
    elif _looks_like_placeholder(cfg.client_id):
        problems.append("client_id 格式不合理（疑似占位符/示例值）")
    if not cfg.client_secret:
        problems.append("client_secret 为空")
    elif _looks_like_placeholder(cfg.client_secret):
        problems.append("client_secret 格式不合理（疑似占位符/示例值）")
    if problems:
        return CheckResult(
            "渠道 dingtalk 凭据", False, "；".join(problems) + "（检查 config.yaml 与 .env）"
        )
    return CheckResult("渠道 dingtalk 凭据", True, "已配置，格式合理")


def check_dingtalk_connectivity(
    client_id: str, client_secret: str, timeout: int = NETWORK_TIMEOUT
) -> CheckResult:
    """钉钉连通性：POST accessToken 轻量接口验证凭据有效性（不发消息）。

    成功 = 凭据有效；HTTP 4xx = 凭据错误；超时/DNS/连接失败 = 网络错误，
    分别给出可操作提示。凭据只进请求体，错误信息不回显任何凭据值。
    """
    payload = json.dumps({"appKey": client_id, "appSecret": client_secret}).encode("utf-8")
    req = urllib.request.Request(
        DINGTALK_TOKEN_URL,
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
    except urllib.error.HTTPError as e:
        # HTTPError 是 URLError 子类，必须先于 URLError 捕获
        if 400 <= e.code < 500:
            return CheckResult(
                "渠道 dingtalk 连通性",
                False,
                f"凭据被拒绝（HTTP {e.code}）：请核对 client_id/client_secret 是否正确、"
                "应用是否已启用并开通机器人能力",
            )
        return CheckResult(
            "渠道 dingtalk 连通性",
            False,
            f"钉钉服务端错误（HTTP {e.code}），请稍后重试；凭据本身可能无误",
        )
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        reason = getattr(e, "reason", None) or e
        return CheckResult(
            "渠道 dingtalk 连通性",
            False,
            f"网络错误，无法访问钉钉开放平台: {reason}（检查本机网络/DNS/代理后重试）",
        )
    try:
        body = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return CheckResult("渠道 dingtalk 连通性", False, "响应不是合法 JSON，请稍后重试")
    if isinstance(body, dict) and body.get("accessToken"):
        return CheckResult("渠道 dingtalk 连通性", True, "accessToken 获取成功，凭据有效")
    return CheckResult("渠道 dingtalk 连通性", False, "响应中无 accessToken，凭据可能无效")


def _check_path_template(source_name: str, template: str) -> CheckResult:
    """path_template 渲染测试：用假标识试渲染，只验证语法，不要求文件存在。"""
    name = f"日志源 {source_name} 模板"
    _, leftover = render_path_template(template, PROBE_IDENTIFIER)
    if leftover:
        names = ", ".join(f"{{{placeholder}}}" for placeholder in leftover)
        return CheckResult(
            name, False, f"含未支持的占位符: {names}（当前仅支持 {{identifier}}）"
        )
    if "{identifier}" not in template:
        return CheckResult(name, False, "未包含 {identifier} 占位符，检索标识无法注入路径")
    rendered, _ = render_path_template(template, PROBE_IDENTIFIER)
    return CheckResult(name, True, f"渲染语法正常（试渲染: {rendered}）")


def check_local_dir(cfg: LogSourceConfig) -> list[CheckResult]:
    """local_dir 可达性：目录存在且可读；path_template 只做渲染语法验证。"""
    results: list[CheckResult] = []
    if cfg.path_template:
        results.append(_check_path_template(cfg.name, cfg.path_template))
    if cfg.path:
        root = Path(os.path.expanduser(cfg.path))
        name = f"日志源 {cfg.name} 目录"
        if not root.is_dir():
            results.append(CheckResult(name, False, f"目录不存在: {root}"))
        else:
            try:
                os.listdir(root)
                results.append(CheckResult(name, True, f"目录存在且可读: {root}"))
            except OSError as e:
                results.append(CheckResult(name, False, f"目录不可读: {e}"))
    if not results:
        results.append(
            CheckResult(f"日志源 {cfg.name}（local_dir）", False, "未配置 path 或 path_template")
        )
    return results


def check_ssh_dir(
    cfg: LogSourceConfig, timeout: int = NETWORK_TIMEOUT, *, probe_network: bool = True
) -> list[CheckResult]:
    """ssh_dir 可达性：socket 连 host:port（超时 ≤5 秒）判断网络可达。

    只验证网络层；登录与远端 grep 未验证（拉取时才执行）。
    host 解析失败/端口不可达/超时分别给出明确原因。
    """
    name = f"日志源 {cfg.name} 网络"
    if not cfg.host:
        return [CheckResult(name, False, "host 未配置（检查 logsource 配置）")]
    if not probe_network:
        return [CheckResult(name, None, "网络探测已跳过（--offline）；登录与远端 grep 未验证")]
    try:
        with socket.create_connection((cfg.host, cfg.port), timeout=timeout):
            return [
                CheckResult(
                    name,
                    True,
                    f"网络可达（{cfg.host}:{cfg.port}）；登录与远端 grep 未验证（拉取时才执行）",
                )
            ]
    except socket.gaierror as e:
        return [
            CheckResult(name, False, f"host 解析失败，无法解析 {cfg.host}: {e}（检查 host/DNS）")
        ]
    except TimeoutError:
        return [
            CheckResult(name, False, f"连接超时（{timeout} 秒内无响应）: {cfg.host}:{cfg.port}")
        ]
    except OSError as e:
        return [
            CheckResult(
                name, False, f"连接失败（端口不可达或被拒绝）: {cfg.host}:{cfg.port} — {e}"
            )
        ]
