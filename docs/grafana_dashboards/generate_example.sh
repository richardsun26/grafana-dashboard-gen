#!/usr/bin/env bash
# 示例用法（不是发布脚本）：不联网、不建仓、不改生产 provisioning。
# 在 token-proxy-dev/ 根目录执行：bash oss/grafana-dashboard-gen/examples/generate_example.sh
set -euo pipefail

# 1) 只读校验：PromQL↔metrics.py 对表 + 磁盘 JSON 与脚本生成物逐字节比对；不写文件。
python3 oss/grafana-dashboard-gen/grafana_dashboards.py --check \
  --metrics-py da-hub/app/metrics.py \
  --out docs/grafana_dashboards

# 2) 生成到临时目录示例（去掉注释即可运行；生产 provisioning 需运维显式复制并 reload）。
# python3 oss/grafana-dashboard-gen/grafana_dashboards.py \
#   --metrics-py da-hub/app/metrics.py \
#   --out /tmp/grafana-dashboard-gen-example \
#   --datasource-uid da-hub-prom
