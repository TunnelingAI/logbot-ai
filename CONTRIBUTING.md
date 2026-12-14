# 贡献指南

感谢关注 logbot-ai！

## 如何参与

- **提 Issue**：bug 请附 `logbot.log` 相关片段（隐去凭据）与复现步骤；新需求请描述场景与预期
- **提 PR**：fork → 分支开发 → `ruff check` + `pytest` 通过 → 提交
- **好的切入点**：新的日志源适配器（实现 `LogSource` 接口，步骤见 [docs/logsource-dev.md](docs/logsource-dev.md)）、新的 IM 渠道、文档改进

## 本地开发

```bash
git clone https://github.com/TunnelingAI/logbot-ai
cd logbot-ai
pip install -e ".[dev]"   # 含 ruff、pytest 与全部可选依赖（测试套件需要）
pytest -q          # 运行测试
ruff check .       # 代码风格检查
```

## 代码规范

- Python ≥ 3.11，遵循 ruff 默认规则（E/F/W/I）
- 提交信息：动词开头的祈使句（如 "add ssh logsource adapter"）
- 安全红线：任何凭据、真实 IP、内部路径不得进入代码、测试与文档
