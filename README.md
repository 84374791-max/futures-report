# 六大品种期货监控终端（v2.1 自动更新部署包）

## 快速生成永久公网链接（3 步）
1. 在 GitHub 新建一个仓库（Public 或 Private 均可），将本压缩包内所有文件上传到仓库根目录。
2. 进入仓库 **Settings → Pages**，将 Build and deployment 的 Source 选为 **GitHub Actions**。
3. 等待约 1 分钟部署完成，即可获得你的专属永久网页链接（`https://<你的用户名>.github.io/<仓库名>/`）。

## 自动更新机制
- **早班 08:45（北京时间，工作日）**：自动触发 `scripts/auto_update.py --batch morning`，更新 **生猪、鸡蛋**。
- **晚班 20:45（北京时间，工作日）**：自动触发 `scripts/auto_update.py --batch evening`，更新 **焦煤、螺纹钢、沥青、棕榈油**。
- 遇到周末或 `CN_HOLIDAYS` 中的中国法定节假日会自动跳过。
