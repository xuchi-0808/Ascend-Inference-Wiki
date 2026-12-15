# Ascend Inference Wiki

本仓库的贡献与维护规约集中在 [CONTRIBUTING.md](CONTRIBUTING.md)。修改本仓库（写文档、改配置、动主题覆盖）之前请先通读它。

## 维护者分支规则（强制）

- **严禁在 `master` 上修改、提交或本地合并，严禁向 `master` 直接推送或强推。** 文档、配置、紧急修复和单行改动一律适用。
- 修改前和提交前都必须用 `git branch --show-current` 确认当前分支为 `dev`。若不在 `dev`，先检查工作区并安全切换。无法安全切换时立即停止并说明原因。
- 推送前必须核对目标为 `origin/dev`。主线只接受通过 GitHub PR 合入的变更，维护者使用 `dev` → `master`。遇到冲突或检查失败不得绕过 PR。
- 合并后保留 `dev`，按[贡献指南第 7 节](CONTRIBUTING.md#7-提交方式)核对合并结果并同步分支。
