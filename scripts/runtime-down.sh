#!/usr/bin/env bash
# 刪除 savebite-runtime，並確認會計費的資源都已經不見。
#
# 用法：scripts/runtime-down.sh
#
# - 刪除約 25 分鐘（主要在等 RDS 與 Lambda 的網路介面）
# - network、base 兩個 stack 不會動
set -euo pipefail
# shellcheck source=scripts/common.sh
. "$(dirname "$0")/common.sh"

require_lab_identity

if ! awsl cloudformation describe-stacks --stack-name savebite-runtime >/dev/null 2>&1; then
  echo "savebite-runtime 不存在，不用刪除。"
  exit 0
fi

echo "刪除 savebite-runtime，約 25 分鐘……"
awsl cloudformation delete-stack --stack-name savebite-runtime
awsl cloudformation wait stack-delete-complete --stack-name savebite-runtime

# 確認主要的計費資源都已刪除（空白代表沒有）
nat=$(awsl ec2 describe-nat-gateways --filter Name=state,Values=pending,available \
  --query 'NatGateways[].NatGatewayId' --output text)
ec2=$(awsl ec2 describe-instances \
  --filters Name=tag:project,Values=savebite Name=instance-state-name,Values=pending,running \
  --query 'Reservations[].Instances[].InstanceId' --output text)
rds=$(awsl rds describe-db-instances --query 'DBInstances[].DBInstanceIdentifier' --output text)
redis=$(awsl elasticache describe-cache-clusters --query 'CacheClusters[].CacheClusterId' --output text)
alb=$(awsl elbv2 describe-load-balancers --query 'LoadBalancers[].LoadBalancerName' --output text)

if [ -n "$nat$ec2$rds$redis$alb" ]; then
  echo "⚠️ 還有計費資源沒刪掉，請到 Console 檢查：NAT=[$nat] EC2=[$ec2] RDS=[$rds] Redis=[$redis] ALB=[$alb]" >&2
  exit 1
fi
echo "刪除完成，沒有剩下會計費的資源。"
echo "（ElastiCache 的網路介面和 RDS 自動備份快照可能還要幾分鐘才會消失，由 AWS 自動清除，不收費。）"
