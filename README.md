# Xbot · 微信里的个人 AI 助手

在微信里发一张图、一份表格或一句话，让 Xbot 帮你查资料、做文件、画趋势图、记住偏好和设置提醒。管理中心运行在你自己的 Windows 电脑上。

**[下载 Xbot v1.0.0 安装包 · Windows x64](https://github.com/xuxunopig/Xbot/releases/download/v1.0.0/Xbot-Setup.exe)**　[版本说明](https://github.com/xuxunopig/Xbot/releases/tag/v1.0.0)　[SHA256 校验文件](https://github.com/xuxunopig/Xbot/releases/download/v1.0.0/SHA256SUMS)

适用于 Windows 10 / 11 x64，支持绑定一个本人的微信账号。自带运行环境，无需另装 Python 或 Docker。你需要自己的 OpenAI API 密钥和可用额度。

> **首次发布说明**　已完成本机和真实模型测试，尚未在全新 Windows 或独立微信账号上验证完整收发。安装包未签名，Windows 可能显示“未知发布者”或 SmartScreen 提醒。如被系统拦截，请停止安装，勿关闭安全防护。详见[测试范围和限制](#测试范围和限制)。

## 三分钟快速开始

1. **安装**　下载并双击 [Xbot-Setup.exe](https://github.com/xuxunopig/Xbot/releases/download/v1.0.0/Xbot-Setup.exe)。阅读并同意许可，按提示安装。可选桌面快捷方式和登录时启动。
2. **打开管理中心**　双击桌面或开始菜单里的 **Xbot 开源版**，浏览器会自动打开本机页面。
3. **配置模型**　填入自己的 [OpenAI API 密钥](https://platform.openai.com/api-keys)，点 **获取模型**，选择对话模型或输入模型名。点 **测试连接**，成功后点 **保存设置**。
4. **绑定微信**　点 **微信扫码绑定**，用本人手机微信扫码并确认。若需要验证码，请按页面提示填写。
5. **开始聊天**　在微信里发送 `/帮助` 查看当前可用功能，或直接说“记住我希望回答先给结论”。

![首次打开 Xbot 管理中心，左侧配置模型，右侧扫码绑定](docs/home.png)

**选择模型**　对话模型需支持 Responses API 和工具调用。连接测试只确认文字回复能力。生图、修图、角色自拍与转写音频需要在 **图像与语音模型** 中配置对应模型。测试和调用可能产生费用，请先确认[服务地区](https://developers.openai.com/api/docs/supported-countries)、项目权限和额度。

**保护账号**　首个绑定的账号会接收预先添加的角色、记忆和提醒。更换微信后仍使用本机密钥和额度，请勿分享二维码。

## 可以怎样使用

| 想做的事 | 可以直接说 |
| --- | --- |
| 读图、追问、修图 | 发一张图片，问“图里哪一项变化最大？”或“把背景换成浅灰色” |
| 联网核对和制作文件 | “查找这三个版本的发布日期，把官网链接放进 Excel” |
| 隔离计算和绘图 | 发一份表，再说“按月汇总并画趋势图，保留原表” |
| 语音与视频 | 发一段录音或短视频，再问“帮我整理提到的待办事项” |
| 角色与自拍 | “切换成阅读搭子”“发一张角色在图书馆的自拍”“恢复智能助手” |
| 记忆 | “记住我习惯公制单位”“把这个偏好改成英制”“忘掉单位偏好” |
| 提醒 | “工作日九点提醒我伸展”“改到十点”“暂停伸展提醒”“取消伸展提醒” |

- **聊天记录** 可搜索消息和文件名、下载附件、删除本机记录。模型使用当前角色最近的对话，按要求读取最近一天内的相关附件。删除记忆条目会停止专门注入该条目，已保留的聊天文字可能仍含同样内容。
- **使用帮助** 根据本机配置更新。微信也可发送 `/角色`、`/记忆`、`/提醒` 查看列表。直接发文字管理设置，引用消息和附件只作为资料。
- **角色设定** 默认使用智能助手。自行添加角色，或导入不超过 4 MiB 的 UTF-8 Markdown、SKILL.md、SillyTavern JSON 和含 chara / ccv3 元数据的 PNG 卡。只读取设定文字，不运行脚本或插件。导入后点击 **使用**。角色是 AI 虚拟形象，各自保留对话上下文，同一账号共用长期记忆。下图为手动创建的演示数据，新安装不附带角色卡或个人资料。

![管理中心中的角色切换和导入](docs/roles.png)

## 测试范围和限制

| v1.0.0 检查范围 | 结果 |
| --- | --- |
| 本机回归 | 75 项自动化测试通过。从 Git 导出的源码重新构建后，同一套测试再次通过。 |
| Windows 和 Chrome | 在已有 Windows 环境做过隔离安装与卸载测试。检查了 7 个管理页面、窄屏和深色显示、设置保存、应用重启以及二维码显示与取消。 |
| 真实 API | 核验了联网查询、图像生成与编辑、角色自拍、音频转写、短视频分析、文件制作、Excel 改稿和记忆管理。定时提醒验证到本机触发，收件端使用测试程序。 |
| 尚未验证 | 未在全新 Windows 上走完整安装、登录自启、重启和卸载流程。未用独立微信账号完成手机扫码、消息收发、附件回传和提醒送达。 |

Xbot 是个人开源项目，与腾讯、微信及 OpenAI 无官方合作关系。微信功能依据公开的 [iLink Bot 协议](https://github.com/Tencent/openclaw-weixin/blob/main/docs/protocol_zh_CN.md) 独立实现。请仅绑定本人账号，遵守[微信软件许可及服务协议](https://weixin.qq.com/cgi-bin/readtemplate?lang=zh_CN&t=weixin_agreement&s=default)和[平台使用要求](https://github.com/Tencent/openclaw-weixin/issues/253#issuecomment-5503438921)。请勿用于群发、骚扰、未经同意处理他人内容或规避平台限制。接口、账号资格和风控规则可能变化。

## 常见问题

**为什么提醒没有送达？**

请保持电脑唤醒、Xbot 运行和微信登录。根据[微信接入项目维护者说明](https://github.com/Tencent/openclaw-weixin/issues/156#issuecomment-4448470379)，微信只在你最后一次发消息后的 24 小时内接收回复。过期后再给 Xbot 发一条消息即可恢复后续提醒。已错过的提醒不会集中补发，重要事项建议同时使用系统闹钟。

固定提醒按本机时间执行，无需调用模型。定时查询需要模型。支持单次、每天、周一至周五、每周和每月。超过三分钟的旧提醒会跳过。接口受理不保证手机收到，未确认的发送不会自动重复提交。解绑后提醒暂停，平台返回相同用户标识时可恢复原资料，请手动重新启用提醒。

**可以制作哪些文件？**

支持请求 Word、Excel、PPT、PDF 等成品。通用计算和文件制作需要 OpenAI 托管的 Python 隔离环境。会检查文件结构、部分表格公式、可用来源和重复成果，重要数据仍需复核。微信单个附件上限为 15 MiB，建议分开发送。

**链接、语音和视频有什么限制？**

公开链接通过联网搜索工具核对。登录受限或无法核实的网页，请发送你有权使用的原文或文件。支持微信提供的转写文字和可识别的音频文件。缺少转写的原始 SILK 暂不可用，暂不提供微信原生语音气泡回复。短视频通过 Windows 媒体组件抽帧，建议使用 H.264 / AAC 的 MP4。缺少合适的解码器时可能失败。抽帧可能漏掉短暂动作，声音分析还需要转写模型。

**数据放在哪里？**

管理中心只监听本机回环地址。从快捷方式打开的入口链接只能使用一次，60 秒后失效。请勿分享链接或浏览器会话。安装目录的 `Data` 保存本地数据。Windows 当前用户的 DPAPI 保护密钥、微信绑定、启动凭据和附件内容。聊天文字、文件名、角色、记忆和提醒以明文保存在本地 SQLite。请保护 Windows 登录账号、安装目录及备份，避免安装到共享目录。新安装没有预置密钥、私人账号、聊天、记忆或任务。

对话、所需上下文、角色偏好、任务摘要和附件会按功能发送至 OpenAI。微信负责扫码与消息传输。联网查询和部分图表会使用外部数据服务，详见[第三方说明](THIRD_PARTY.md)。请勿发送密码、密钥或未经授权的内容。模型生成的 Python 仅在托管环境执行。视频由当前 Windows 用户权限下的短时进程在临时目录抽帧，请仅处理来源可信的文件。

**如何退出、卸载或重新安装？**

关闭浏览器后服务仍会运行。需要完全停止时点击侧栏 **退出 Xbot**。从 Windows 设置的应用列表卸载，按提示选择保留或清除本机数据。保留后可在相同 Windows 账号下重新安装到原目录。请勿把安装目录或数据目录加入公开仓库。

## 开发者

使用 Windows x64、CPython 3.13 x64 和系统自带的 .NET Framework 编译器。在源码根目录打开 PowerShell，依赖使用锁定的 Windows 轮子。

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --only-binary=:all: --require-hashes -r requirements.txt
powershell.exe -NoProfile -File packaging\frames.ps1 -Output "$PWD\Frames.exe"
.\.venv\Scripts\python.exe -B -m unittest discover -s tests
.\.venv\Scripts\python.exe -B -m xbot
```

- `xbot/wechat.py` 与 `ilink.py` 处理扫码、接收和发送。`engine.py` 连接消息队列和提醒，`store.py`、`profile.py` 管理本机数据与身份隔离。
- `ai.py` 负责模型和工具协作，`series_data.py`、`series_plot.py` 和 `quality.py` 负责时序数据、制图和检查。视频处理入口是 `video.py` 与 `native/Frames.cs`。
- `panel.py` 提供管理接口，`web/` 是无单独构建步骤的浏览器界面。离线测试使用独立临时数据库和合成凭据。

### 制作安装包

```powershell
.\.venv\Scripts\python.exe packaging\build.py build-1
Get-FileHash build-1\Xbot-Setup.exe -Algorithm SHA256
```

使用一个尚不存在的输出目录。脚本按白名单复制源码，校验 CPython 嵌入包、NSIS 和依赖哈希，编译视频组件，生成安装程序、逐文件清单和校验值。首次构建需联网，可用 `--cache` 指定下载缓存。自行分发时请保留第三方许可和署名，并核对发布文件及哈希。

## 许可

Xbot 自有源码使用 [MIT](LICENSE)。第三方代码和服务分别适用[原有许可和平台条款](THIRD_PARTY.md)。本项目为独立应用，与微信和模型服务商无官方合作关系。

