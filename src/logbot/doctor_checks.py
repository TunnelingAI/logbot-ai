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
from logbot.models import (
    DingTalkConfig,
    FeishuConfig,
    LogSourceConfig,
    WeComConfig,
)

# 单项网络检查超时（秒）：HTTP 请求与 socket 连接共用
NETWORK_TIMEOUT = 5

# 钉钉开放平台「获取企业内部应用 accessToken」轻量接口（仅校验凭据有效性）
# 注意：v1.0 OAuth 接口托管在 api.dingtalk.com；oapi.dingtalk.com 是旧版 openapi 域名，不路由 /v1.0/
DINGTALK_TOKEN_URL = "https://api.dingtalk.com/v1.0/oauth2/accessToken"

# 飞书开放平台「获取企业自建应用 tenant_access_token」轻量接口（仅校验凭据有效性）
FEISHU_TOKEN_URL = "https://open.feishu.cn/open-apis/auth/v3/tenant_access_token/internal"

# 企业微信「获取 access_token」轻量接口（仅校验凭据有效性）
WECOM_TOKEN_URL = "https://qyapi.weixin.qq.com/cgi-bin/gettoken"

# 企微回调 EncodingAESKey 标准长度（43 字符，Base64 解码后 32 字节）
WECOM_AES_KEY_LEN = 43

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


def check_feishu_credentials(cfg: FeishuConfig) -> CheckResult:
    """飞书凭据齐备性：app_id/app_secret 非空且格式合理（只判断，不打印值）。"""
    problems: list[str] = []
    if not cfg.app_id:
        problems.append("app_id 为空")
    elif _looks_like_placeholder(cfg.app_id):
        problems.append("app_id 格式不合理（疑似占位符/示例值）")
    if not cfg.app_secret:
        problems.append("app_secret 为空")
    elif _looks_like_placeholder(cfg.app_secret):
        problems.append("app_secret 格式不合理（疑似占位符/示例值）")
    if problems:
        return CheckResult(
            "渠道 feishu 凭据", False, "；".join(problems) + "（检查 config.yaml 与 .env）"
        )
    return CheckResult("渠道 feishu 凭据", True, "已配置，格式合理")


def check_feishu_connectivity(
    app_id: str, app_secret: str, timeout: int = NETWORK_TIMEOUT
) -> CheckResult:
    """飞书连通性：POST tenant_access_token 轻量接口验证凭据有效性（不发消息）。

    成功 = 凭据有效；飞书对无效凭据常返回 HTTP 200 + 非零业务码，
    因此除 HTTP 状态外还校验响应体 code==0 且含 tenant_access_token。
    凭据只进请求体，错误信息不回显任何凭据值。
    """
    name = "渠道 feishu 连通性"
    payload = json.dumps({"app_id": app_id, "app_secret": app_secret}).encode("utf-8")
    req = urllib.request.Request(
        FEISHU_TOKEN_URL,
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
                name,
                False,
                f"凭据被拒绝（HTTP {e.code}）：请核对 app_id/app_secret 是否正确、"
                "应用是否已启用并开通机器人能力",
            )
        return CheckResult(
            name, False, f"飞书服务端错误（HTTP {e.code}），请稍后重试；凭据本身可能无误"
        )
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        reason = getattr(e, "reason", None) or e
        return CheckResult(
            name,
            False,
            f"网络错误，无法访问飞书开放平台: {reason}（检查本机网络/DNS/代理后重试）",
        )
    try:
        body = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return CheckResult(name, False, "响应不是合法 JSON，请稍后重试")
    if not isinstance(body, dict):
        return CheckResult(name, False, "响应格式异常，请稍后重试")
    if body.get("code") == 0 and body.get("tenant_access_token"):
        return CheckResult(name, True, "tenant_access_token 获取成功，凭据有效")
    # 飞书对无效凭据常返回 HTTP 200 + 非零业务码
    return CheckResult(
        name,
        False,
        f"凭据无效（code={body.get('code', '?')} msg={body.get('msg', '?')}）："
        "请核对 app_id/app_secret 与应用启用状态",
    )


def _check_path_template(source_name: str, template: str) -> CheckResult:
    """path_template 渲染测试：用假标识试渲染，只验证语法，不要求文件存在。"""
    name = f"日志源 {source_name} 模板"
    _, leftover = render_path_template(template, PROBE_IDENTIFIER)
    if leftover:
        names = ", ".join(f"{{{placeholder}}}" for placeholder in leftover)
        return CheckResult(name, False, f"含未支持的占位符: {names}（当前仅支持 {{identifier}}）")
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


def check_http(cfg: LogSourceConfig) -> list[CheckResult]:
    """http 日志源：只做配置校验，不发起请求（日志接口常带凭据，避免 doctor 误触发拉取）。"""
    name = f"日志源 {cfg.name}（http）"
    results: list[CheckResult] = []
    if cfg.url_template:
        results.append(_check_path_template(cfg.name, cfg.url_template))
    if cfg.method not in ("GET", "POST"):
        results.append(CheckResult(name, False, f"method 取值非法: {cfg.method}（可选 GET/POST）"))
    if cfg.response_format not in ("text", "json"):
        results.append(
            CheckResult(
                name, False, f"response_format 取值非法: {cfg.response_format}（可选 text/json）"
            )
        )
    if not results:
        results.append(
            CheckResult(name, True, f"配置就绪（{cfg.method}），拉取时才发起请求")
        )
    return results


def check_oss_object(cfg: LogSourceConfig) -> list[CheckResult]:
    """oss_object 日志源：校验存储后端配置与可选依赖；不连接对象存储。"""
    name = f"日志源 {cfg.name}（oss_object）"
    results: list[CheckResult] = []
    if cfg.path_template:
        results.append(_check_path_template(cfg.name, cfg.path_template))
    if cfg.store not in ("oss", "local"):
        return [CheckResult(name, False, f"store 取值非法: {cfg.store}（可选 oss/local）")]
    if cfg.store == "local":
        root = Path(os.path.expanduser(cfg.path))
        if not root.is_dir():
            results.append(CheckResult(name, False, f"存储根目录不存在: {root}"))
        else:
            results.append(CheckResult(name, True, f"本地对象存储目录可读: {root}"))
    else:
        missing = [
            label
            for label, value in (
                ("bucket", cfg.bucket),
                ("endpoint", cfg.endpoint),
                ("access_key_id", cfg.access_key_id),
                ("access_key_secret", cfg.access_key_secret),
            )
            if not value
        ]
        if missing:
            results.append(
                CheckResult(name, False, f"缺少必填配置: {', '.join(missing)}")
            )
        else:
            try:
                import oss2  # noqa: F401 - 仅探测可选依赖是否已安装
            except ImportError:
                results.append(
                    CheckResult(
                        name, False, "缺少可选依赖 oss2: pip install 'logbot-ai[oss]'"
                    )
                )
            else:
                results.append(
                    CheckResult(name, True, f"配置就绪（bucket={cfg.bucket}），拉取时才连接")
                )
    if cfg.fetch_mode == "async":
        note = "" if cfg.trigger_url else "；未配置 trigger_url，不会下发上传指令"
        results.append(
            CheckResult(
                f"{name} 异步回传",
                True,
                f"等待对象落盘最长 {cfg.wait_timeout} 秒，轮询间隔 {cfg.poll_interval} 秒{note}",
            )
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
            CheckResult(name, False, f"连接失败（端口不可达或被拒绝）: {cfg.host}:{cfg.port} — {e}")
        ]


def check_wecom_credentials(cfg: WeComConfig) -> CheckResult:
    """企微凭据齐备性 + 占位符/长度校验（不发起网络请求）。"""
    fields = {
        "corp_id": cfg.corp_id,
        "secret": cfg.secret,
        "token": cfg.token,
        "aes_key": cfg.aes_key,
    }
    missing = [name for name, value in fields.items() if not value]
    if not cfg.agent_id:
        missing.append("agent_id")
    if missing:
        return CheckResult("渠道 wecom 凭据", False, f"未配置: {', '.join(missing)}")
    placeholders = [name for name, value in fields.items() if _looks_like_placeholder(value)]
    if placeholders:
        return CheckResult(
            "渠道 wecom 凭据", False, f"疑似模板占位未替换: {', '.join(placeholders)}"
        )
    if len(cfg.aes_key) != WECOM_AES_KEY_LEN:
        return CheckResult(
            "渠道 wecom 凭据",
            False,
            f"aes_key 长度应为 {WECOM_AES_KEY_LEN} 字符，当前 {len(cfg.aes_key)}",
        )
    return CheckResult("渠道 wecom 凭据", True, "corp_id/secret/token/aes_key/agent_id 已配置")


def check_wecom_connectivity(corp_id: str, secret: str) -> CheckResult:
    """gettoken 轻量接口连通性（只验证凭据，不发消息；token 内容不回显）。"""
    query = urllib.parse.urlencode({"corpid": corp_id, "corpsecret": secret})
    req = urllib.request.Request(f"{WECOM_TOKEN_URL}?{query}")
    try:
        with urllib.request.urlopen(req, timeout=NETWORK_TIMEOUT) as resp:
            payload = json.loads(resp.read().decode())
    except urllib.error.HTTPError as e:
        return CheckResult(
            "渠道 wecom 连通性", False, f"服务端返回 HTTP {e.code}（检查网络或代理）"
        )
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        return CheckResult("渠道 wecom 连通性", False, f"网络不可达: {e}")
    if payload.get("errcode") == 0 and payload.get("access_token"):
        return CheckResult("渠道 wecom 连通性", True, "凭据有效（gettoken 成功）")
    return CheckResult(
        "渠道 wecom 连通性",
        False,
        f"凭据被拒绝 errcode={payload.get('errcode')} errmsg={payload.get('errmsg')}",
    )
