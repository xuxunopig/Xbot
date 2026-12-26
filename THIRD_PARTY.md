# 许可与服务边界

Xbot 自有代码采用根目录的 MIT 许可证。安装包中的解释器、依赖及系统组件各自保留其许可。安装即表示同意遵守随包第三方条款，继续分发时也必须保留许可、版权通知和适用限制。

## Windows 运行环境

仅面向 Microsoft Windows。随 CPython 官方嵌入版附带的 Microsoft 可分发代码，不得更改版权、专利或商标声明，不得暗示 Microsoft 背书，不得用于其他平台或恶意、欺骗、非法程序。用户与下游分发者须遵守 runtime/LICENSE.txt 里 Microsoft Distributable Code 的全部限制，分发时向下一方保留相同保护。

- [CPython 3.13.17 Windows x64](https://www.python.org/downloads/release/python-31317/) 采用 PSF 许可。仅调整了 python313._pth 的模块搜索目录。原始 runtime/LICENSE.txt 保留了 Microsoft 运行时、OpenSSL、libffi 和 bzip2 等组件的条款。Expat、HACL*、mpdecimal、zlib 及标准库其他组件的补充声明见 [notices/CPython.txt](notices/CPython.txt)。版本依据为 [Python 官方组件清单](https://www.python.org/ftp/python/3.13.17/python-3.13.17-embed-amd64.zip.spdx.json)。
- Windows 自带的 .NET Framework、CNG、DPAPI、系统媒体组件和字体不另行打包。处理视频时使用 Windows 媒体组件，需要相应格式的系统解码器。
- [NSIS 3.11](https://nsis.sourceforge.io/License) 使用 zlib 压缩。许可与声明见 notices/NSIS.txt。
- [微信接入协议](https://github.com/Tencent/openclaw-weixin/blob/main/docs/protocol.md) 由 Xbot 自行实现 Python 客户端。参考项目 openclaw-weixin，Copyright (C) 2026 Tencent，MIT，见 notices/Tencent.txt。没有附带微信客户端、官方插件或品牌素材。仅供本人授权连接，须遵守平台协议及服务限制，Xbot 与腾讯没有官方合作关系。
- OpenAI API 由用户单独申请并付费。工具可用性由模型和项目权限决定。未包含模型权重、第三方角色模板、语音解码插件或 FFmpeg。

## Python 包

requirements.txt 锁定发行版本和 SHA-256。各包保留源文件及 runtime/packages 下对应的 .dist-info 版权和许可证文本。可按包名和版本从 [PyPI](https://pypi.org/) 取得对应原始源代码。

| 组件 | 许可证或声明 |
| --- | --- |
| HTTPX、HTTP Core、idna、pypdf | BSD-3-Clause，idna 另见 notices/idna-Unicode.txt |
| h11、AnyIO、openpyxl | MIT |
| et_xmlfile | MIT，保留内嵌 ElementTree 声明 |
| typing_extensions | PSF-2.0 |
| qrcode | BSD-3-Clause，所含 [QRCode for JavaScript](https://github.com/kazuhikoarase/qrcode-generator) 的 MIT 许可见 [notices/qrcode-generator.txt](notices/qrcode-generator.txt)。QR Code 为 DENSO WAVE INCORPORATED 的注册商标 |
| colorama | BSD-3-Clause |
| certifi | MPL-2.0；提供未修改源码和证书集合，见 notices/certifi-MPL-2.0.txt 及 [源代码](https://pypi.org/project/certifi/2026.11.20/#files) |
| Pillow | MIT-CMU 及组件许可，见 [原生组件声明](notices/Pillow-credits.txt) 和包内 licenses/LICENSE。安装包不含 AVIF 插件及其编解码器，也不含受[安全公告](https://github.com/advisories/GHSA-rr9w-vmjp-9cg9)影响的 ImageMath 和 _imagingmath。 |

## 数据来源

- 汇率图按实际使用情况注明 [Frankfurter](https://frankfurter.dev/) 参考价或[欧洲央行](https://data.ecb.europa.eu/)同日交叉折算。仅供参考，原始数据权利归相应来源。
- [Open-Meteo 公共接口](https://open-meteo.com/en/terms) 限非商业使用。预报按 [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) 标注，Xbot 将逐日数据重新绘制成图表。商业使用请先获得相应服务许可。
- 仅处理有权使用的链接和素材。导入的角色文件由使用者自行确认许可。
