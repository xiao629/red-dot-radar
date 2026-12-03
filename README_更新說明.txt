小地圖紅點雷達－測謊自動截圖整合版

新增功能：
1. 開始監控時，同時掃描所有實體螢幕。
2. 使用提供的測謊視窗範本做多尺度影像比對。
3. 偵測到疑似測謊視窗時，只裁切並保存視窗區域。
4. 同一個視窗持續存在時只保存一次；消失後再次出現才重新保存。
5. 播放三聲專屬提示音，與紅點警報區分。

截圖位置：EXE 同一資料夾\screenshots\lie_detection

注意：這是以目前提供的範本進行影像比對的初版，不是已訓練的 AI 模型。不同遊戲縮放、介面變化可能造成漏判或誤判；請先測試並檢查自動保存圖片。

GitHub 更新：將 main.py、captcha_template.png 和 .github/workflows/build-windows.yml 放到 repo 對應位置並 Commit；Actions 成功後下載 artifact。
