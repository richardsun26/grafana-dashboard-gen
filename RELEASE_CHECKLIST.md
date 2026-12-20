# 发布记录（T-P13-01，2026-12-17 已授权执行）

## 发布事实

| 动作 | 结果 |
|---|---|
| 工件来源 | 源自 `tools/grafana_dashboards.py`（零依赖原创实现，选型见 docs/oss_readiness.md） |
| 指标参考副本 | 发布仓含 `da-hub/app/metrics.py` 字节快照作自测基准 |
| 独立校验 | 发布仓默认路径 `python3 tools/grafana_dashboards.py --check`：23 指标对表通过、两份 JSON 字节一致（rc=0） |
| 许可证 | Apache-2.0 官方全文（apache.org/LICENSE-2.0.txt），用户 2026-12-17 决策选定 |
| 远端仓库 | https://gitee.com/robinsun2026/grafana-dashboard-gen （内容已推送，含 v1.0.0 标签） |
| 可见性 | **GitHub 公开（2026-12-20）**：https://github.com/richardsun26/grafana-dashboard-gen 已公开发布并打 v1.0.0 标签；Gitee 镜像仍私有（账号 2FA 为用户侧操作，不伪造公开状态） |

## 诚实边界

- 已发布≠已公开：仓库链接真实存在但当前仅私有可见，转公开动作属 Gitee 账号安全设置（用户侧），不伪造公开状态。
- 本工具保证 JSON 可生成、PromQL 与指标定义对表一致；未做真实 Grafana 渲染/截图（见 T-P9-03）。
- 发布仓副本为 E26 版本（含 status 标签演进）；主仓与本副本任一侧修改须同步并各自重跑 --check。
