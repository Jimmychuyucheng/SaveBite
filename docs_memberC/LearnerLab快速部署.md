# Learner Lab 快速更新

適用於已照「LearnerLab前後端整合測試.md」做到第 6 步，網站與 runtime 都已建立，只想把修改好的程式放上去測試。以下在專案根目錄的 **Git Bash** 執行。

## 1. 確認版本與登入

若剛重新 Start Lab，先到 AWS Details → AWS CLI → Show 更新本機 `savebite-lab` 的三個暫時憑證，再執行：

~~~bash
git status --short
aws sts get-caller-identity --profile savebite-lab --region us-east-1
~~~

打包使用已 commit 的程式。若有這次要部署的未提交修改，先用 `git add` 指定那些檔案，再執行 `git commit`。已提交就直接下一步。

## 2. 打包並上傳

~~~bash
bash scripts/package-backend.sh
~~~

這個指令會打包後端、db 模組與 React 網頁，並上傳到 S3。成功後記下最後顯示的 `AppArtifactKey=...`。

若這次也修改了 Lambda，才另外執行：

~~~bash
bash scripts/package-lambda.sh
~~~

記下 `LambdaArtifactKey=...`。若 esbuild 出現 EPERM，先關閉本機正在執行的 Vite，再重跑打包。

## 3. 更新既有 runtime

1. AWS 主控台選 `us-east-1` → CloudFormation → `savebite-runtime` → **Update**。
2. 選 **Use current template**。若這次也改了 `runtime.yaml`，選替換範本並上傳 `infra/cloudformation/runtime.yaml`。
3. 將 `AppArtifactKey` 改成第 2 步印出的完整值。只有 Lambda 有更新時才改 `LambdaArtifactKey`，其餘參數保留原值。
4. 查看變更集，確認沒有非預期的 RDS 刪除或替換，再執行。等到 `UPDATE_COMPLETE`。
5. 開啟原本的網站網址，按 `Ctrl + Shift + R` 重新整理。若網址找不到，可在 Stack 的 Outputs 查看 `AlbDnsName`。

若網站暫時回 502，等 EC2 完成更新再重試。持續失敗時，查看 CloudFormation → Events 和 EC2 → Target Groups → Targets。

若 runtime 已刪除或首次建立，請依「LearnerLab前後端整合測試.md」建立 runtime。Seed 是否再次執行取決於 EC2 是否換新並執行開機流程。
