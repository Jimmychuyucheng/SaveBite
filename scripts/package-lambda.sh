#!/usr/bin/env bash
# 打包 lambda/release/（含純 Python 執行依賴 pg8000、redis）為 zip 並上傳至 S3 部署檔 bucket。
#
# 用法（在 repo 任何位置）：
#   scripts/package-lambda.sh                # 打包並上傳至 S3，印出 LambdaArtifactKey
#   scripts/package-lambda.sh --deploy       # 打包上傳後直接更新 AWS Lambda savebite-release
#   scripts/package-lambda.sh --local-only   # 僅在本機建立 lambda/release/build/lambda-release.zip（不需 AWS 憑證）
set -euo pipefail

PROFILE=savebite-lab
REGION=us-east-1
FUNCTION_NAME=savebite-release
DEPLOY=false
LOCAL_ONLY=false

for arg in "$@"; do
  case "$arg" in
    --deploy) DEPLOY=true ;;
    --local-only) LOCAL_ONLY=true ;;
    *)
      echo "未知參數：$arg（僅支援 --deploy 或 --local-only）" >&2
      exit 1
      ;;
  esac
done

REPO_ROOT="$(git rev-parse --show-toplevel)"
cd "$REPO_ROOT"

if [ "$LOCAL_ONLY" = false ] && [ -n "$(git status --porcelain -- lambda/release)" ]; then
  echo "錯誤：lambda/release/ 有未 commit 的修改，請先 commit 再打包上傳。" >&2
  exit 1
fi

SHA="$(git rev-parse --short=12 HEAD)"
BUILD_ROOT="${REPO_ROOT}/lambda/release/build"
PKG_DIR="${BUILD_ROOT}/package"
ZIP_PATH="${BUILD_ROOT}/lambda-release-${SHA}.zip"

rm -rf "$PKG_DIR" "$ZIP_PATH"
mkdir -p "$PKG_DIR"

# 匯出僅含執行期依賴的 requirements（不含 dev 的 boto3/pytest/ruff），確保為純 Python 套件
# Git Bash 的 mktemp 需要至少六個 X 才能建立唯一的暫存檔。
REQ_TMP="$(mktemp -t savebite-lambda-req.XXXXXX)"
trap 'rm -f "$REQ_TMP"' EXIT

(
  cd "${REPO_ROOT}/lambda/release"
  uv export --frozen --no-dev --no-hashes --no-emit-project -o "$REQ_TMP" >/dev/null
)

uv pip install \
  --python-version 3.12 \
  --only-binary :none: \
  --target "$PKG_DIR" \
  -r "$REQ_TMP" >/dev/null 2>&1 || \
uv pip install \
  --python-version 3.12 \
  --target "$PKG_DIR" \
  -r "$REQ_TMP" >/dev/null

cp "${REPO_ROOT}/lambda/release/index.py" "${PKG_DIR}/index.py"

(
  cd "$PKG_DIR"
  # 注意：必須保留 *.dist-info（pg8000 依賴的 scramp 會在 import 時讀取 package metadata）
  if command -v zip >/dev/null 2>&1; then
    zip -qr "$ZIP_PATH" . -x "*/__pycache__/*" "*.pyc"
  else
    # Windows 的 Git Bash 可能沒有 zip，改用 Python 內建功能建立相同結構。
    uv run --no-project --python 3.12 python - "$ZIP_PATH" <<'PY'
from pathlib import Path
import sys
import zipfile

with zipfile.ZipFile(sys.argv[1], "w", zipfile.ZIP_DEFLATED) as archive:
    for path in Path(".").rglob("*"):
        if path.is_file() and "__pycache__" not in path.parts and path.suffix != ".pyc":
            archive.write(path, path.as_posix())
PY
  fi
)

SIZE_KB="$(du -k "$ZIP_PATH" | cut -f1)"
echo "已建立 Lambda 壓縮檔：${ZIP_PATH}（${SIZE_KB} KB）"

if [ "$LOCAL_ONLY" = true ]; then
  exit 0
fi

ARN="$(aws sts get-caller-identity --profile "$PROFILE" --query Arn --output text)"
case "$ARN" in
  *assumed-role/voclabs/*) ;;
  *) echo "錯誤：目前身分不是 Learner Lab（$ARN），停止。" >&2; exit 1 ;;
esac

BUCKET="$(aws cloudformation describe-stacks --profile "$PROFILE" --region "$REGION" \
  --stack-name savebite-base \
  --query "Stacks[0].Outputs[?OutputKey=='ArtifactBucketName'].OutputValue" --output text)"
KEY="releases/lambda-release-${SHA}.zip"

aws s3 cp "$ZIP_PATH" "s3://${BUCKET}/${KEY}" \
  --profile "$PROFILE" --region "$REGION" --only-show-errors

echo "已上傳 s3://${BUCKET}/${KEY}"
echo "LambdaArtifactKey=${KEY}"

if [ "$DEPLOY" = true ]; then
  aws lambda update-function-code \
    --profile "$PROFILE" --region "$REGION" \
    --function-name "$FUNCTION_NAME" \
    --s3-bucket "$BUCKET" --s3-key "$KEY" \
    --query "{FunctionName:FunctionName,CodeSha256:CodeSha256,LastModified:LastModified}" \
    --output table
  aws lambda wait function-updated-v2 \
    --profile "$PROFILE" --region "$REGION" \
    --function-name "$FUNCTION_NAME"
  echo "已更新並啟用 Lambda：${FUNCTION_NAME}"
fi
