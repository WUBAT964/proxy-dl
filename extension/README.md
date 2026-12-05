# proxy-dl 浏览器扩展 v2.0（IDM 式下载助手）

Chrome / Edge 通用（Manifest V3）。把浏览器下载交给本地 proxy-dl 引擎，享受分段并行、断点续传、坏块修复。

## 四大能力

| 能力 | 说明 |
|------|------|
| **自动接管下载** | 开启后，浏览器里 ≥4MB 的下载自动取消并转给 proxy-dl 加速（默认关闭，按需开启） |
| **视频嗅探** | 后台监听媒体响应头（mp4/m3u8/mp3 等），在面板里一键下载 |
| **右键菜单** | 链接 / 图片 / 视频 / 选中文本都能右键「用 proxy-dl 下载」 |
| **队列与调度** | 批量提交、并发槽数（1-16）、全局限速（MB/s） |

Cookie 由扩展用浏览器官方 `chrome.cookies` API 获取明文，绕开新版 Chrome/Edge 的应用绑定加密（v20/v21）。

## 安装（本机已装好）

扩展已通过命令行参数加载到当前 Edge（ID `kdffcomepbpeaenfcgpoommdfkajecgc`）。

**重启 Edge 后要保留扩展**：双击桌面上的 `Edge-proxy-dl增强版.bat` 启动。

手动安装方式：
1. 打开 `chrome://extensions`（Edge 是 `edge://extensions`）
2. 打开右上角「开发者模式」
3. 点「加载已解压的扩展程序」→ 选 `D:\0000\proxy-dl\extension` 目录
4. 先启动本地 `proxy-dl.exe`（Web UI 服务，默认 8765 端口）

## 使用

1. 先启动本地服务：`python proxydl_web.py`（默认 8765 端口）
2. 点工具栏图标打开面板：
   - **下载** 页：扫描本页直链、勾选下载
   - **IDM 增强** 页：自动接管开关、限速、并发槽、嗅探媒体、批量下载
3. 或在链接/视频上右键直接下载

## 设置

- **端口**：本地服务端口（默认 8765）
- **保存到**：目标目录。留空则用 proxy-dl 当前工作目录
- **自动接管**：默认关闭。开启后大文件下载自动转给 proxy-dl
- **限速 / 并发槽**：在 IDM 增强页，保存后推送到后端全局生效

## 权限说明

- `cookies`：只在网盘域名读取你自己的登录态 Cookie，只附带到发给本地 127.0.0.1 的请求
- `downloads`：拦截浏览器下载并转交本地引擎（仅自动接管开启时生效）
- `webRequest`：只读取响应头判断媒体类型，不碰响应内容
- `<all_urls>`：让视频嗅探能覆盖任意站点；不做任何内容上传
- `notifications`：接管下载后给个提示
- `activeTab` / `scripting` / `contextMenus` / `storage`：扫描链接、右键菜单、保存设置

所有数据只在本机和浏览器内流转，不上传任何外部服务器。

## 文件结构

```
extension/
├── manifest.json   MV3 配置
├── background.js   核心：Cookie、链接扫描、右键菜单、转发下载
├── idm.js          IDM 增强：自动接管、视频嗅探、队列、扩展右键
├── content.js      页面提示条
├── popup.html/js   弹出面板 UI（下载 / IDM 增强 两页）
└── icon*.png       图标
```
