---
name: hello-world
description: "A minimal skill template for testing the Skill Evolution Engine."
version: "0.1.0"
platforms: [darwin, linux]
---

## 能力

这是一个最小化的技能模板，用于测试评估引擎的基本功能。

## 执行步骤

1. 读取 SKILL.md 文件内容
2. 验证 YAML frontmatter 完整性
3. 检查标准章节结构
4. 评估 Token 数量（必须 ≤1500）

## 约束

- 本技能不执行任何 shell 命令
- 不需要额外依赖
- 适用于所有平台

## 相关工具

本引擎提供两种调用方式：

### 路径 A — HTTP 端点（推荐）

```
POST http://127.0.0.1:8788/api/eval/list_skills    # 列出技能
POST http://127.0.0.1:8788/api/eval/view_skill      # 查看技能全文
POST http://127.0.0.1:8788/api/eval/create_skill     # 创建技能
POST http://127.0.0.1:8788/api/eval/update_skill     # 更新技能
POST http://127.0.0.1:8788/api/eval/evolve_skill     # 进化技能
POST http://127.0.0.1:8788/api/eval/get_report       # 获取评估报告
POST http://127.0.0.1:8788/api/eval/list_staged      # 列出暂存区
POST http://127.0.0.1:8788/api/eval/apply_staged     # 应用暂存区
POST http://127.0.0.1:8788/api/eval/reject_staged    # 拒绝暂存区
```

### 路径 B — MCP 工具（可选）

当 `plugin.json` 中 `meta.enable_mcp: true` 时，Agent 可直接调用：

```
list_skills()      # 列出技能
view_skill(name)   # 查看技能全文
create_skill(...)  # 创建技能
update_skill(...)  # 更新技能
evolve_skill(...)  # 进化技能
get_report(name)   # 获取报告
list_staged()      # 列出暂存区
apply_staged(name) # 应用暂存区
reject_staged(name)# 拒绝暂存区
```
