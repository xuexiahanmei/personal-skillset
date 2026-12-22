# YouTube 上傳:七天後重新授權

## 什麼時候要做

上傳時出現 `the saved sign-in no longer works`(或 `invalid_grant`)。
原因是 Google 的 OAuth 應用程式停在「測試」狀態,登入只有 7 天。
2026-12-22 授權的那次,大約 2026-12-29 到期。

## 怎麼做(約 1 分鐘)

1. 跟 Claude 說「重新授權 YouTube」,或自己在 PowerShell 執行:

   ```powershell
   node "$env:USERPROFILE\.claude\skills\youtube-upload\scripts\ytupload.mjs" auth
   ```

2. 瀏覽器打開後,選**擁有頻道的那個 Google 帳號**(不是 Chrome 的預設帳號)。
3. 出現「這個應用程式未經 Google 驗證」,按「繼續」。
4. 權限是「管理您的 YouTube 帳戶」,按「繼續」。
5. 終端機印出頻道名稱 `John Talks Finance` 就完成了。

要在 5 分鐘內按完,超過就重跑一次指令。
如果開到別的瀏覽器設定檔,指令後面加 `--no-browser`,把印出的網址貼到正確的瀏覽器。

專案、憑證都不用重建。

## 目前的設定

- Google Cloud 專案:`youtube-upload`,建在頻道帳號底下。
- 憑證:`%USERPROFILE%\.youtube-upload\`(`client_secret.json`、`token.json`),不進 git。
- 發布狀態:測試。「發布應用程式」按鈕是灰的,推測要先在品牌頁填首頁和隱私權政策網址。
  如果之後有自己的網站,填好並發布後再授權一次,就不會每 7 天過期。
