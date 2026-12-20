# grafana-dashboard-gen（独立发布就绪工件）

> 状态：**已公开发布（2026-12-20，用户授权）**。GitHub 公开仓 https://github.com/richardsun26/grafana-dashboard-gen （Apache-2.0，含 v1.0.0 标签），面向公网可直接访问。Gitee 镜像 https://gitee.com/robinsun2026/grafana-dashboard-gen 仍为私有（转公开需账号 2FA，用户侧操作，不伪造）。本仓含 tools/grafana_dashboards.py + da-hub/app/metrics.py 参考快照 + 示例 JSON，独立 `--check` 通过（23 指标对表、两份 JSON 字节一致）。

## 1. 工具定位

- 零第三方依赖：仅 Python 3 标准库（`argparse` / `ast` / `json` / `re` / `pathlib`），离线可运行。
- 输入：Prometheus 指标定义文件（本项目为 `da-hub/app/metrics.py`）；输出：两张 Grafana 大盘 JSON（LLM 监控盘 + FinOps 下钻盘）。
- `--check`：只读比对磁盘 JSON 与脚本确定性生成物，并用 AST 核对 PromQL 引用的指标/标签；不一致返回非零。
- 借鉴 Grafana 官方 best practices 与 grafanalib 的“脚本生成大盘”思路，但不引入第三方包；真实参考出处见脚本头部 docstring。

## 2. 独立用法

> 路径说明：副本位于 `oss/grafana-dashboard-gen/`，脚本按自身位置推导默认路径（会指向 `oss/da-hub/app/metrics.py` 与 `oss/docs/grafana_dashboards/`）。在本仓库内运行请用显式路径；正式独立发布时把脚本放到新仓库的 `tools/` 下、指标定义放在 `da-hub/app/metrics.py`，默认路径即恢复为 `<repo>/docs/grafana_dashboards/`。

在 `token-proxy-dev/` 根目录执行只读校验（不写文件）：

```bash
python3 oss/grafana-dashboard-gen/grafana_dashboards.py --check \
  --metrics-py da-hub/app/metrics.py \
  --out docs/grafana_dashboards
```

生成到新目录（示例；不覆盖既有生成物）：

```bash
python3 oss/grafana-dashboard-gen/grafana_dashboards.py \
  --metrics-py da-hub/app/metrics.py \
  --out /tmp/grafana-dashboard-gen-example \
  --datasource-uid da-hub-prom
```

脱离本项目、对接自有指标定义：

```bash
python3 <repo>/tools/grafana_dashboards.py \
  --metrics-py /path/to/your/metrics.py \
  --out /path/to/your/dashboards
```

更多命令样例见 `examples/generate_example.sh`。指标/标签对表与大盘口径详见 `docs/grafana_llm_finops.md`。

## 3. 与本项目边界（明确不做）

- **不在浏览器编辑面板**：改脚本后重新生成 JSON，不手工改 Grafana 面板。
- **不自动写生产 provisioning**：脚本只写 `--out` 指定目录；部署需运维显式复制 JSON 到 Grafana provisioning 目录并 reload，本工件不执行该动作。
- 不联网、不 import 应用代码；`--check` 只读不写；未做真实 Grafana 渲染/截图（见 `docs/grafana_dashboards/render_environment_check.md`）。
- 只新增本目录与 `docs/oss_readiness.md`；不改 `tools/`、`app/`、既有测试、`docs/04B`、`docs/openapi.json`；不建远端仓库、不调用发布 API。
- 原脚本 `tools/grafana_dashboards.py` 与副本 `oss/grafana-dashboard-gen/grafana_dashboards.py` 当前字节一致；后续任一处修改须同步两处并各自跑 `--check`（见 `RELEASE_CHECKLIST.md`）。

## 4. 许可证与发布

许可证：Apache-2.0（LICENSE.md 已替换为官方全文）。发布记录见 `RELEASE_CHECKLIST.md`。
