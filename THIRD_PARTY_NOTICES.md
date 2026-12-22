# 第三方组件说明

掌控 1.3 接入以下第三方组件。安装与打包使用 requirements.lock.txt 锁定版本；许可原文副本位于 third_party_licenses/。

| 组件 | 版本 | 元数据中的许可 |
| --- | --- | --- |
| aiohttp | 3.13.5 | Apache-2.0 AND MIT |
| certifi | 2026.10.23 | MPL-2.0 |
| pyinstaller | 6.22.3 | GPLv2-or-later with a special exception which allows to use PyInstaller to build and distribute non-free programs (including commercial ones) |
| multidict | 6.7.1 | Apache License 2.0 |
| yarl | 1.22.0 | Apache-2.0 |
| aiosignal | 1.4.0 | Apache 2.0 |
| aiohappyeyeballs | 2.6.1 | PSF-2.0 |
| attrs | 26.1.0 | MIT |
| frozenlist | 1.8.0 | Apache-2.0 |
| idna | 3.20 | BSD-3-Clause |
| propcache | 0.4.1 | Apache-2.0 |
| typing_extensions | 4.16.0 | PSF-2.0 |
| altgraph | 0.17.5 | MIT |
| macholib | 1.16.4 | MIT |
| packaging | 26.3 | Apache-2.0 OR BSD-2-Clause |
| pyinstaller-hooks-contrib | 2026.9 | 见许可原文及组件元数据 |
| importlib_metadata | 8.7.1 | Apache-2.0 |
| zipp | 3.23.1 | MIT |
| async-timeout | 5.0.1 | Apache 2 |
| AOSP PinyinIME 拼音词库 | `49aebad1c1cfbbcaa9288ffed5161e79e57c3679` | Apache-2.0 |

嵌入Python运行环境沿用Python Software Foundation许可；原生界面使用Apple系统框架与SF Symbols。PyInstaller的引导程序许可含分发例外，完整条款以原文为准。
本项目尚未选定对外发布的源码许可证，不据此承诺任何第三方产品权利或品牌可用性。

页面内快捷键盘的词库来源为 [AOSP PinyinIME](https://android.googlesource.com/platform/packages/inputmethods/PinyinIME/+/49aebad1c1cfbbcaa9288ffed5161e79e57c3679/jni/data/rawdict_utf16_65105_freq.txt)，版权 © 2009 The Android Open Source Project。使用 `scripts/prepare_pinyin.py` 校验固定版本原文件的 SHA-256 后转为 UTF-8 JSON，规范拼音分节、整理频率，并补充本项目编写的常用电脑词汇。索引、分词、键盘交互与界面为本项目新写，未使用 CmdPalm 源码。原始许可全文在 `third_party_licenses/aosp-pinyin/NOTICE`，来源摘要、转换后文件校验值与运行版许可位于 `phone/pinyin-data/`，随软件一起分发。

## OpenSkydive 桌面操作组件

[Steelman-Labs/open-skydive](https://github.com/Steelman-Labs/open-skydive/tree/abb3c50525afcb234c7387a5ac45c18e8ad8f332) 使用 [Apache License 2.0](third_party_licenses/open-skydive/LICENSE)。安装脚本获取原仓库及其 Dexter 子模块。掌控通过单独的启动器、Qt 适配器和本机通信接入，运行时调整语音入口、视觉提示、坐标映射和任务确认。上游源文件保持原样。脚本使用上游的启动器生成工具，本机组件附带许可副本。

本机视觉运行环境独立安装 [MLX-VLM](https://github.com/Blaizzy/mlx-vlm) 与 [Qwen3-VL-4B-Instruct-4bit](https://huggingface.co/mlx-community/Qwen3-VL-4B-Instruct-4bit)。模型文件和第三方运行环境不纳入本仓库。
