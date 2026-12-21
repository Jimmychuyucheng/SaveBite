#!/usr/bin/env bash
# 打包後端、共用 db 模組與 React 網頁並上傳到 S3 部署檔 bucket。
#
# 用法（在 repo 任何位置）：scripts/package-backend.sh
#
# - backend/、db/ 和 frontend/ 必須乾淨，確保部署檔對應到已 commit 的版本
# - React 先由 Vite 打包，再放進 backend/app/static，讓 FastAPI 同網址提供網頁
# - 不會把 node_modules、原始碼快取或 .env 放進部署檔
set -euo pipefail

PROFILE=savebite-lab
REGION=us-east-1

cd "$(git rev-parse --show-toplevel)"

if [ -n "$(git status --porcelain -- backend db frontend)" ]; then
  echo "錯誤：backend/、db/ 或 frontend/ 有未 commit 的修改，請先 commit 再打包。" >&2
  exit 1
fi

# Git Bash 的 mktemp 需要至少六個 X，才能建立唯一的暫存資料夾。
TMP_DIR=$(mktemp -d -t savebite-package.XXXXXX)
trap 'rm -rf "$TMP_DIR"' EXIT

# 把已 commit 的後端與共用 db 模組解到暫存目錄，避免包入本機雜檔。
mkdir -p "$TMP_DIR/package"
git archive --format=tar HEAD backend db | tar -xf - -C "$TMP_DIR/package"

# 建置正式 React 網頁，並放入 FastAPI 會讀取的靜態檔位置。
(cd frontend && npm ci && npm run build)
mkdir -p "$TMP_DIR/package/backend/app/static"
cp -a frontend/dist/. "$TMP_DIR/package/backend/app/static/"

ARN=$(aws sts get-caller-identity --profile "$PROFILE" --query Arn --output text)
case "$ARN" in
  *assumed-role/voclabs/*) ;;
  *) echo "錯誤：目前身分不是 Learner Lab（$ARN），停止。" >&2; exit 1 ;;
esac

BUCKET=$(aws cloudformation describe-stacks --profile "$PROFILE" --region "$REGION" \
  --stack-name savebite-base \
  --query "Stacks[0].Outputs[?OutputKey=='ArtifactBucketName'].OutputValue" --output text)
SHA=$(git rev-parse --short=12 HEAD)
KEY="releases/backend-${SHA}.tar.gz"
# macOS 的 tar 會把檔案屬性另存成 ._* 檔一起打包；migration runner 會把
# ._001_initial_schema.sql 當成 SQL 讀取而失敗（UnicodeDecodeError），所以關掉。
COPYFILE_DISABLE=1 tar -czf "$TMP_DIR/backend.tar.gz" -C "$TMP_DIR/package" backend db
# 保險：確認壓縮檔裡沒有 ._* 檔。
if tar -tzf "$TMP_DIR/backend.tar.gz" | grep -q '/\._'; then
  echo "錯誤：壓縮檔含有 macOS ._* 檔，停止上傳。" >&2
  exit 1
fi
aws s3 cp "$TMP_DIR/backend.tar.gz" "s3://${BUCKET}/${KEY}" --profile "$PROFILE" --region "$REGION" --only-show-errors

echo "已上傳 s3://${BUCKET}/${KEY}"
echo "AppArtifactKey=${KEY}"
