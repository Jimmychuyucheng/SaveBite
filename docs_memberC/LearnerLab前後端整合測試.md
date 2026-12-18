# Learner Lab 開啟網站

以下使用 Windows 的 Git Bash。這份只帶你開啟網站。部署會建立會計費的 AWS 資源，請先確認組員使用同一個 Lab、區域與 Stack 名稱。

## 1. 開啟 Lab

在 AWS Academy 開啟 Learner Lab，按 **Start Lab**。變綠後按 **AWS**，確認區域是 **us-east-1**。回到 Lab 頁面，開 **AWS Details → AWS CLI → Show**。

在檔案總管開啟 `%USERPROFILE%\.aws`，用記事本編輯 `credentials`（沒有副檔名），更新 `[savebite-lab]` 區塊。三個值從 Show 複製，請勿傳給別人。
每次重新 Start Lab 都要重新更新三個暫時憑證，再執行身分確認。舊憑證可能會顯示 `ExpiredToken`，不能因為 AWS 主控台已開啟就假設 CLI 憑證仍有效。

~~~ini
[savebite-lab]
aws_access_key_id = 填入 Access Key ID
aws_secret_access_key = 填入 Secret Access Key
aws_session_token = 填入 Session Token
~~~

## 2. 確認工具與身分

在 Git Bash 執行，專案路徑改成自己的位置。

~~~bash
cd "<專案根目錄>"
git --version
aws --version
node --version
npm --version
uv --version
export PYTHONUTF8=1
export AWS_CLI_FILE_ENCODING=UTF-8
aws sts get-caller-identity --profile savebite-lab --region us-east-1
~~~

工具找不到時先安裝該工具。身分應為團隊使用的 Learner Lab，憑證過期就回第 1 步更新。部署腳本使用已 commit 的版本，先用 `git status --short` 確認程式與模板已提交。只提交要部署的程式與模板，不要提交 `mydocs/` 或憑證。

`AWS_CLI_FILE_ENCODING` 讓 AWS CLI 用 UTF-8 讀取含中文的 YAML。每次開新的 Git Bash 都要重新執行 `export AWS_CLI_FILE_ENCODING=UTF-8`，避免出現 `text contents could not be decoded`。

## 3. 確認共用資源(略)

~~~bash
aws cloudformation describe-stacks --profile savebite-lab --region us-east-1 --query "Stacks[].[StackName,StackStatus]" --output table
~~~

若 `savebite-network` 與 `savebite-base` 已存在且建立成功，直接到第 4 步。只有不存在的 Stack 才建立，先 network 再 base。若狀態失敗或仍在進行，先到 AWS 主控台 CloudFormation 查看事件。

~~~bash
aws cloudformation create-stack --profile savebite-lab --region us-east-1 --stack-name savebite-network --template-body file://infra/cloudformation/network.yaml --tags Key=project,Value=savebite
aws cloudformation wait stack-create-complete --profile savebite-lab --region us-east-1 --stack-name savebite-network
aws cloudformation create-stack --profile savebite-lab --region us-east-1 --stack-name savebite-base --template-body file://infra/cloudformation/base.yaml --tags Key=project,Value=savebite
aws cloudformation wait stack-create-complete --profile savebite-lab --region us-east-1 --stack-name savebite-base
~~~

## 4. 打包與上傳

~~~bash
bash scripts/package-backend.sh
bash scripts/package-lambda.sh
~~~

兩個腳本都成功後，設定這次版本的檔案名稱。

~~~bash
ARTIFACT_KEY="releases/backend-$(git rev-parse --short=12 HEAD).tar.gz"
LAMBDA_KEY="releases/lambda-release-$(git rev-parse --short=12 HEAD).zip"
echo "$ARTIFACT_KEY"
echo "$LAMBDA_KEY"
~~~

若打包出現 `mktemp: too few X's in template`，確認使用 Git Bash 並重跑修正後的腳本。若 npm 出現 esbuild 檔案使用中或 `EPERM unlink`，先停止前端開發伺服器，再重跑。

## 5. 建立或更新網站

先確認部署檔位置有值，並檢查模板能否讀取。這個檢查不會建立資源。

~~~bash
echo "$ARTIFACT_KEY"
echo "$LAMBDA_KEY"
aws cloudformation validate-template --profile savebite-lab --region us-east-1 --template-body file://infra/cloudformation/runtime.yaml
~~~

兩個位置都應以 `releases/` 開頭。若模板檢查失敗，先確認第 2 步的 UTF-8 設定，修正後再繼續。

若 `savebite-runtime` 不存在，執行：

~~~bash
aws cloudformation create-stack --profile savebite-lab --region us-east-1 --stack-name savebite-runtime --template-body file://infra/cloudformation/runtime.yaml --parameters "ParameterKey=AppArtifactKey,ParameterValue=$ARTIFACT_KEY" "ParameterKey=LambdaArtifactKey,ParameterValue=$LAMBDA_KEY" "ParameterKey=NatGatewayCount,ParameterValue=1" "ParameterKey=AppEnv,ParameterValue=dev" "ParameterKey=SeedDemoData,ParameterValue=true" --tags Key=project,Value=savebite
aws cloudformation wait stack-create-complete --profile savebite-lab --region us-east-1 --stack-name savebite-runtime
~~~

若 runtime 已存在，開 AWS 主控台 **CloudFormation → savebite-runtime → Update**，選上傳 `infra/cloudformation/runtime.yaml`。將 AppArtifactKey、LambdaArtifactKey 填入第 4 步輸出的值，AppEnv 選 dev，SeedDemoData 選 true，其餘保留原設定。檢查變更後送出，等到 UPDATE_COMPLETE。若顯示失敗，查看 Events。更新可能替換 EC2 並產生費用。

開發環境啟動時會使用 A 的 sample_restaurants.json 匯入店家，再用 A 的工具產生 100 篇貼文。資料分布在不同縣市。網站依目前地圖位置和範圍顯示。示範貼文沒有照片、店家帳號或 Email 訂閱。

## 6. 開啟網站

~~~bash
ALB_DNS=$(aws cloudformation describe-stacks --profile savebite-lab --region us-east-1 --stack-name savebite-runtime --query "Stacks[0].Outputs[?OutputKey=='AlbDnsName'].OutputValue" --output text)
echo "http://$ALB_DNS/"
curl -fsS "http://$ALB_DNS/health"
~~~

把 echo 顯示的網址貼到瀏覽器。先確認 `/health` 回傳 `{"status":"ok"}`。地圖預設在臺北市政府附近。若看不到測試貼文，確認 runtime 已完成更新、AppEnv 為 dev、SeedDemoData 為 true；示範資料會過期，且附近可能沒有貼文，可移動到有資料的區域或重新產生示範資料。

公開 HTTP 不加密，請勿在上面輸入正式密碼或 Token。需要安全登入時，請使用團隊已設定的 HTTPS 網址，或依 AWS Session Manager 文件開啟本機轉發通道。

### 網站出現 502 時

Learner Lab 停止或結束時，EC2 可能會停止。重新 Start Lab 後，等 EC2 啟動並通過健康檢查，再測網站。若仍是 502：

1. 開 EC2 → Load Balancing → Target Groups → runtime 的目標群組 → **Targets**。確認目標狀態為 **Healthy**，並記下不健康原因。
2. 開 EC2 → Instances → `savebite-app` → Connect → **SSM Session Manager**，在主機執行：

~~~bash
sudo systemctl is-active savebite
curl -i http://127.0.0.1:8000/health
~~~

FastAPI 正常時，第一行是 `active`，第二行包含 `HTTP/1.1 200 OK`。若主機本機正常但網站仍 502，檢查 Target 狀態與 CloudFormation Events。此時不要先改 Cognito 或 S3，因為 502 可能在請求到達應用程式之前就發生。

## 7. 用完關閉

確認組員都用完、RDS 資料不需保留後，才刪除 runtime。範本會刪除 runtime 的 RDS 且不保留快照。刪除前確認區域是 us-east-1、名稱是 `savebite-runtime`，不要誤刪共用的 network 或 base Stack。

~~~bash
aws cloudformation delete-stack --profile savebite-lab --region us-east-1 --stack-name savebite-runtime
aws cloudformation wait stack-delete-complete --profile savebite-lab --region us-east-1 --stack-name savebite-runtime
~~~

保留共用 network、base，除非團隊決定一併清除。最後回 Learner Lab 按 **End Lab**。

若刪除時顯示 `ExpiredToken`，先更新第 1 步的三個暫時憑證。若 Stack 是 `DELETE_IN_PROGRESS`，等待完成；若是 `DELETE_FAILED`，到 CloudFormation → Stack → **Events** 查看第一個失敗原因，不要直接 Force delete，避免留下仍會收費的資源。若是 `DELETE_COMPLETE`，Stack 從預設清單消失是正常的。

結束 Learner Lab 不代表所有 AWS 資源都刪除。ALB、RDS、NAT Gateway 等資源可能繼續產生費用；確認部署測試完成後，再依團隊決定是否刪除 runtime。
