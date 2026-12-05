#!/usr/bin/env bash
# 建立或更新 savebite-runtime：打包後端 → CloudFormation 部署 → 印出網址。
#
# 用法：
#   scripts/runtime-up.sh                                   # 開發用（NAT 1 個、RDS 單一 AZ）
#   scripts/runtime-up.sh NatGatewayCount=2 RdsMultiAz=true # 實驗用
#
# - stack 不存在就建立，已存在就更新（換成目前 commit 的後端，Auto Scaling 一次換一台）
# - 更新時，沒有指定的參數沿用上一次的值
# - ⚠️ 會開始計費（開發設定約 $0.19／小時），用完一定要執行 scripts/runtime-down.sh
set -euo pipefail
# shellcheck source=scripts/common.sh
. "$(dirname "$0")/common.sh"

cd "$REPO_ROOT"
require_lab_identity

KEY=$("$SCRIPTS_DIR/package-backend.sh" | sed -n 's/^AppArtifactKey=//p')
[ -n "$KEY" ] || die "打包或上傳後端失敗。"

echo "部署 savebite-runtime（後端 $KEY）。建立約 14 分鐘，更新視變動而定……"
awsl cloudformation deploy \
  --stack-name savebite-runtime \
  --template-file infra/cloudformation/runtime.yaml \
  --parameter-overrides "AppArtifactKey=$KEY" "$@" \
  --tags project=savebite \
  --no-fail-on-empty-changeset

output() {
  awsl cloudformation describe-stacks --stack-name savebite-runtime \
    --query "Stacks[0].Outputs[?OutputKey=='$1'].OutputValue" --output text
}
echo
echo "完成。"
echo "  網站：      http://$(output AlbDnsName)/"
echo "  健康檢查：  http://$(output AlbDnsName)/health"
echo "  Dashboard： $(output DashboardUrl)"
echo "用完請執行 scripts/runtime-down.sh"
