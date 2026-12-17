# Part C 閱讀：第 3 篇〈Are We SOLID Yet?〉

**論文：** Pehlivan, Ergüzen, Moslemi Yengejeh, Lami, Koyuncu, "Are We SOLID Yet? An Empirical Study on Prompting LLMs to Detect Design Principle Violations", ASE 2025 NIER。
**免費版：** https://arxiv.org/abs/2509.03093

## 他們做了什麼

- 問題：靜態分析工具很難抓「設計層面」的問題，例如違反 SOLID。LLM 能不能抓？
- 資料：自建 240 個人工驗證過的程式範例，涵蓋 SOLID 五個原則、多種程式語言。
- 測試：4 個模型（CodeLlama、DeepSeekCoder、QwenCoder、GPT-4o Mini）× 4 種 prompt 策略（以 zero-shot、few-shot、chain-of-thought 為基礎，例如 ENSEMBLE、EXAMPLE）。
- 注意：這篇是「直接 prompt」，不是 coding agent。

## 主要結果

1. **GPT-4o Mini 明顯最好**，但連它也很難抓到 **DIP** 違規。
2. **SRP 違規最容易抓**（課程投影片：F1 最高達 99.7）。
3. **沒有一種 prompt 對所有原則都最好**：ENSEMBLE 對 OCP 最好，EXAMPLE（給提示）對 DIP 最好。
4. **程式越複雜，準確率掉得越多**；程式語言也有影響。

## 和我們 Part B 的對照

| 論文的發現 | 我們的經驗 |
|---|---|
| SRP 最容易抓 | AI 的 10 條建議中，8 條提到 SRP 或內聚（#1、#2、#3、#6、#7、#8、#9、#10） |
| DIP 很難抓 | 我們的 AI 有提出 DIP（#5 Clock、#7 MailTransport），但 #7 方向和我們原本的設計決策 D2 相同；#5 是真正新發現 |
| 給提示的 prompt 對 DIP 較好 | 我們在 prompt 裡**明確列出**要檢查 DIP、並附上架構圖，可能是 AI 抓得到 DIP 的原因 |
| 複雜度越高越不準 | AI 的建議 #6 和我們的 D1 衝突：它看不到我們做過的取捨，需要團隊判斷 |

差異說明：論文用較小的模型、看的是程式碼；我們給的是類別圖與架構圖，且用較新的模型，所以結果不能直接比較。

## 對我們設計的一個啟示（報告用這句）

**LLM 很適合幫忙找 SRP／內聚問題，但不能只靠它檢查 DIP 這類「依賴方向」的問題。** 所以我們在 prompt 裡明確要求檢查 DIP，並在 SDS 第 3 章自己寫下 D2、D5 這類相依反轉的決策，不把它交給 AI 決定。

## 報告投影片（Part C，約 30 秒）

- 讀的論文：Are We SOLID Yet?（ASE 2025）
- 主要結果：LLM 抓 SRP 很準，DIP 很難；prompt 寫法影響很大；程式越複雜越不準
- 啟示：AI 適合當 SRP 審查者；DIP 要在 prompt 明確點名，最終由團隊把關
