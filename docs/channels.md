# 渠道接入

支持钉钉、飞书、企业微信三个渠道，可同时启用。各平台后台的菜单名称可能随版本调整，以实际界面为准。

## 通用行为

| 行为 | 说明 |
| --- | --- |
| 触发 | 群聊需 @机器人；钉钉/飞书/企微的单聊会话直接发送即可 |
| 消息类型 | 仅处理文本消息；其他类型回复提示，不进入模型 |
| 处理流程 | 白名单校验 → 提取检索标识与时间窗 → 即时回复"开始取证" → 后台拉日志并调用模型 → 回复结论 |
| 无检索标识 | 走纯对话（不拉日志） |
| 无证据 | 把逐源的"无匹配 / 失败原因"告知模型，由模型换关键词、放宽时间窗或用自己的技能补充排查；模型调用失败时才确定性回复逐源原因（详见 [日志拉取与取证流程](forensics.md)） |
| 会话 | 按「渠道 + 群」隔离；同一群内连续对话保留上下文 |
| 重置 | 发送 `重置`、`/reset` 或 `新会话`，下一条消息开启新会话 |
| 回复 | 纯文本，单条最多 3000 字 |
| 并发 | 取证请求在进程内排队，一次只处理一个 |

**白名单**：全局 `security.allow_conversations` / `allow_senders` 对所有渠道生效；飞书、企微另有渠道级 `allow_chats` / `allow_users`。空列表 = 不限制。

**获取白名单 ID**：把白名单临时填一个不存在的值，发一条消息，日志会打印 `[拒绝] 非白名单来源` 并给出会话 ID 与用户 ID，再把真实值填回去。

## 钉钉（Stream 长连接）

无需公网地址，运行主机能访问钉钉开放平台即可。

1. 钉钉开放平台 → 应用开发 → 创建**企业内部应用**。
2. 在「凭证与基础信息」记下 **Client ID**、**Client Secret**（即 AppKey / AppSecret）。
3. 为应用添加**机器人**能力，消息接收方式使用 **Stream 模式**（无需配置回调地址）。
4. 发布应用版本，使应用在组织内可用。
5. 把机器人添加到目标群（群设置 → 智能群助手 → 添加机器人）。

`.env`：

```dotenv
DD_CLIENT_ID=xxx
DD_CLIENT_SECRET=xxx
```

`config.yaml`：

```yaml
channels:
  dingtalk:
    enabled: true
    client_id: ${DD_CLIENT_ID}
    client_secret: ${DD_CLIENT_SECRET}
```

## 飞书（长连接事件订阅）

无需公网地址。先安装可选依赖：`pip install ".[feishu]"`。

1. 飞书开放平台 → 创建**企业自建应用**，在「凭证与基础信息」记下 **App ID**、**App Secret**。
2. 为应用添加**机器人**能力。
3. 「权限管理」开通收发消息权限：`im:message` 与 `im:message:send_as_bot`；最小集为「接收群聊中@机器人消息」「读取用户发给机器人的单聊消息」「以应用的身份发消息」。
4. 「事件与回调」→ 订阅方式选择**使用长连接接收事件** → 添加事件 `im.message.receive_v1`。
5. 「版本管理与发布」创建版本并发布（需管理员审核）。
6. 把应用添加进群。

`.env`：

```dotenv
FS_APP_ID=xxx
FS_APP_SECRET=xxx
```

`config.yaml`：

```yaml
channels:
  feishu:
    enabled: true
    app_id: ${FS_APP_ID}
    app_secret: ${FS_APP_SECRET}
    # allow_chats: [oc_xxx]    # 群白名单（chat_id）
    # allow_users: [ou_xxx]    # 用户白名单（open_id）
```

## 企业微信（HTTP 回调）

需要公网 HTTPS 地址反向代理到本机，先安装可选依赖：`pip install ".[wecom]"`。

1. 企业微信管理后台 → 应用管理 → 创建**自建应用**，记下 **AgentId** 与 **Secret**；在「我的企业」记下**企业 ID（CorpID）**。
2. 在应用的「接收消息 → 设置 API 接收」中准备三项：URL 填 `https://<你的域名>/wecom/callback`，Token 与 EncodingAESKey 点随机生成。**先不要保存**——保存时企微会立即校验，服务需已启动。
3. 把凭据写入 `.env` 与 `config.yaml`，启动 logbot（回调网关监听 `listen` 地址）。
4. 回到后台点保存，校验通过即接入成功。
5. 在应用详情页的「企业可信IP」中加入运行主机的出口 IP。
6. 把应用添加进群（群设置 → 群机器人 → 添加 → 选择该应用）。

`.env`：

```dotenv
WX_CORP_ID=xxx
WX_CORP_SECRET=xxx
WX_AGENT_ID=1000002
WX_TOKEN=xxx
WX_AES_KEY=xxx
```

`config.yaml`：

```yaml
channels:
  wecom:
    enabled: true
    corp_id: ${WX_CORP_ID}
    secret: ${WX_CORP_SECRET}
    agent_id: ${WX_AGENT_ID}
    token: ${WX_TOKEN}
    aes_key: ${WX_AES_KEY}
    listen: "127.0.0.1:8080"       # 仅本机监听，由反向代理终结 TLS
    callback_path: "/wecom/callback"
```

Nginx 反向代理示例见 [部署](deploy.md#4-企业微信回调的反向代理)。`location` 路径必须与 `callback_path` 一致。

## 验证

```bash
logbot doctor -c config.yaml   # 渠道凭据与连通性检查
logbot run -c config.yaml      # 日志出现连接成功后，在群里 @机器人 发一条带设备标识的消息
```

## 排障

| 现象 | 排查方向 |
| --- | --- |
| 启动报缺少渠道依赖 | 对应渠道未安装 extra（`[feishu]` / `[wecom]`） |
| 群里发消息没有任何反应 | 日志有无"收到消息"；没有则检查：机器人是否进群、是否 @ 了机器人、应用是否已发布 |
| 日志 `[拒绝] 非白名单来源` | 按日志给出的会话/用户 ID 更新白名单 |
| 钉钉连不上 | `client_id` / `client_secret` 是否正确、应用是否已发布 |
| 飞书收不到消息 | 事件 `im.message.receive_v1` 是否订阅、是否选择长连接方式、权限是否开通并发布 |
| 企微保存 URL 校验失败 | 服务是否已启动、反代路径与 `callback_path` 是否一致、Token / EncodingAESKey 是否与配置一致 |
| 企微能收不能回 | `agent_id` 是否正确、企业可信 IP 是否已配置 |
| 一直排队不回复 | 前一条取证尚未结束（串行处理）；查看日志定位是日志源超时还是模型调用超时 |
