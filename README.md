# personal-skillset

個人用的 Claude Code skills。每個子資料夾是一個 skill(`<name>/SKILL.md`)。

| Skill | 做什麼 |
| --- | --- |
| [`line-bridge`](line-bridge/SKILL.md) | 讀取、回覆、自動回覆、即時監看 LINE 聊天(LINE 桌面版的無障礙 UI Automation,像螢幕閱讀器一樣讀精確文字;送出不搶焦點,可跨螢幕與虛擬桌面;需 `pip install uiautomation`) |
| [`wechat-bridge`](wechat-bridge/SKILL.md) | 讀取、回覆、自動回覆、即時監看微信聊天(微信電腦版 4.x 的無障礙 UI Automation 讀精確文字,從頭像在左或右判斷誰發的;最小化也能讀寫;需 `pip install uiautomation`) |
| [`discord-bridge`](discord-bridge/SKILL.md) | 讀取、回覆、即時監看 Discord(瀏覽器上自己已登入的分頁) |
| [`cloned-voice`](cloned-voice/SKILL.md) | 用複製的聲音把文字念出來(WSL 裡的 VoxCPM2 服務,平靜/爆音兩種語氣) |
| [`speech-to-text`](speech-to-text/SKILL.md) | 錄音、影片轉逐字稿與字幕,可標出誰在說話,也可只留靠近麥克風的人、濾掉背景聊天(本機 Whisper large-v3 + 說話者分辨,不上傳;執行環境 `venv/` 與模型 `models/` 放在 `speech-to-text/` 底下,不進 git) |
| [`douyin-transcribe`](douyin-transcribe/SKILL.md) | 抖音分享連結轉逐字稿:無頭瀏覽器讓頁面自己拿影片資料、只抓音訊串流、再交給 `speech-to-text`(可只轉前 N 秒、可標說話人;執行環境在 `C:\dev-workspace\tools\douyin-transcribe`) |
| [`jobs-104`](jobs-104/SKILL.md) | 搜尋、閱讀 104 人力銀行職缺(直接讀 104 網站用的 JSON,不需登入) |
| [`marstw-cart`](marstw-cart/SKILL.md) | 戰神 MARS 商品查口味與庫存,在自己的 Chrome 分頁把指定口味加入購物車(不結帳) |
| [`youtube-upload`](youtube-upload/SKILL.md) | 上傳影片到自己的 YouTube 頻道(官方 API,可排程、播放清單、縮圖、斷點續傳),查處理狀態、改標題與公開狀態 |

## 安裝

Claude Code 只會從 `~/.claude/skills/<name>/SKILL.md` 載入個人 skill,放在這個 repo 裡不會被自動掃到。
每個 skill 建一個目錄連結(junction),repo 仍是唯一的來源,改了馬上生效。在 repo 的根目錄執行:

```powershell
$repo = (Get-Location).Path
foreach ($skill in Get-ChildItem $repo -Directory | Where-Object { Test-Path "$($_.FullName)\SKILL.md" }) {
    $link = "$env:USERPROFILE\.claude\skills\$($skill.Name)"
    if (-not (Test-Path $link)) { New-Item -ItemType Junction -Path $link -Target $skill.FullName | Out-Null }
}
```

不要放進 `~/.claude/skills/synced/`,那是系統同步的資料夾,會被覆蓋。

## 規則

- **私人資料不進 repo。** 聊天匯出、訊息 dump、截圖都是真人的對話。放在 `exports/`、`private/`、`screenshots/`(已被 `.gitignore` 擋掉),或乾脆放在 repo 外面。
- **測試用的 fixture 要匿名化。** 從真實畫面抄結構可以,名字、ID、內容要換成假的。
- **`.ps1` 保持純 ASCII**(或存成 UTF-8 **with BOM**)。Windows PowerShell 5.1 會用 ANSI 讀沒有 BOM 的檔案,中文字面值會壞掉。`.gitattributes` 只管換行,不管編碼。
- 每個 skill 自己的測試放在它的 `tests/` 裡,`node_modules` 不進 repo。
