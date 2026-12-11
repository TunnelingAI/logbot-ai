# logbot-ai 容器镜像模板（P2-4 部署形态）
# 构建上下文为仓库根目录（见同目录 docker-compose.yml），本机验证示例：
#   docker build -f deploy/Dockerfile -t logbot-ai .
#   docker run --rm -v %cd%/config.yaml:/app/config.yaml:ro logbot-ai doctor -c /app/config.yaml
FROM python:3.12-slim

# 控制台实时输出（配合 docker logs / 日志采集）；时区默认东八区
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    TZ=Asia/Shanghai

WORKDIR /app

# slim 基底不带 tzdata，补装后 TZ 才能生效
RUN apt-get update \
    && apt-get install -y --no-install-recommends tzdata \
    && rm -rf /var/lib/apt/lists/*

# 安装真实包（非 editable）。需要 SSH/OSS 日志源时改为：
#   pip install --no-cache-dir '/tmp/src[ssh,oss]'
COPY . /tmp/src
RUN pip install --no-cache-dir /tmp/src \
    && rm -rf /tmp/src

# 数据卷：会话库（sqlite）与轮转日志默认落这里，由 config.yaml 的
# session.db / logging.file 指定（容器内建议 sqlite:////app/data/logbot.db、
# /app/data/logs/logbot.log）。绑定挂载宿主目录时需保证容器内 uid=1000 可写：
#   mkdir -p data && chown 1000:1000 data
RUN useradd --create-home --uid 1000 logbot \
    && mkdir -p /app/data \
    && chown -R logbot:logbot /app
VOLUME /app/data
USER logbot

# 配置与凭据（.env，经 ${VAR} 插值）由挂载注入，不打进镜像（见 docker-compose.yml）
ENTRYPOINT ["logbot"]
CMD ["run", "-c", "/app/config.yaml"]
