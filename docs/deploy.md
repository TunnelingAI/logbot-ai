# 部署

三种形态：Docker / systemd（Linux）/ Windows 服务。无论哪种方式，数据目录（会话库、轮转日志）都应落在持久化位置。

> 部署前先在目标机跑一遍 `logbot doctor -c <配置>`，确认配置、agent、渠道与日志源均通过。

## 1. Docker

模板：[deploy/Dockerfile](../deploy/Dockerfile)、[deploy/docker-compose.yml](../deploy/docker-compose.yml)。

```bash
cp config.example.yaml deploy/config.yaml      # 按需修改，数据落到 /app/data：
#   session.db: sqlite:////app/data/logbot.db
#   logging.file: /app/data/logs/logbot.log
mkdir -p deploy/data && chown 1000:1000 deploy/data   # 容器内以 uid=1000 运行
docker compose -f deploy/docker-compose.yml up -d --build
docker compose -f deploy/docker-compose.yml logs -f
```

要点：

- **镜像只含 logbot-ai 本体，不含 agent CLI**。请在派生镜像中按 `backend.type` 安装对应 agent（以其官方安装方式为准）：

  ```dockerfile
  FROM logbot-ai:latest
  USER root
  # 示例：安装 Node.js 运行时后用 npm 安装 opencode（以 opencode 官方文档为准）
  # RUN <安装 agent CLI 的命令>
  USER logbot
  ```

- 配置只读挂载到 `/app/config.yaml`；`.env` 需挂到配置文件同目录（`/app/.env`），程序才会自动加载。
- 需要 `oss_object`（`store=oss`）时，在构建时改为安装 `oss` extra（把 Dockerfile 中的 `pip install --no-cache-dir /tmp/src` 改为 `'/tmp/src[oss]'`）；`ssh_dir` 依赖系统 `ssh` 客户端，slim 基底需自行安装 `openssh-client`。

## 2. systemd（Linux）

模板：[deploy/logbot.service](../deploy/logbot.service)（文件头部含完整步骤）。核心步骤：

```bash
useradd -r -s /usr/sbin/nologin logbot
cd /opt/logbot-ai && python3 -m venv .venv && .venv/bin/pip install .
chown -R logbot:logbot /opt/logbot-ai
mkdir -p /etc/logbot && cp config.example.yaml /etc/logbot/config.yaml
cp .env.example /etc/logbot/.env
cp deploy/logbot.service /etc/systemd/system/logbot.service
systemctl daemon-reload && systemctl enable --now logbot
journalctl -u logbot -f
```

- 模板把 `KillSignal` 设为 `SIGINT`，以触发程序的优雅退出；`Restart=always` 兜底。
- 控制台日志进 journald；落盘轮转由 `logging` 段负责，服务器部署建议配绝对路径（如 `/var/log/logbot/logbot.log`）并保证运行账号可写。

## 3. Windows 服务

用 [NSSM](https://nssm.cc/) 把 `logbot run` 注册为服务：

```powershell
nssm install logbot "C:\logbot\.venv\Scripts\logbot.exe" "run -c C:\logbot\config.yaml"
nssm set logbot AppDirectory C:\logbot
nssm set logbot AppStdout C:\logbot\logs\service.log
nssm set logbot AppStderr C:\logbot\logs\service.log
nssm start logbot
```

也可用任务计划程序：触发器选"系统启动时"，操作为启动 `logbot.exe`、参数 `run -c <配置路径>`、"起始于"填项目目录。

## 4. 企业微信回调的反向代理

企微走 HTTP 回调，需要公网 HTTPS 地址指向 `listen`（默认 `127.0.0.1:8080`）。Nginx 示例：

```nginx
location /wecom/callback {
    proxy_pass http://127.0.0.1:8080;
    proxy_set_header Host $host;
    proxy_set_header X-Real-IP $remote_addr;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
}
```

`location` 路径需与 `channels.wecom.callback_path` 一致。

## 5. 运行须知

- **时区**：相对时间（今天/昨天）固定按 `Asia/Shanghai` 解析；日志时间戳按日志自身写法读取，不做时区转换。
- **单实例**：同一套渠道应用凭据只部署一个实例（长连接/回调会争抢消息）。
- **串行处理**：取证请求在进程内排队，一次只跑一个；耗时取决于日志源与模型。
- **升级**：`pip install -U .`（或重建镜像）后重启；升级前备份会话库文件。
- **停止**：`Ctrl+C` / `systemctl stop logbot` / `docker compose stop`，均走优雅退出。

## 6. 上线检查清单

- [ ] `logbot doctor` 全部通过（容器内：`logbot doctor -c /app/config.yaml`）
- [ ] 白名单已配置；`.env` 未提交版本库
- [ ] 日志能看到渠道连接成功（钉钉/飞书长连接已建立、企微回调可达）
- [ ] 群里发一条带设备标识的消息，收到即时回复与最终结论
- [ ] 会话库与日志文件写入持久化目录，重启后保留
