# 部署腳本共用的設定與函式（由其他腳本 source，不要直接執行）。

PROFILE=savebite-lab
REGION=us-east-1
REPO_ROOT=$(git rev-parse --show-toplevel)
SCRIPTS_DIR="$REPO_ROOT/scripts"

die() {
  echo "錯誤：$*" >&2
  exit 1
}

# 一律用 savebite-lab profile 與 us-east-1
awsl() {
  aws --profile "$PROFILE" --region "$REGION" "$@"
}

# 確認目前身分是 Learner Lab（voclabs），不是就停止，避免動到別的帳號
require_lab_identity() {
  local arn
  arn=$(awsl sts get-caller-identity --query Arn --output text) \
    || die "無法取得 AWS 身分。Lab 憑證可能過期，請從 Learner Lab 的 AWS Details 重新貼到 ~/.aws/credentials 的 [$PROFILE]。"
  case "$arn" in
    *assumed-role/voclabs/*) ;;
    *) die "目前身分不是 Learner Lab（$arn），停止。" ;;
  esac
}
