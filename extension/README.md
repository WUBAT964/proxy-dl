# proxy-dl 浏览器扩展

Chrome / Edge 通用（Manifest V3）。在网盘页面**一键抓取直链 + 登录态 Cookie**，交给本地 proxy-dl 下载。

## 为什么需要它

手动找 Cookie 很麻烦（F12 → Network → 复制整行），而且新版 Chrome/Edge 用了应用绑定加密（v20/v21），外部程序根本读不到。扩展运行在浏览器内部，用官方 `chrome.cookies` API 直接拿明文 Cookie——**完全绕开这两个问题**。

## 安装

1. 打开 `chrome://extensions`（Edge 是 `edge://extensions`）
2. 打开右上角「开发者模式」
3. 点「加载已解压的扩展程序」→ 选这个 `extension` 目录
4. 先启动本地 `proxy-dl.exe`（Web UI 服务，默认 8765 端口）

## 用法

**方式一：右键菜单**
- 在网盘页面，右键某个下载链接 →「用 proxy-dl 下载此链接」
- 或右键页面空白处 →「用 proxy-dl 扫描本页下载链接」

**方式二：弹出面板**
- 点工具栏的 proxy-dl 图标
- 确认服务状态是"服务已连接"
- 点「扫描本页下载链接」→ 勾选要下的 →「下载选中」

## 设置

弹出面板里可改：
- **端口**：本地服务端口（默认 8765）
- **保存到**：目标目录。留空则用 proxy-dl 当前工作目录

Cookie、Referer、UA 由扩展自动附加，不用管。

## 权限说明

- `cookies`：只在网盘域名读取你自己的登录态 Cookie，**不上传、不外发**，只附带到发给本地 127.0.0.1 的下载请求
- `activeTab` / `scripting`：扫描当前页面的下载链接
- `contextMenus`：右键菜单
- `storage`：保存端口/目录设置

所有数据只在本机和浏览器内流转。

## 文件结构

```
extension/
├── manifest.json   MV3 配置
├── background.js   核心：Cookie 读取、链接扫描、右键菜单、转发下载
├── content.js      页面提示条
├── popup.html/js   弹出面板 UI
└── icon*.png       图标
```
