# QwenPaw Skill Evolution Engine

[![Version](https://img.shields.io/badge/version-2.1.0-blue)](./plugin.json)
[![License](https://img.shields.io/badge/license-MIT-green)](./LICENSE)
[![Python](https://img.shields.io/badge/python-3.12+-blue.svg)](https://www.python.org/)

> **⚠️ 平台限制**：仅支持 macOS 和 Linux，**不兼容 Windows**。在 Windows 上安装可能导致 QwenPaw 无法启动。

QwenPaw 插件 —— 技能质量评估 + GEPA 反射式进化 + 生命周期管理。

> Skill quality evaluation + GEPA reflective evolution + lifecycle management for QwenPaw agents.

## 核心能力 / Features

- **5 维度自动评估** — structure / completeness / conciseness / safety / code_quality（0-1 评分）
- **GEPA 反射式进化** — 失败日志 → 根因分析 → 针对性补丁 → Holdout 终局验证
- **暂存区机制** — 进化结果写入 `.staged/`，用户确认后生效，不自动覆盖
- **LLM-as-Judge** — 多维语义评估（correctness + procedure_following + conciseness）
- **Token 预算控制** — 实时统计消耗，耗尽自动终止
- **依赖探测** — 自动扫描 shell/import → 写入 frontmatter `require_bins`
- **上下文生成** — 从任务上下文自动生成技能 + 审批卡片 + 一键安装
- **全中文 WebUI** — 技能雷达图、暂存管理、Token 趋势、Agent 切换

## 安装 / Installation

```bash
# 1. 克隆到 QwenPaw 插件目录
cd ~/.qwenpaw/plugins/
git clone https://github.com/YOUR_USERNAME/qwenpaw-skill-evolution.git

# 2. 安装依赖
cd qwenpaw-skill-evolution
pip3 install -r requirements.txt

# 3. 重启 QwenPaw
qwenpaw daemon restart
```

## 配置 / Configuration

编辑 `plugin.json`：

```json
{
  "name": "qwenpaw-skill-evolution",
  "version": "2.1.0",
  "meta": {
    "port": 8788,
    "host": "127.0.0.1",
    "evolution_budget": {
      "max_tokens_per_run": 50000,
      "max_api_calls_per_run": 10,
      "auto_approve_under": 5
    }
  }
}
```

| 字段 | 说明 |
|------|------|
| `port` | Web 控制台端口（默认 8788） |
| `evolution_budget.max_tokens_per_run` | 单次进化最大 Token 消耗 |
| `evolution_budget.max_api_calls_per_run` | 单次进化最大 LLM 调用次数 |
| `evolution_budget.auto_approve_under` | 低于此分数自动触发进化建议 |

## Web 控制台

启动后访问：`http://127.0.0.1:8788/`

- 技能清单卡片（名称 + 评分 + 信任等级徽章）
- 5 维度雷达图（Chart.js）
- 暂存区管理面板（应用/忽略/拒绝）
- Token 消耗趋势图
- Agent 切换（多 Agent 环境）
- 全中文 UI

## API 端点

所有端点通过 HTTP POST 调用 `http://127.0.0.1:8788/api/eval/*`：

| 端点 | 说明 |
|------|------|
| `/api/eval/list_skills` | 列出技能（仅元数据，渐进式披露） |
| `/api/eval/view_skill` | 按需加载技能全文 |
| `/api/eval/create_skill` | 创建技能 + 自动评估 + 约束检查 |
| `/api/eval/update_skill` | 更新技能 → 写入暂存区 |
| `/api/eval/evolve_skill` | 进化技能（Trace 根因 → 迭代优化 → Holdout 验证） |
| `/api/eval/get_report` | 获取评估报告 + 版本历史 + 根因分析 |
| `/api/eval/list_staged` | 列出暂存区待应用变体 |
| `/api/eval/apply_staged` | 应用暂存区变体 |
| `/api/eval/reject_staged` | 拒绝暂存区变体 |
| `/api/eval/create_skill_from_context` | 从上下文自动生成技能 + 审批卡片 |

## 项目结构

```
qwenpaw-skill-evolution/
├── plugin.py              # QwenPaw 标准入口 (PluginApi)
├── plugin.json            # 元数据配置
├── engine/
│   ├── evaluator.py       # 5 维度 SKILL.md 结构评估
│   ├── semantic_judge.py  # LLM-as-Judge 语义评估
│   ├── constraints.py     # 6 项约束门控
│   ├── evolution.py       # GEPA 反射式进化编排
│   ├── template_validator.py  # SKILL.md 模板校验
│   ├── dependency_detector.py # 依赖探测
│   └── llm_router.py      # 统一 LLM 路由
├── trace/
│   ├── analyzer.py        # 失败日志 → 根因报告
│   ├── dataset.py         # 错题本 + 合成数据集 + Holdout
│   └── context_snapshot.py    # 上下文快照提取
├── lifecycle/
│   └── manager.py         # 版本管理 + Staging + 清单同步
├── server/
│   └── app.py             # FastAPI 10 个端点
├── web/                   # 中文控制台 (HTML/CSS/JS)
├── lib/
│   ├── env_adapter.py     # 多 Agent 环境适配
│   └── bootstrap.py       # 零配置初始化
├── bundled_skills/        # 内置种子技能
└── tests/
    └── test_acceptance.py # 49 验收测试
```

## 运行测试

```bash
pip3 install pytest pytest-cov
pytest tests/ -v --cov=engine --cov=lifecycle --cov=trace --cov=server
```

## 卸载

```bash
python3 uninstall.py
```

## 常见问题

**Q: LLM 不可用时会怎样？**
A: 自动降级为纯静态评估，不阻断流程。

**Q: 进化后没有触发热重载？**
A: 进化结果默认写入 `.staged/`，需用户确认后才生效。这是安全设计。

**Q: 多 Agent 环境路径不对？**
A: 所有路径通过 `EnvAdapter` 动态获取，无硬编码。检查 `QWENPAW_AGENT_ID` 环境变量。

**Q: 约束检查报错 `token_size exceeds limit`？**
A: 对非进化技能（manual/customized）仅为信息提示，不强制拦截。只有进化生成的技能才受约束门控。

## License

MIT
