# HeyBox · 在本机生成飞牛安装包

日常使用请在飞牛 NAS 的「应用中心」搜索 HeyBox（开发者 HeySound），安装后直接打开。下文供需要自行构建和调试的开发者使用。

适用于 **Intel / AMD x86_64 飞牛 NAS**。从[发行页](https://github.com/HeySound/HeyBox/releases)下载同一版本的 `HeyBox-<版本>-x86_64-fnpack-project.tar.gz` 和 `SHA256SUMS`。工程含面板、语音服务、唤醒与识别模型、原声和陆川音色和 Linux x86_64 依赖。无需另下其他附件。GitHub 自动生成的 Source code 压缩包仅含源码。

## 1. 解压与校验

在 macOS 或 Linux 的下载目录执行。下例使用 1.2.0 工程，其他版本请按下载的文件名修改第一行。请解压到新目录，避免和旧版设置或构建产物混在一起。Linux 若没有 `shasum`，可将两处 `shasum -a 256` 改为 `sha256sum`。

```sh
project=HeyBox-1.2.0-x86_64-fnpack-project
grep -F "  $project.tar.gz" SHA256SUMS | shasum -a 256 -c - &&
tar -xzf "$project.tar.gz" &&
cd "$project" &&
shasum -a 256 -c SHA256SUMS
```

确认所有校验通过后，在同一终端继续。摘要用于核对内容，不能代替飞牛签名校验。

## 2. 生成安装包

准备适用于**打包电脑**的[官方 fnpack 工具](https://developer.fnnas.com/docs/cli/fnpack/)，放入 PATH。打包电脑与 NAS 可以使用不同的处理器。只执行下面适合自己的方式。

**签名打包**使用已配置的有效飞牛开发者证书。先确认应用归属，按[飞牛应用签名指南](https://developer.fnnas.com/docs/quick-started/app-signing/)操作。密钥保存在独立的私有位置，不能放进工程目录、应用或版本库。

```sh
fnpack cert status
(cd heybox && fnpack build)
```

**仅限本地测试**时，可在自己信任的设备上使用飞牛提供的调试选项。此命令会生成未签名的本地调试包，不能公开分发或提交上架。

```sh
(cd heybox && fnpack build --nosign)
```

生成的文件为 `heybox/heybox.fpk`。请确认来源、签名提示和应用权限后再操作。

## 3. 安装与试用

1. 在飞牛应用中心安装 Python 3.12。升级前关闭 HeyBox 麦克风和自动恢复，备份原配置。通过「手动安装」选择本机生成的 FPK。
2. 从飞牛桌面以管理员打开 HeyBox，选择 USB 麦克风和音频输出，先调低硬件音量。保持内置识别和合成，应用更改后再开启麦克风。
3. 说「你好小飞」，提示音结束后问「现在几点了」。试试「你能做什么」，在回答过程中说「小飞小飞」，等新的提示音再说「今天星期几」。
4. 需要问答时切到 AI 模式，配置直连模型。先点「测试两轮问答」验证网络，再试语音。已有旧版 Windows 网关时保持「流式回答」关闭。
5. 测完请在面板关麦。关闭网页不会关闭麦克风。排查回声时可对比开关 WebRTC 回声消除的效果。

[安装与隐私说明](https://github.com/HeySound/HeyBox/blob/main/docs/setup.md) · [Windows 显卡](https://github.com/HeySound/HeyBox/blob/main/docs/windows.md) · [第三方组件和对应源码](https://github.com/HeySound/HeyBox/blob/main/docs/dependencies.md)
